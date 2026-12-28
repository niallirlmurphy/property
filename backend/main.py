from fastapi import FastAPI, Query, HTTPException, Request, Depends, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
from pydantic import BaseModel, Field, field_validator
from collections import defaultdict, deque
import asyncio
import ipaddress
import asyncpg
import os
import re
import time
import hashlib
import json
import unicodedata
import httpx
import logging
import secrets
from typing import Optional
from dotenv import load_dotenv
import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.asyncio import AsyncioIntegration
from places import (dominant_cluster, is_bare_place, normalize_place, parse_localities, parse_query, parse_word_runs,
                    pick_dominant_place, pick_place, pick_word_run_place, query_windows, street_groups)
from price_vat import PRICE_INCL_VAT
from address_normalize import normalize_address
from bulk_sales import BULK_ADDR_RE, BULK_DESC_RE, BULK_FLAT_RE, BULK_PRICE
import usage

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def serialize_row(row) -> dict:
    """Convert asyncpg Record to JSON-serializable dict, handling date and Decimal objects."""
    from decimal import Decimal
    result = dict(row)
    # Convert date and Decimal objects to JSON-serializable types
    for key, value in result.items():
        if hasattr(value, 'isoformat'):  # datetime.date, datetime.datetime
            result[key] = value.isoformat()
        elif isinstance(value, Decimal):  # PostgreSQL numeric/decimal types
            result[key] = float(value)
    return result


class DecimalEncoder(json.JSONEncoder):
    """Custom JSON encoder that handles Decimal and date objects."""
    def default(self, obj):
        from decimal import Decimal
        if isinstance(obj, Decimal):
            return float(obj)
        if hasattr(obj, 'isoformat'):
            return obj.isoformat()
        return super().default(obj)


class SafeJSONResponse(JSONResponse):
    """JSONResponse that handles Decimal and date objects in cached data."""
    def render(self, content) -> bytes:
        return json.dumps(
            content,
            ensure_ascii=False,
            allow_nan=False,
            indent=None,
            separators=(",", ":"),
            cls=DecimalEncoder,
        ).encode("utf-8")

DATABASE_URL    = os.environ["DATABASE_URL"]
AUTOADDRESS_KEY = os.environ.get("AUTOADDRESS_KEY", "")
SENTRY_DSN      = os.environ.get("SENTRY_DSN", "")
ADMIN_API_TOKEN = os.environ.get("ADMIN_API_TOKEN", "")
CRON_SECRET     = os.environ.get("CRON_SECRET", "")
# Admin endpoints (/geocoding-queue/*, /email-alerts/active) are switched off while
# unused (2026-10-22, after the Railway env-var leak). Set True to bring them back.
ADMIN_ENDPOINTS_ENABLED = False
USER_AGENT      = "PPR-webapp/1.0 (personal research)"

# Initialize Sentry for error tracking and performance monitoring
if SENTRY_DSN:
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[
            FastApiIntegration(transaction_style="endpoint"),
            AsyncioIntegration(),
        ],
        traces_sample_rate=0.1,  # 10% of transactions for performance monitoring
        profiles_sample_rate=0.1,  # 10% profiling
        environment=os.environ.get("RAILWAY_ENVIRONMENT", "development"),
        release=os.environ.get("RAILWAY_GIT_COMMIT_SHA", "unknown"),
    )
    logger.info("Sentry initialized for error tracking")

AA_AUTOCOMPLETE = "https://api.autoaddress.com/3.0/autocomplete"

# Ireland geographic bounds for validation (prevents geocoding to UK/international locations)
# Coordinates: (min_lat, max_lat, min_lon, max_lon)
IRELAND_BOUNDS = (51.4, 55.5, -10.7, -5.4)

# ---------------------------------------------------------------------------
# Authentication helpers
# ---------------------------------------------------------------------------

async def verify_admin_token(authorization: str = Header(None)) -> bool:
    """
    Verify admin API token using constant-time comparison.
    Prevents timing attacks that could reveal the token.
    """
    if not ADMIN_ENDPOINTS_ENABLED:
        raise HTTPException(status_code=404, detail="Not Found")

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing authentication token")

    token = authorization.removeprefix("Bearer ")

    if not ADMIN_API_TOKEN:
        logger.error("ADMIN_API_TOKEN not configured in environment")
        raise HTTPException(status_code=500, detail="Admin authentication not configured")

    # Use constant-time comparison to prevent timing attacks
    if not secrets.compare_digest(token, ADMIN_API_TOKEN):
        logger.warning("Invalid admin token attempt")
        raise HTTPException(status_code=403, detail="Invalid authentication token")

    return True

async def verify_cron_secret(x_cron_secret: str = Header(None)) -> bool:
    """
    Verify cron job secret using constant-time comparison.
    Prevents timing attacks that could reveal the secret.
    """
    if not x_cron_secret:
        raise HTTPException(status_code=401, detail="Missing cron secret")

    if not CRON_SECRET:
        logger.error("CRON_SECRET not configured in environment")
        raise HTTPException(status_code=500, detail="Cron authentication not configured")

    # Use constant-time comparison to prevent timing attacks
    if not secrets.compare_digest(x_cron_secret, CRON_SECRET):
        logger.warning("Invalid cron secret attempt")
        raise HTTPException(status_code=403, detail="Invalid cron secret")

    return True

def _is_in_ireland(lat: float, lon: float) -> bool:
    """Check if coordinates fall within Ireland's bounding box."""
    min_lat, max_lat, min_lon, max_lon = IRELAND_BOUNDS
    return min_lat <= lat <= max_lat and min_lon <= lon <= max_lon

# Max concurrent Autoaddress lookups across all in-flight requests
_aa_semaphore: asyncio.Semaphore = None

db_pool: asyncpg.Pool = None
_last_activity: float = time.time()
_HEARTBEAT_INTERVAL = 6 * 24 * 3600  # ping if idle for 6 days


# ---------------------------------------------------------------------------
# LRU TTL cache with size limit
# ---------------------------------------------------------------------------

from collections import OrderedDict

class LRUTTLCache:
    """LRU cache with TTL and size limit for predictable memory usage."""

    def __init__(self, max_size: int = 2000):
        self._store: OrderedDict = OrderedDict()
        self._max_size = max_size
        self._hits = 0
        self._misses = 0

    def _key(self, namespace: str, params: dict) -> str:
        raw = namespace + json.dumps(params, sort_keys=True)
        return hashlib.md5(raw.encode()).hexdigest()

    def get(self, namespace: str, params: dict):
        key = self._key(namespace, params)
        entry = self._store.get(key)

        if entry and time.time() < entry["expires"]:
            # Move to end (mark as recently used)
            self._store.move_to_end(key)
            self._hits += 1
            return entry["value"]

        # Expired or not found
        if entry:
            del self._store[key]
        self._misses += 1
        return None

    def set(self, namespace: str, params: dict, value, ttl_seconds: int):
        key = self._key(namespace, params)

        # Evict oldest if at capacity
        if len(self._store) >= self._max_size and key not in self._store:
            self._store.popitem(last=False)  # Remove oldest (FIFO)

        self._store[key] = {
            "value": value,
            "expires": time.time() + ttl_seconds,
            "namespace": namespace  # Store namespace for invalidation
        }
        self._store.move_to_end(key)

    def invalidate(self, namespace: str):
        """Invalidate all cache entries in a namespace."""
        keys_to_delete = [
            key for key, entry in self._store.items()
            if entry.get("namespace") == namespace
        ]
        for key in keys_to_delete:
            del self._store[key]

    def stats(self) -> dict:
        """Return cache statistics for monitoring."""
        total_requests = self._hits + self._misses
        return {
            "size": len(self._store),
            "max_size": self._max_size,
            "hits": self._hits,
            "misses": self._misses,
            "hit_rate": self._hits / total_requests if total_requests > 0 else 0
        }


cache = LRUTTLCache(max_size=2000)

# TTLs
TTL_COUNTIES = 3600        # 1 hour
TTL_TRENDS   = 3600        # 1 hour
TTL_EIRCODE  = 3600        # 1 hour
TTL_GEOCODE  = 86400       # 24 hours — addresses don't move
TTL_SEARCH   = 300         # 5 minutes — property results are stable enough
TTL_EXACT_SEARCH = 86400   # 24 hours — exact address search results are deterministic, re-evaluate in 3 months for high traffic

# Trend/aggregate price bounds. Sales outside this range are almost always special
# cases the PPR records verbatim — multi-unit/portfolio sales filed at a shared
# price (well above €20M) or nominal transfers (below €10k) — that aren't flagged
# not_full_market_price. They're kept in the DB (they're genuine PPR records) but
# excluded from median/average calculations so they don't skew trends.
TREND_MIN_PRICE = 10_000
TREND_MAX_PRICE = 20_000_000
TREND_PRICE_FILTER = f"price >= {TREND_MIN_PRICE} AND price <= {TREND_MAX_PRICE}"

# Persistent outlier flag. `stats_excluded` is a STORED generated column on
# properties: TRUE when price IS NULL OR price < 10_000 OR price > 20_000_000 —
# i.e. exactly the rows TREND_PRICE_FILTER drops, materialised once and kept in
# sync automatically on insert/update. Applied to the row-listing queries that
# feed landing pages (area/eircode/county) and general search results so these
# out-of-band prices don't appear as if they were normal comparable sales. The
# individual-property sales-history page (/search/exact) is intentionally NOT
# filtered: it shows that one property's real records, outlier or not.
STATS_EXCLUDE_FILTER = "stats_excluded = FALSE"

# Text searches (/search/exact, /eircode, /county-recent) still list a sale whose
# geocode is flagged, but must not hand out its known-wrong point: the map would pin
# it and centre on it. Spatial searches drop those rows outright.
VISIBLE_LAT_LON = ("CASE WHEN geocode_suspect THEN NULL ELSE latitude END AS latitude, "
                   "CASE WHEN geocode_suspect THEN NULL ELSE longitude END AS longitude")

# Multi-unit/portfolio sales (e.g. "Apartments 1-10", "Units 1 to 76") record many
# dwellings at one combined price that sits inside the price band above, so they
# survive TREND_PRICE_FILTER and badly skew the median in low-volume areas/years
# (e.g. a single €3.9M "Apt 1-10" row pushing an area's median to ~€1M). Exclude
# these sales (bulk_sales.py) from aggregates — the same rule the price-growth heatmap
# uses. Row-listing queries (search, alerts) are NOT filtered by this.
BULK_ADDR_FILTER = (
    f"(address_normalized IS NULL OR address_normalized !~* '{BULK_ADDR_RE}')"
    f" AND NOT (price > {BULK_PRICE} AND (COALESCE(description, '') ~* '{BULK_DESC_RE}'"
    f" OR COALESCE(address_normalized, '') ~* '{BULK_FLAT_RE}'))"
)


async def _heartbeat_loop():
    """Ping the DB if there has been no activity for _HEARTBEAT_INTERVAL seconds.
    Prevents Supabase from pausing the project due to inactivity."""
    while True:
        await asyncio.sleep(3600)  # check every hour
        if db_pool is not None and time.time() - _last_activity >= _HEARTBEAT_INTERVAL:
            try:
                async with db_pool.acquire() as conn:
                    await conn.fetchval("SELECT 1")
                logger.info("Heartbeat ping sent to keep Supabase project alive")
            except Exception as e:
                logger.warning(f"Heartbeat ping failed: {e}")


async def _create_db_pool() -> asyncpg.Pool:
    """Create and warm up the asyncpg pool. Raises on failure."""
    pool = await asyncpg.create_pool(
        DATABASE_URL,
        min_size=2,
        max_size=10,
        statement_cache_size=0,   # required for Supabase PgBouncer compatibility
        server_settings={"application_name": "homeiq"},
        command_timeout=30,
    )
    # Warm up a connection so the first request isn't slow.
    async with pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return pool


async def _init_db_pool_with_retry():
    """Establish the DB pool in the background, retrying on transient failures.

    Startup MUST NOT block indefinitely on the database: Railway's healthcheck
    has a fixed window, and /health does not need the DB. If the initial connect
    is slow (e.g. the Supabase pooler is busy - as happened during a concurrent
    CREATE INDEX), we let the app start and keep retrying here so the deploy
    still passes its healthcheck instead of being marked unhealthy.
    """
    global db_pool
    delay = 2
    while db_pool is None:
        try:
            db_pool = await _create_db_pool()
            logger.info("DB pool warmed up")
            return
        except Exception as e:
            logger.warning(f"DB pool init failed ({e}); retrying in {delay}s")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global db_pool, _aa_semaphore
    _aa_semaphore = asyncio.Semaphore(2)  # max 2 concurrent AA lookups

    # Try to bring the pool up quickly, but never let a slow/unavailable DB
    # stall startup past the healthcheck window. On timeout/failure, the app
    # still starts and the pool is established in the background.
    try:
        db_pool = await asyncio.wait_for(_create_db_pool(), timeout=15)
        logger.info("DB pool warmed up")
    except Exception as e:
        logger.warning(f"DB pool not ready at startup ({e}); continuing and retrying in background")
        asyncio.create_task(_init_db_pool_with_retry())

    task = asyncio.create_task(_heartbeat_loop())
    usage_task = asyncio.create_task(usage.flush_loop(lambda: db_pool))
    yield
    task.cancel()
    usage_task.cancel()
    await usage.flush(db_pool)
    if db_pool is not None:
        await db_pool.close()

# ---------------------------------------------------------------------------
# Simple in-memory per-IP rate limiter
# ---------------------------------------------------------------------------

_rate_buckets: dict[str, deque] = defaultdict(deque)

def _client_ip(request: Request) -> str:
    """The visitor's IP. Railway's edge proxy connects from a private 100.64.x.x
    address, so the socket IP is the proxy, not the visitor: read the header the
    edge sets (X-Real-IP), or the last X-Forwarded-For entry, which the edge
    appends itself (earlier entries can be forged by the client)."""
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        return cf_ip.strip()
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def _is_private_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_private or ip.startswith("100.")  # 100.64/10 CGNAT
    except ValueError:
        return True


def _rate_limit_check(request: Request, limit_per_min: int, namespace: str) -> None:
    """Raise HTTPException(429) if this IP has exceeded its limit for the namespace."""
    key = f"{namespace}:{_client_ip(request)}"
    now = time.time()
    bucket = _rate_buckets[key]
    while bucket and bucket[0] < now - 60:
        bucket.popleft()
    if len(bucket) >= limit_per_min:
        raise HTTPException(status_code=429, detail="Too many requests")
    bucket.append(now)


# Daily cap: the per-minute limit doesn't catch a script that searches every few
# minutes around the clock (~300 searches, 20-21 Nov 2026). A person rarely runs
# more than a few dozen searches a day. In memory, per replica, reset on deploy.
SEARCH_DAILY_LIMIT = 150
_daily_counts: dict[str, int] = defaultdict(int)
_daily_day = {"day": ""}


def _daily_limit_check(request: Request, limit_per_day: int, namespace: str) -> None:
    ip = _client_ip(request)
    if _is_private_ip(ip):
        return  # only the proxy is visible: capping it would block everyone at once
    today = time.strftime("%Y-%m-%d", time.gmtime())
    if _daily_day["day"] != today:
        _daily_counts.clear()
        _daily_day["day"] = today
    key = f"{namespace}:{ip}"
    if _daily_counts[key] >= limit_per_day:
        raise HTTPException(status_code=429, detail="Daily search limit reached. Please come back tomorrow.")
    _daily_counts[key] += 1


app = FastAPI(
    title="Property Price Register API",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

ALLOWED_ORIGINS = [
    "https://homeiq.ie",
    "https://www.homeiq.ie",
]
if os.environ.get("ENVIRONMENT") != "production":
    ALLOWED_ORIGINS.append("http://localhost:5173")


# Registered before CORSMiddleware so it sits *inside* it. Starlette turns
# unhandled exceptions into 500s in ServerErrorMiddleware, which is outside
# CORS, so those 500s had no Access-Control-Allow-Origin header and browsers
# reported "Failed to fetch" instead of a server error (2026-10-18 DB outage).
@app.middleware("http")
async def catch_unhandled_errors(request: Request, call_next):
    detail = None
    usage.start_request(request.headers)
    started = time.time()
    try:
        response = await call_next(request)
    except Exception as e:
        logger.exception(f"Unhandled error on {request.method} {request.url.path}")
        sentry_sdk.capture_exception(e)
        response = JSONResponse(status_code=500, content={"detail": "Internal server error"})
        detail = f"{type(e).__name__}: {e}"[:500]
    path = request.url.path
    # Route template ("/eircode/{code}"), not the raw path, so counts group by feature
    route = request.scope.get("route")
    if request.method != "OPTIONS" and not path.startswith(("/health", "/cron")):
        usage.record(f"{request.method} {route.path if route else 'unmatched'}",
                     response.status_code, int((time.time() - started) * 1000))
    if response.status_code >= 500 and path.startswith(("/search", "/geocode")):
        qp = request.query_params
        asyncio.create_task(_log_search_failure(
            path, qp.get("q") or qp.get("address"), qp.get("county"), "error",
            detail or f"HTTP {response.status_code}"))
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# Include valuation router
try:
    from valuation.api import router as valuation_router
    app.include_router(valuation_router)
    logger.info(f"✅ Valuation router loaded with {len(valuation_router.routes)} routes")
except Exception as e:
    logger.error(f"❌ Failed to load valuation router: {e}")
    import traceback
    logger.error(traceback.format_exc())


@app.middleware("http")
async def track_activity(request: Request, call_next):
    global _last_activity
    _last_activity = time.time()
    response = await call_next(request)
    return response


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Add security headers to all responses."""
    response = await call_next(request)

    # Prevent MIME type sniffing
    response.headers["X-Content-Type-Options"] = "nosniff"

    # Prevent clickjacking
    response.headers["X-Frame-Options"] = "DENY"

    # Enable XSS protection (legacy browsers)
    response.headers["X-XSS-Protection"] = "1; mode=block"

    # Referrer policy
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

    # Force HTTPS for 1 year (including subdomains)
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    return response


# ---------------------------------------------------------------------------
# Geocode helper — resolve user input to (lat, lon)
# ---------------------------------------------------------------------------

def _looks_like_eircode(s: str) -> bool:
    return bool(re.match(r"^[A-Za-z]\d{1,2}\s?[A-Za-z0-9]{4}$", s.strip()))


def _looks_like_routing_key(s: str) -> bool:
    """Match 3-char routing keys like D04, H91, V94."""
    return bool(re.match(r"^[A-Za-z]\d{1,2}[A-Za-z]?$", s.strip()))


def _routing_key(eircode: str) -> str:
    parts = eircode.strip().upper().split()
    return parts[0] if parts else eircode.upper()


def _normalise_eircode(s: str) -> str:
    """Strip spaces and uppercase — matches all three storage formats."""
    return s.strip().upper().replace(" ", "")


# An Eircode inside a longer query ("a92ek06 laytown", "..., k36 cf98, ireland").
# Stricter than _looks_like_eircode: real routing-key letters and the unique-id
# alphabet only, as a whole word, so street words ("N11 Dart") rarely match.
_EIRCODE_ANYWHERE = re.compile(
    r"(?<![a-z0-9])((?:[ac-fhknprtv-y]\d{2}|d6w)\s?[0-9ac-fhknprtv-y]{4})(?![a-z0-9])", re.IGNORECASE)


def _find_eircode(text: str) -> "tuple[Optional[str], str]":
    """(eircode, rest of the text) for an Eircode anywhere in the text, else (None, text).
    The rest has the Eircode cut out and its separators tidied. Written with a space,
    the last four must hold a digit: "N11 Dart", "R132 Road" are roads, not Eircodes."""
    for m in _EIRCODE_ANYWHERE.finditer(text):
        if " " in m.group(1) and not any(ch.isdigit() for ch in m.group(1).split()[-1]):
            continue
        break
    else:
        return None, text
    rest = (text[:m.start()].rstrip(" ,") + ", " + text[m.end():].lstrip(" ,")).strip(" ,")
    return m.group(1).replace(" ", "").upper(), rest




def normalize_query(q: str) -> str:
    """Normalize search query for consistent caching and better hit rates.

    Normalizations:
    - Lowercase
    - Trim and collapse whitespace
    - Remove common punctuation inconsistencies

    Returns normalized query suitable for cache keys.
    """
    if not q:
        return q

    # Lowercase and trim
    q = q.strip().lower()

    # Collapse multiple spaces
    q = re.sub(r'\s+', ' ', q)

    # Remove trailing punctuation
    q = q.rstrip('.,;')

    return q


def _locality_tsquery(locality: Optional[str]) -> Optional[str]:
    """Build a to_tsquery('simple', ...) string from a comma-separated list of an
    area's curated locality terms (e.g. "Howth,Sutton,Baldoyle").

    Each term becomes an adjacency (phrase) match so multi-word names only match in
    order ("Dun Laoghaire" -> dun<->laoghaire); terms are OR-combined. Accents are
    stripped and everything is lowercased to match the 'simple' tsvector of the
    stored address. Returns None when no usable term is present.

    Used by area pages to keep only results whose address names the area (OR whose
    routing key matches), so a generic street name mis-geocoded from another town is
    excluded. Input is sanitised to alphanumerics -> safe to embed as a tsquery.
    """
    if not locality:
        return None
    parts = []
    for term in locality.split(","):
        norm = unicodedata.normalize("NFKD", term)
        norm = "".join(c for c in norm if not unicodedata.combining(c))
        words = [w for w in re.split(r"[^a-z0-9]+", norm.lower()) if w]
        if words:
            parts.append(" <-> ".join(words))
    if not parts:
        return None
    return " | ".join(parts)


def _parse_routing_keys(routing_keys: Optional[str]) -> Optional[list]:
    """Parse a comma-separated routing-key list (e.g. "D13,A96") into a clean
    uppercased list, or None if empty. Routing keys are the first three eircode
    characters; sanitised to alphanumerics."""
    if not routing_keys:
        return None
    keys = []
    for k in routing_keys.split(","):
        k = re.sub(r"[^A-Za-z0-9]", "", k).upper()
        if k:
            keys.append(k)
    return keys or None


def _append_area_filter(filters: list, params: list, idx: int,
                        ts: Optional[str], rk_list: Optional[list]) -> int:
    """Append the area locality filter: keep rows whose routing key is in rk_list OR
    whose address full-text-matches the locality terms. Mutates filters/params and
    returns the next positional-parameter index. No-op when both inputs are empty."""
    ors = []
    if rk_list:
        ors.append(f"routing_key = ANY(${idx})")
        params.append(rk_list); idx += 1
    if ts:
        ors.append(f"to_tsvector('simple', address) @@ to_tsquery('simple', ${idx})")
        params.append(ts); idx += 1
    if ors:
        filters.append("(" + " OR ".join(ors) + ")")
    return idx


_STOP_WORDS = {"the", "a", "an", "of", "and", "co", "no", "st", "dublin", "ireland"}
_TOKEN_RE   = re.compile(r"[a-z0-9]+")

# Both directions so DB abbreviations (Rd, Ave) match expanded query tokens (Road, Avenue)
# Only include abbreviations that appear in actual PPR address data — avoid short tokens
# like "ct" (court) which match too many unrelated substrings and blow up clusters.
_ABBREV_TO_FULL = {"rd": "road", "ave": "avenue", "dr": "drive", "tce": "terrace",
                   "cres": "crescent", "gdns": "gardens", "sq": "square",
                   "pk": "park", "mt": "mount"}
_FULL_TO_ABBREV = {v: k for k, v in _ABBREV_TO_FULL.items()}


def normalize_for_search(addr: str) -> str:
    """Apply the same normalization as the address_normalized column."""
    return normalize_address(addr)


async def _geocode_db_exact_address(query: str, county: Optional[str] = None) -> "tuple[float, float] | None":
    """Coordinates of our own sales of this address, matched like /search/exact.

    Prefix match on address_normalized (idx_properties_address_normalized_prefix),
    so "42 Mount Carmel Road" finds "42 Mount Carmel Road, Goatstown, Dublin 14"
    in milliseconds. Only used when the matches are one tight cluster, so a street
    name shared by several towns falls through to the later steps. Also tries the
    address without apostrophes: stored rows have both "Patrick's" and "Patricks".
    """
    normalized = normalize_for_search(query)
    if not re.match(r"(\d|apt |unit |flat )", normalized, re.IGNORECASE):
        return None
    county = _county_or_dublin(query, county)
    try:
        row = await asyncio.wait_for(
            db_pool.fetchrow("""
                SELECT AVG(latitude) AS lat, AVG(longitude) AS lon, COUNT(*) AS cnt,
                       COALESCE(STDDEV(latitude), 0)  AS std_lat,
                       COALESCE(STDDEV(longitude), 0) AS std_lon
                FROM (
                    SELECT latitude, longitude
                    FROM properties
                    WHERE (address_normalized ^@ $1 OR address_normalized ^@ $3)
                      AND ($2::text IS NULL OR county = $2)
                      AND latitude IS NOT NULL
                      AND geocode_suspect IS NOT TRUE
                    LIMIT 200
                ) m
            """, normalized, county, normalized.replace("'", "")),
            timeout=2.0,
        )
    except Exception as e:
        logger.warning(f"Exact-address geocode failed for {query!r}: {e}")
        return None
    if not row or not row["cnt"]:
        return None
    if row["std_lat"] < 0.01 and row["std_lon"] < 0.01:
        return float(row["lat"]), float(row["lon"])
    return None


def _address_tokens(s: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(s.lower()) if t not in _STOP_WORDS and len(t) > 1]


# Same expression as idx_properties_address_fts, so these lookups use that GIN index.
_ADDRESS_TSVECTOR = "to_tsvector('simple', COALESCE(address_normalized, address))"
# A token lookup matching more sales than this is too vague to place.
_MAX_TOKEN_MATCHES = 2000
# Ambiguous token matches fall back to those this close to the county's main centre.
_COUNTY_CENTRE_RADIUS_M = 5000
_HOUSE_NUMBER_RE = re.compile(r"^(\d+)[a-z]?\s+(.+)$", re.IGNORECASE)
# Furthest house number either side tried as a neighbour (43 → 23..63).
_MAX_NUMBER_GAP = 20


# Passed as `county` to search every county: the Dublin default is not applied.
ANY_COUNTY = "*"


def _county_or_dublin(query: str, county: Optional[str]) -> Optional[str]:
    """Golden rule: no county in the call or the query text means Dublin.
    ANY_COUNTY lifts it (None: no county filter)."""
    if county == ANY_COUNTY:
        return None
    if not county and not COUNTY_KEYWORDS.search(query.lower()):
        return "Dublin"
    return county


def _dublin_was_assumed(query: str, county: Optional[str]) -> bool:
    """True when nobody chose Dublin: no county passed and none (Dublin included)
    named in the query, so the Dublin default can be dropped when it finds nothing."""
    return (not county and not COUNTY_KEYWORDS.search(query.lower())
            and not _DUBLIN_AS_PLACE.search(query))


# "Dublin" as the county/city, not the street name "Dublin Road" / "Dublin St" that
# most towns have ("Carton Wood, Dublin Road" is in Maynooth).
_DUBLIN_AS_PLACE = re.compile(
    r"\bdublin\b(?!\s+(?:road|rd|street|st|hill|gate|lane|avenue|ave)\b)", re.IGNORECASE)

# Degrees/minutes/seconds as Google Maps shows them: 53°22'19.8"N 8°49'23.3"W
_DMS_RE = re.compile(
    r"^\s*(\d{1,3})\s*°\s*(\d{1,2})\s*['′]\s*(\d{1,2}(?:\.\d+)?)\s*(?:\"|″|'')?\s*([NS])"
    r"[\s,]+(\d{1,3})\s*°\s*(\d{1,2})\s*['′]\s*(\d{1,2}(?:\.\d+)?)\s*(?:\"|″|'')?\s*([EW])\s*$",
    re.IGNORECASE)


def _parse_dms(query: str) -> "tuple[float, float] | None":
    m = _DMS_RE.match(query)
    if not m:
        return None
    lat = int(m[1]) + int(m[2]) / 60 + float(m[3]) / 3600
    lon = int(m[5]) + int(m[6]) / 60 + float(m[7]) / 3600
    return (-lat if m[4].upper() == "S" else lat), (-lon if m[8].upper() == "W" else lon)


# Sentence-style queries: "3 bedroom house in stepaside", "houses for sale in Lucan".
_LEAD_IN_RE = re.compile(
    r"^\s*(?:(?:\d+|one|two|three|four|five)\s*[- ]?(?:bed(?:room)?s?)\s+)?"
    r"(?:(?:semi[- ]detached|detached|terraced|terrace|end of terrace)\s+)?"
    r"(?:houses?|homes?|apartments?|flats?|properties|property|bungalows?|duplex(?:es)?)\s+"
    r"(?:(?:for\s+sale|sold|prices?)\s+)?(?:in|near|around|at)\s+(?=\S)",
    re.IGNORECASE)


def _strip_lead_in(query: str) -> str:
    """'3 bedroom house in stepaside' -> 'stepaside'; other queries unchanged."""
    return _LEAD_IN_RE.sub("", query, count=1)


def _token_tsquery(tokens: list[str], phrase: bool = False) -> str:
    """'mount & carmel & (road | rd)': every token, or its abbreviation/plural, must appear.
    phrase=True: in that order, adjacent ('river <-> walk')."""
    parts = []
    for t in tokens:
        variants = {t}
        alt = _FULL_TO_ABBREV.get(t) or _ABBREV_TO_FULL.get(t)
        if alt:
            variants.add(alt)
        if t.endswith("s") and len(t) > 3:
            variants.add(t[:-1])        # lawns → lawn
        elif not t.endswith("s") and not t.isdigit():
            variants.add(t + "s")       # garden → gardens
        parts.append("(" + " | ".join(sorted(variants)) + ")")
    return (" <-> " if phrase else " & ").join(parts)


async def _geocode_db_nearest_number(query: str, county: Optional[str] = None) -> "tuple[float, float] | None":
    """A numbered address we have no sale for ("43 Mount Carmel Road"): use the sale
    with the nearest house number on the same street (42 or 44), same side of the
    road on a tie. A street's centre can be a kilometre from the house; a neighbour
    is tens of metres away. Probes only the neighbouring addresses on the
    address_normalized prefix index, so a long or common street costs no more than
    a short one. Gives up when the neighbours are spread out, i.e. the street name
    exists in more than one place and the query doesn't say which.
    """
    normalized = normalize_for_search(query)
    m = _HOUSE_NUMBER_RE.match(normalized)
    if not m:
        return None
    number = int(m.group(1))
    street, _, area = m.group(2).partition(",")
    street = street.strip()
    if len(street) < 4:
        return None
    numbers = [n for d in range(1, _MAX_NUMBER_GAP + 1) for n in (number - d, number + d) if n > 0]
    # Stored rows spell it both ways ("Saint Patrick's" / "Saint Patricks").
    spellings = {street, street.replace("'", "")}
    prefixes = [f"{n} {st}" for n in numbers for st in spellings]
    # Each "^@ $n" is a separate index probe; the planner ORs them in one bitmap scan.
    probes = " OR ".join(f"address_normalized ^@ ${i}" for i in range(2, len(prefixes) + 2))
    try:
        rows = await asyncio.wait_for(
            db_pool.fetch(f"""
                SELECT address_normalized, latitude, longitude
                FROM properties
                WHERE ({probes})
                  AND ($1::text IS NULL OR county = $1)
                  AND latitude IS NOT NULL
                  AND geocode_suspect IS NOT TRUE
                LIMIT 500
            """, _county_or_dublin(query, county), *prefixes),
            timeout=2.0,
        )
    except Exception as e:
        logger.warning(f"Nearest-number geocode failed for {query!r}: {e}")
        return None

    # (house number, lat, lon) — the prefix also matches "44 Mount Carmel Roadstone",
    # so require the street to end there.
    on_street = []
    area_tokens = set(_address_tokens(area))
    for r in rows:
        pm = _HOUSE_NUMBER_RE.match(r["address_normalized"])
        rest = pm.group(2) if pm else ""
        if not pm or not any(rest == st or rest.startswith(st + ",") for st in spellings):
            continue
        in_area = area_tokens <= set(_address_tokens(rest))
        on_street.append((int(pm.group(1)), r["latitude"], r["longitude"], in_area))
    # The area in the query ("…, Goatstown") picks between same-named streets.
    if area_tokens and any(s[3] for s in on_street):
        on_street = [s for s in on_street if s[3]]
    if not on_street:
        return None

    gap = min(abs(n - number) for n, *_ in on_street)
    nearest = [s for s in on_street if abs(s[0] - number) == gap]
    best = [s for s in nearest if s[0] % 2 == number % 2] or nearest
    # Neighbours either side must agree (within ~500m), else the street is ambiguous.
    nearby = [s for s in on_street if abs(s[0] - number) <= gap + 2]
    if (max(s[1] for s in nearby) - min(s[1] for s in nearby) > 0.005 or
            max(s[2] for s in nearby) - min(s[2] for s in nearby) > 0.008):
        return None
    return (sum(s[1] for s in best) / len(best), sum(s[2] for s in best) / len(best))


async def _token_cluster(tsquery: str, county: Optional[str],
                         near: "tuple[float, float] | None" = None) -> "dict | None":
    """Centre, count and spread of sales matching tsquery, optionally only within
    _COUNTY_CENTRE_RADIUS_M of `near` (lat, lon)."""
    near_sql = ""
    params = [tsquery, county]
    if near:
        near_sql = f"AND ST_DWithin(geog, ST_MakePoint($4, $3)::geography, {_COUNTY_CENTRE_RADIUS_M})"
        params += [near[0], near[1]]
    try:
        return await asyncio.wait_for(
            db_pool.fetchrow(f"""
                SELECT AVG(latitude)              AS lat,
                       AVG(longitude)             AS lon,
                       COUNT(*)                   AS cnt,
                       COALESCE(STDDEV(latitude),  0) AS std_lat,
                       COALESCE(STDDEV(longitude), 0) AS std_lon
                FROM (
                    SELECT latitude, longitude
                    FROM properties
                    WHERE {_ADDRESS_TSVECTOR} @@ to_tsquery('simple', $1)
                      AND ($2::text IS NULL OR county = $2)
                      AND latitude IS NOT NULL
                      AND geocode_suspect IS NOT TRUE
                      {near_sql}
                    LIMIT {_MAX_TOKEN_MATCHES + 1}
                ) m
            """, *params),
            timeout=2.0,
        )
    except Exception as e:
        logger.warning(f"Token geocode failed for {tsquery!r}: {e}")
        return None


async def _geocode_db_tokens(query: str, county: Optional[str] = None) -> "tuple[float, float] | None":
    """Match query against DB by requiring all significant tokens to appear in the address.
    Each token also matches its abbreviated/expanded form (road↔rd, avenue↔ave, etc.)
    and its plural/singular, via full-text search on idx_properties_address_fts.
    Returns centroid if matching rows form a tight cluster.
    Single-token queries (e.g. "Rathmines") use a tighter stddev threshold to avoid
    false positives from common words; more than _MAX_TOKEN_MATCHES sales is too vague.
    A name found all over the county ("Main Street" + Cork) falls back to the matches
    near the county's main centre (Cork city), as Mapbox's proximity hint used to.
    """
    tokens = _address_tokens(normalize_for_search(query))
    if not tokens:
        return None
    result = await _token_numbered_lookup(tokens, query, county)
    # Words the stored address may lack: "rear of", "upper"/"lower", and a trailing
    # county ("..., county kerry"), which becomes the county filter instead.
    relaxed, hint = _relax_tokens(tokens)
    if result is None and relaxed and relaxed != tokens:
        result = await _token_numbered_lookup(relaxed, query, hint or county)
    return result


async def _token_numbered_lookup(tokens: list, query: str, county: Optional[str]) -> "tuple[float, float] | None":
    result = await _token_lookup(tokens, query, county)
    # A house number we have no sale for ("135 Athlumney Castle"): the estate/street
    # it's on still places it.
    if result is None and tokens[0].isdigit() and len(tokens) >= 3:
        result = await _token_lookup(tokens[1:], query, county)
    return result


_RELAX_WORDS = {"rear", "upper", "upr", "lower", "lr", "county"}


def _relax_tokens(tokens: list) -> "tuple[list, Optional[str]]":
    """Tokens without qualifier words the register often leaves out, and without a
    trailing county name, returned as the county hint:
    ['rear', '34', 'upper', 'william', 'street', 'listowel', 'county', 'kerry'] ->
    (['34', 'william', 'street', 'listowel'], 'Kerry')."""
    hint = None
    if len(tokens) >= 2 and tokens[-1] in _COUNTY_NAMES and tokens[-1] != "dublin":
        hint = tokens[-1].title()
        tokens = tokens[:-1]
    return [t for t in tokens if t not in _RELAX_WORDS], hint


async def _token_lookup(tokens: list, query: str, county: Optional[str]) -> "tuple[float, float] | None":
    # Single-token queries need a tighter cluster to avoid false positives
    std_threshold = 0.02 if len(tokens) >= 2 else 0.01
    tsquery = _token_tsquery(tokens)
    county = _county_or_dublin(query, county)

    def tight(row) -> bool:
        return bool(row and row["cnt"] and row["cnt"] <= _MAX_TOKEN_MATCHES
                    and row["std_lat"] < std_threshold and row["std_lon"] < std_threshold)

    row = await _token_cluster(tsquery, county)
    if row and not row["cnt"]:
        return None
    # "River Walk" also matches "Brookdale Walk, River Valley": try the words as a phrase.
    if not tight(row) and len(tokens) >= 2:
        phrase_row = await _token_cluster(_token_tsquery(tokens, phrase=True), county)
        if tight(phrase_row):
            row = phrase_row
    if not tight(row) and county:
        centre = await _geocode_place(county, county)
        if centre:
            row = await _token_cluster(tsquery, county, near=centre)
    if tight(row):
        return float(row["lat"]), float(row["lon"])
    return None


async def _geocode_db_tokens_anywhere(query: str) -> "tuple[float, float] | None":
    """The token lookup without the Dublin default, for a street or estate the
    Dublin search found nothing for ("tipperstown" -> Tipperstown Walk, Naas). The
    matches must sit mostly in one county and mostly together (places.dominant_cluster),
    so a name used in many places ("chase") still fails."""
    tokens = _address_tokens(normalize_for_search(query))
    if tokens and tokens[0].isdigit():
        tokens = tokens[1:]
    if not tokens:
        return None
    try:
        rows = await asyncio.wait_for(
            db_pool.fetch(f"""
                SELECT county, latitude, longitude
                FROM properties
                WHERE {_ADDRESS_TSVECTOR} @@ to_tsquery('simple', $1)
                  AND latitude IS NOT NULL
                  AND geocode_suspect IS NOT TRUE
                LIMIT {_MAX_TOKEN_MATCHES + 1}
            """, _token_tsquery(tokens)),
            timeout=2.0,
        )
    except Exception as e:
        logger.warning(f"Any-county token geocode failed for {query!r}: {e}")
        return None
    if len(rows) > _MAX_TOKEN_MATCHES:
        return None
    return dominant_cluster([dict(r) for r in rows])


_OTHER_COUNTIES = (
    r"(?:carlow|cork|galway|limerick|waterford|kilkenny|wexford|wicklow|kildare|meath|louth|"
    r"cavan|monaghan|donegal|sligo|mayo|roscommon|leitrim|longford|westmeath|offaly|"
    r"laois|tipperary|clare|kerry)"
)
# A county outside Dublin named in the query text: after "Co"/"County", or ending a
# comma part ("Ennis, Clare", "fairfield road cork", "Galway City"). A county word
# inside a name ("25 Clare Road", "Cork Street", "Clare Hall") doesn't count, so those
# keep the Dublin default.
COUNTY_KEYWORDS = re.compile(
    rf"\b(?:co|county)\.?\s*{_OTHER_COUNTIES}\b"
    rf"|\b{_OTHER_COUNTIES}(?:\s+(?:city|town))?\s*(?:,|$)",
    re.IGNORECASE,
)
async def _geocode_place(query: str, county: Optional[str] = None,
                         parse=parse_query, anywhere: bool = False) -> "tuple[float, float] | None":
    """Resolve a town/suburb/locality name ("Swords, Dublin", "Limerick City") to the
    centre of its sales, from the `places` table (scripts/build_places.py). `parse`
    picks the names to try (parse_localities: the later parts of the query).
    anywhere=True: the name's main county, whatever the county filter, unless the
    query itself names a county ("Ballinasloe" -> Galway, "Ballinasloe, Mayo" -> None)."""
    names, hint = parse(query, None if anywhere else county)
    if not names or (anywhere and hint):
        return None
    # Word runs also look up the query's single words, to spot a town in another county.
    windows = query_windows(query) if parse is parse_word_runs else []
    try:
        rows = await db_pool.fetch(
            "SELECT name, county, latitude, longitude, sales, counties FROM places WHERE name = ANY($1)",
            list({*names, *windows}),
        )
    except Exception as e:
        logger.warning(f"Place lookup failed for {query!r}: {e}")
        return None
    rows = [dict(r) for r in rows]
    if anywhere:
        return pick_dominant_place(rows, names)
    if windows:
        return pick_word_run_place(rows, names, hint, windows)
    return pick_place(rows, names, hint)


async def _flag_bad_geocode(eircode: str):
    """Flag properties with this Eircode for priority re-geocoding.
    Fire-and-forget task to avoid blocking geocoding response."""
    try:
        await db_pool.execute("""
            UPDATE properties
            SET geocode_quality_issue = TRUE
            WHERE REPLACE(UPPER(eircode), ' ', '') = $1
              AND geocode_quality_issue = FALSE
        """, eircode.replace(' ', '').upper())
        logger.info(f"Flagged Eircode {eircode} for priority re-geocoding")
    except Exception as e:
        logger.error(f"Failed to flag bad geocode for {eircode}: {e}")


async def _routing_key_centroid(routing_key: str):
    """{lat, lon, cnt} for a routing key from the routing_key_stats materialized view,
    or None. Averaging the sales on the fly scanned the whole table (~20s for "D14")."""
    return await db_pool.fetchrow("""
        SELECT centroid_lat AS lat, centroid_lon AS lon, geocoded_count AS cnt
        FROM routing_key_stats
        WHERE routing_key = $1 AND centroid_lat IS NOT NULL
    """, routing_key)


_COUNTY_NAMES = {
    "carlow", "cavan", "clare", "cork", "donegal", "dublin", "galway", "kerry", "kildare",
    "kilkenny", "laois", "leitrim", "limerick", "longford", "louth", "mayo", "meath",
    "monaghan", "offaly", "roscommon", "sligo", "tipperary", "waterford", "westmeath",
    "wexford", "wicklow",
}


async def _geocode_county(query: str) -> "tuple[float, float] | None":
    """A bare county name ("dublin", "Co. Cork", "County Meath"): its main town when
    one shares the name (Cork → Cork city), else the centre of the county's sales
    from routing_key_stats (no main town of that name: Dublin, Meath, Kerry …)."""
    name = re.sub(r"^(co\.?|county)\s+|\s+county$", "", query.strip().lower()).strip()
    if name not in _COUNTY_NAMES:
        return None
    county = name.title()
    town = await _geocode_place(name, county)
    if town:
        return town
    row = await db_pool.fetchrow("""
        SELECT SUM(centroid_lat * geocoded_count) / SUM(geocoded_count) AS lat,
               SUM(centroid_lon * geocoded_count) / SUM(geocoded_count) AS lon
        FROM routing_key_stats
        WHERE primary_county = $1 AND centroid_lat IS NOT NULL AND geocoded_count > 0
    """, county)
    if row and row["lat"] is not None:
        return float(row["lat"]), float(row["lon"])
    return None


async def _geocode_eircode(norm: str, routing_key_fallback: bool) -> "Optional[tuple[float, float, str]]":
    """(lat, lon, source) for a normalised Eircode: our own sales with it, then the
    eircode_reference snapshot, then (if allowed) its routing-key centroid."""
    prefix = norm[:3]

    # Get routing key centroid for quality validation
    rk_row = await _routing_key_centroid(prefix)

    def near_routing_key(lat: float, lon: float) -> bool:
        # Rough distance check (0.05° lat ≈ 5km; lon degrees are smaller at this latitude).
        # Without enough routing key data to validate against, trust the match.
        if not rk_row or (rk_row["cnt"] or 0) < 5:
            return True
        return abs(lat - float(rk_row["lat"])) < 0.05 and abs(lon - float(rk_row["lon"])) < 0.08

    # Try exact eircode
    row = await db_pool.fetchrow("""
        SELECT AVG(latitude) AS lat, AVG(longitude) AS lon, COUNT(*) AS cnt
        FROM properties
        WHERE latitude IS NOT NULL
          AND geocode_suspect IS NOT TRUE
          AND REPLACE(UPPER(eircode), ' ', '') = $1
    """, norm)

    if row and (row["cnt"] or 0) >= 1:
        exact_lat, exact_lon = float(row["lat"]), float(row["lon"])
        # Validate: exact coordinates should be within ~5km of routing key centroid
        # Reject if too far away (indicates bad geocoding data)
        if near_routing_key(exact_lat, exact_lon):
            return exact_lat, exact_lon, "db_exact"
        logger.warning(f"Eircode {norm} coordinates ({exact_lat:.5f}, {exact_lon:.5f}) too far from routing key {prefix} centroid, using centroid instead")
        # Flag properties with bad geocoding for priority re-geocoding
        asyncio.create_task(_flag_bad_geocode(norm))

    # Exact match not in PPR or failed validation — try eircode_reference table
    # This table contains pre-computed Eircode centroids from all PPR properties with Eircodes
    ref_row = await db_pool.fetchrow("""
        SELECT latitude, longitude, property_count, source
        FROM eircode_reference r
        WHERE r.eircode = $1
          -- a June snapshot of our geocodes: skip it where those sales are now flagged
          AND NOT EXISTS (SELECT 1 FROM properties p
                          WHERE REPLACE(UPPER(p.eircode), ' ', '') = r.eircode
                            AND p.geocode_suspect)
    """, norm)

    # The reference table is a snapshot of our own geocodes, so it holds the same bad
    # points (D11 R288, College View Ballymun, sat in Lusk): validate it the same way.
    if ref_row and near_routing_key(float(ref_row["latitude"]), float(ref_row["longitude"])):
        return float(ref_row["latitude"]), float(ref_row["longitude"]), "db_eircode_ref"

    # Still no match — use routing key centroid (already fetched above)
    if routing_key_fallback and rk_row and (rk_row["cnt"] or 0) >= 1:
        return float(rk_row["lat"]), float(rk_row["lon"]), "db_routing_key"
    return None


_DUBLIN_DISTRICT_RE = re.compile(
    r"(?<!\bapt )(?<!\bapartment )(?<!\bblock )(?<!\bunit )(?<!\bflat )"
    r"\bd\s?0?(1[0-8]|[1-9]|20|22|24|6w)\b(?=\s*(?:,|$))", re.IGNORECASE)


def _expand_dublin_district(query: str) -> str:
    """"grace park manor d9" -> "grace park manor Dublin 9" (D6W -> Dublin 6W)."""
    return _DUBLIN_DISTRICT_RE.sub(lambda m: f"Dublin {m.group(1).upper()}", query)


async def resolve_location(query: str, county: Optional[str] = None,
                           log_miss: bool = True) -> "tuple[float, float, str]":
    """Return (lat, lon, source) for an address, eircode, or 'lat,lon' string.

    Resolution order:
      1. Raw coordinates passthrough
      2. Cache hit
      3. Routing key (D02, H91) → DB   (centroid of all properties with that Eircode prefix)
      4. Eircode → DB exact match      (fast indexed lookup with validation from properties table)
      5. Eircode → Reference table     (pre-computed Eircode centroids from 222k Eircodes)
      5b. Eircode inside the query     ("a92ek06 laytown": steps 4-5, else the rest of the
                                        query, else the Eircode's routing key)
      6. County name → county centre   (its same-named town, else routing_key_stats: "dublin")
      7. Exact address → DB            (prefix match on address_normalized, as /search/exact)
      8. Nearest house number → DB     (43 Mount Carmel Road → sale at No. 42/44)
      9. Place name → places table     (town/suburb centres built from our own sales)
      10. Token-based DB lookup        (full-text, tight clusters: estates, developments)
      11. Later parts → places table   (locality the query ends with: "Drumlaney, Redhills")
      11b. Word runs → places table    (an estate inside the query: "6 The Chase")
      12. Place name, any county       (a town outside the county filter: "Ballinasloe")
      13. Steps 7, 8, 10 in any county (only when Dublin was assumed, not chosen:
                                        "tipperstown" -> Tipperstown Walk, Naas)
    Anything else is logged to search_failures (no_location) and raises 404.

    Source values: 'raw', 'cache', 'db_routing_key', 'db_exact', 'db_eircode_ref', 'db_county', 'db_address', 'db_neighbour', 'db_place', 'db_tokens', 'db_locality', 'db_place_words', 'db_place_elsewhere', 'db_address_elsewhere', 'db_neighbour_elsewhere', 'db_tokens_elsewhere'
    """
    # 1. Raw coordinates
    coord_match = re.match(r"^(-?\d+\.?\d*)\s*,\s*(-?\d+\.?\d*)$", query.strip())
    if coord_match:
        return float(coord_match.group(1)), float(coord_match.group(2)), "raw"
    dms = _parse_dms(query)
    if dms:
        return dms[0], dms[1], "raw"

    query = _strip_lead_in(query)

    # Every sale is in Ireland, so a trailing country adds nothing ("Carlow, Ireland").
    stripped = re.sub(r"(?<!northern)(?<!northern )[\s,]*\b(?:republic of )?ireland\s*$", "", query.strip(), flags=re.IGNORECASE)
    if stripped:
        query = stripped

    # 2. Cache hit (v4 namespace - includes county for disambiguation)
    cached = cache.get("geocode_v4", {"q": query, "county": county or ""})
    if cached is not None:
        # The real source, not "cache": valuations weigh a county centre or a
        # neighbour's house differently from the address itself.
        return cached["lat"], cached["lon"], cached.get("source", "cache")

    def _cache_and_return(lat: float, lon: float, source: str) -> "tuple[float, float, str]":
        cache.set("geocode_v4", {"q": query, "county": county or ""},
                  {"lat": lat, "lon": lon, "source": source}, TTL_GEOCODE)
        return lat, lon, source

    # 3a. Routing key (3-char Eircode prefix like D02, H91) — centroid of all properties
    # with that prefix, precomputed in routing_key_stats (302 rows, refreshed on import).
    if _looks_like_routing_key(query):
        norm = query.strip().upper()
        rk_row = await _routing_key_centroid(norm)

        if rk_row and (rk_row["cnt"] or 0) >= 1:
            return _cache_and_return(float(rk_row["lat"]), float(rk_row["lon"]), "db_routing_key")

    # 3b. Eircode — fast indexed DB lookup with routing key validation
    if _looks_like_eircode(query):
        result = await _geocode_eircode(_normalise_eircode(query), routing_key_fallback=True)
        if result:
            return _cache_and_return(*result)

    # 3b'. An Eircode inside a longer query ("a92ek06 laytown", "..., k36 cf98, ireland").
    # Only a real hit counts first: no routing-key fallback yet, so a street word that
    # happens to look like an Eircode can't drag the search to a district centre.
    # Not in our data: place the rest of the query ("laytown"), and only then fall
    # back to the Eircode's routing-key centre.
    embedded, rest = _find_eircode(query)
    if embedded and rest:
        result = await _geocode_eircode(embedded, routing_key_fallback=False)
        if result:
            return _cache_and_return(*result)
        try:
            return await resolve_location(rest, county, log_miss=False)
        except HTTPException:
            result = await _geocode_eircode(embedded, routing_key_fallback=True)
            if result:
                return _cache_and_return(*result)

    # 3b''. Dublin district shorthand: stored addresses say "Dublin 9", not "D9"
    # ("drumcondra grace park manor d9"). Last word or before a comma only, and not
    # after apt/block/unit, so "Apartment D1, The Courtyard" stays as typed.
    expanded = _expand_dublin_district(query)
    if expanded != query and county in (None, "Dublin"):
        try:
            return _cache_and_return(*await resolve_location(expanded, county, log_miss=False))
        except HTTPException:
            pass

    # 3c. A bare county name ("dublin", "Co. Meath").
    result = await _geocode_county(query)
    if result:
        return _cache_and_return(*result, "db_county")

    # 4a. This exact address in our own sales (same match as /search/exact). An
    # address we hold must never depend on the slow token scan.
    result = await _geocode_db_exact_address(query, county)
    if result:
        return _cache_and_return(*result, "db_address")

    # 4b. A numbered address we have no sale for: its nearest neighbour on the street.
    result = await _geocode_db_nearest_number(query, county)
    if result:
        return _cache_and_return(*result, "db_neighbour")

    # 4c. Place name — towns, suburbs and localities ("Swords, Dublin", "Ranelagh").
    # Our own sales-derived centres; Nominatim ranked same-named roads above towns.
    result = await _geocode_place(query, county)
    if result:
        return _cache_and_return(*result, "db_place")

    # 4c'. A bare town name from outside the county filter ("Kenmare" with the Dublin
    # default) is the town, not a same-named Dublin street ("Kenmare Parade"): try it
    # before the token scan. Anything with a street, number or county still goes on.
    if is_bare_place(query):
        result = await _geocode_place(query, county, anywhere=True)
        if result:
            return _cache_and_return(*result, "db_place_elsewhere")

    # 4d. Token-based DB lookup — every significant word in the address (Rd↔Road,
    # plurals), accepted only as a tight cluster: developments, estates, streets.
    result = await _geocode_db_tokens(query, county)
    if result:
        return _cache_and_return(*result, "db_tokens")

    # 4e. The locality the query ends with, when the first part is unknown
    # ("Drumlaney, Redhills" -> Redhills). Last, so streets found above stay precise.
    result = await _geocode_place(query, county, parse=parse_localities)
    if result:
        return _cache_and_return(*result, "db_locality")

    # 4e'. An estate or place name inside a longer query: "6 The Chase" or "The Chase
    # Stillorgan" -> The Chase (the register lists its homes by block, so no sale reads
    # "6 The Chase"). Multi-word runs only, after every street-level step.
    result = await _geocode_place(query, county, parse=parse_word_runs)
    if result:
        return _cache_and_return(*result, "db_place_words")

    # 4f. A town outside the county filter ("Ballinasloe" with the Dublin default):
    # only now, so a Dublin match above always wins.
    result = await _geocode_place(query, county, anywhere=True)
    if result:
        return _cache_and_return(*result, "db_place_elsewhere")

    # 4g. Dublin was only assumed (no county chosen or typed) and found nothing: the
    # same address, house-number and street lookups in every county.
    if _dublin_was_assumed(query, county):
        for step, source in ((_geocode_db_exact_address, "db_address_elsewhere"),
                             (_geocode_db_nearest_number, "db_neighbour_elsewhere")):
            result = await step(query, ANY_COUNTY)
            if result:
                return _cache_and_return(*result, source)
        result = await _geocode_db_tokens_anywhere(query)
        if result:
            return _cache_and_return(*result, "db_tokens_elsewhere")

    # Nothing in our data. Search uses no external geocoder (no Mapbox): log the
    # miss to search_failures (scripts/failures_report.py) and give up.
    if log_miss:
        asyncio.create_task(_log_search_failure("/search", query, county, "no_location"))
    raise HTTPException(status_code=404, detail=f"Could not geocode: {query}")


# Valuations place addresses with this same lookup (valuation/geocoder.py), so the
# results page and its "Run valuation report" button always agree on where a home is.
try:
    from valuation.geocoder import set_location_resolver
    set_location_resolver(resolve_location)
except ImportError as e:
    logger.error(f"❌ Valuation geocoder not wired to resolve_location: {e}")


async def _log_search_failure(endpoint: str, query: Optional[str], county: Optional[str],
                              reason: str, detail: Optional[str] = None) -> None:
    """Record a search that failed (reason: no_location, no_results, error). Fire and forget."""
    if not usage.query_logging_enabled():
        return
    try:
        await db_pool.execute(
            "INSERT INTO search_failures (endpoint, query, county, reason, detail) "
            "VALUES ($1, $2, $3, $4, $5)", endpoint, query, county, reason, detail)
    except Exception as e:
        logger.warning(f"Search failure logging failed for {query!r}: {e}")


# ---------------------------------------------------------------------------
# Background eircode enrichment — demand-driven via Autoaddress.com
# ---------------------------------------------------------------------------

async def _aa_lookup_one(client: httpx.AsyncClient, address: str, county: str) -> "str | None":
    """Single Autoaddress lookup: autocomplete → lookup → postcode."""
    query = f"{address}, {county}" if county else address
    headers = {
        "Authorization": f"Bearer {AUTOADDRESS_KEY}",
        "User-Agent": USER_AGENT,
    }
    try:
        r = await client.get(AA_AUTOCOMPLETE,
                             params={"key": AUTOADDRESS_KEY, "address": query},
                             headers=headers, timeout=8.0)
        if r.status_code != 200:
            return None
        options = r.json().get("options", [])
        if not options:
            return None
        lookup_href = options[0]["link"]["href"]
        r2 = await client.get(lookup_href, headers=headers, timeout=8.0)
        if r2.status_code != 200:
            return None
        postcode = r2.json().get("address", {}).get("postcode", {}).get("value", "").strip()
        return postcode or None
    except Exception as e:
        logger.debug(f"AA lookup failed for {query!r}: {e}")
        return None


async def _enrich_eircodes(props: list[dict]) -> None:
    """Fire-and-forget: enrich up to 5 eircode-less properties per search result."""
    if not AUTOADDRESS_KEY:
        return
    targets = [p for p in props if not p.get("eircode") and p.get("address")][:5]
    if not targets:
        return

    async def _enrich_one(prop: dict) -> None:
        async with _aa_semaphore:
            eircode = await _aa_lookup_one(client, prop["address"], prop.get("county") or "")
            if eircode:
                try:
                    await db_pool.execute(
                        "UPDATE properties SET eircode = $1 WHERE id = $2 AND eircode IS NULL",
                        eircode, prop["id"]
                    )
                    logger.info(f"Enriched eircode for ID {prop['id']}: {eircode}")
                except Exception as e:
                    logger.debug(f"Eircode DB write failed for ID {prop['id']}: {e}")

    async with httpx.AsyncClient() as client:
        await asyncio.gather(*[_enrich_one(p) for p in targets], return_exceptions=True)


async def _log_search_query(
    query: str,
    resolved_lat: float,
    resolved_lon: float,
    radius_km: float,
    result_count: int,
    elapsed_ms: int,
    county_filter: Optional[str],
    min_price: Optional[int],
    max_price: Optional[int],
    min_year: Optional[int],
    max_year: Optional[int],
    geocode_source: str,
    user_agent: Optional[str],
    ip_address: Optional[str],
) -> None:
    """Log search query to search_log table for analytics. Fire and forget — errors are ignored."""
    if not usage.query_logging_enabled():
        return
    try:
        await db_pool.execute("""
            INSERT INTO search_log (
                query, resolved_lat, resolved_lon, radius_km, result_count, elapsed_ms,
                county_filter, min_price, max_price, min_year, max_year,
                geocode_source, user_agent, ip_address
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
        """, query, resolved_lat, resolved_lon, radius_km, result_count, elapsed_ms,
            county_filter, min_price, max_price, min_year, max_year,
            geocode_source, user_agent, ip_address)
    except Exception as e:
        logger.debug(f"Search query logging failed: {e}")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

async def _db_status() -> str:
    """'ok', 'connecting' (pool not up yet) or 'unavailable' (SELECT 1 failed/slow)."""
    if db_pool is None:
        return "connecting"
    async def ping():
        async with db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    try:
        await asyncio.wait_for(ping(), timeout=3)
        return "ok"
    except Exception as e:
        logger.warning(f"Health DB check failed: {e}")
        return "unavailable"


@app.get("/health")
async def health():
    # Always 200: this is Railway's deploy healthcheck, and a slow DB must not
    # fail deploys (see _init_db_pool_with_retry). Use /health/db for alerting.
    stats = cache.stats()
    return {
        "status": "ok",
        "database": await _db_status(),
        "cache": {
            "hit_rate": f"{stats['hit_rate']:.1%}",
            "size": f"{stats['size']}/{stats['max_size']}",
            "utilization": f"{stats['size'] / stats['max_size'] * 100:.0f}%"
        }
    }


@app.get("/health/db")
async def health_db():
    """503 unless the database answers SELECT 1 within 3s. For uptime monitors."""
    status = await _db_status()
    return JSONResponse(status_code=200 if status == "ok" else 503, content={"database": status})


@app.get("/geocode")
async def geocode(
    request: Request,
    q: str = Query(..., description="Address, Eircode, or 'lat,lon'"),
    county: Optional[str] = None,
):
    """Resolve a query to (lat, lon) without running a property search."""
    _rate_limit_check(request, 60, "geocode")
    lat, lon, _source = await resolve_location(q, county=county)
    return {"lat": lat, "lon": lon}


# /search sort options: most recent first (default), nearest first, highest price first.
# The price sort also drops bulk sales (BULK_ADDR_FILTER): a €19M "74 Apartments at"
# row would otherwise top every list as if it were one home.
SEARCH_ORDER = {
    "date": "sale_date DESC, distance_m",
    "distance": "distance_m",
    "price": "price DESC, sale_date DESC",
}


@app.get("/search")
async def search(
    request: Request,
    q: str = Query(..., description="Address, Eircode, or 'lat,lon'"),
    radius_km: float = Query(1.0, ge=0.1, le=20.0, description="Search radius in km"),
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    min_year: Optional[int] = None,
    max_year: Optional[int] = None,
    county: Optional[str] = None,
    locality: Optional[str] = Query(None, description="Comma-separated area locality terms; keep results whose address matches one (OR a routing_keys match). Used by area pages."),
    routing_keys: Optional[str] = Query(None, description="Comma-separated eircode routing keys; keep results in one (OR a locality match). Used by area pages."),
    limit: int = Query(200, ge=1, le=500),
    sort: str = Query("date", regex="^(date|distance|price)$"),
    nearest: bool = Query(False, description="Lead with the two sales within 200m of the point (home search list)"),
):
    start_time = time.time()
    _rate_limit_check(request, 60, "search")
    _daily_limit_check(request, SEARCH_DAILY_LIMIT, "search")

    # Area-page locality filter (see _append_area_filter). Parsed once, reused by
    # both the county-first block and the radius-expansion loop below.
    area_ts = _locality_tsquery(locality)
    area_rk = _parse_routing_keys(routing_keys)

    # Normalize query for consistent caching (case-insensitive, whitespace normalized)
    normalized_q = normalize_query(q)
    cache_params = {"q": normalized_q, "radius_km": radius_km, "min_price": min_price,
                    "max_price": max_price, "min_year": min_year, "max_year": max_year,
                    "county": county, "locality": locality, "routing_keys": routing_keys,
                    "limit": limit, "sort": sort, "nearest": nearest}
    cached = cache.get("search", cache_params)
    if cached is not None:
        # Return cached result with proper headers
        headers = {
            "Cache-Control": "public, s-maxage=300, stale-while-revalidate=600",
            "CDN-Cache-Control": "max-age=300",
            "Vary": "Accept-Encoding",
        }
        return SafeJSONResponse(content=cached, headers=headers)

    # A county typed in the query beats the Dublin default the home page sends
    # ("1 Wellington Place, Trim, County Meath" with county=Dublin).
    if county and county.lower() == "dublin" and COUNTY_KEYWORDS.search(q.lower()):
        county = None

    try:
        lat, lon, geocode_source = await resolve_location(q, county=county, log_miss=not county)
    except HTTPException as e:
        # A place outside the chosen county ("Nobber" with the Dublin filter): locate
        # it without the county; the county filter is then dropped below.
        if e.status_code != 404 or not county:
            raise
        lat, lon, geocode_source = await resolve_location(q)

    # Strategy: Try original radius with county filter first.
    # If no results at original radius AND county filter is set, retry without county filter before expanding radius.
    # This ensures Nobber (Meath) with county=Dublin gets Meath results, not distant Dublin results.
    MIN_RESULTS = 5
    MAX_RADIUS_KM = 20.0
    RADIUS_INCREMENTS = [radius_km, radius_km * 2, radius_km * 3, radius_km * 5, radius_km * 10, MAX_RADIUS_KM]

    rows = []
    actual_radius = radius_km
    radius_expanded = False
    county_filter_removed = False

    # Try with county filter first (if provided)
    if county:
        # geocode_suspect: hide rows whose stored coordinate is known-wrong
        # (eircode routing key far from the point, or a fallback street/locality
        # centroid shared by many distinct addresses). Prevents e.g. a Kerry
        # property surfacing in a Howth radius search until it is re-geocoded.
        filters = ["ST_DWithin(geog, ST_MakePoint($2, $1)::geography, $3)", "geocode_suspect IS NOT TRUE", STATS_EXCLUDE_FILTER]
        if sort == "price":
            filters.append(BULK_ADDR_FILTER)
        params  = [lat, lon, radius_km * 1000]
        idx     = 4

        if min_price is not None:
            filters.append(f"price >= ${idx}"); params.append(min_price); idx += 1
        if max_price is not None:
            filters.append(f"price <= ${idx}"); params.append(max_price); idx += 1
        if min_year is not None:
            filters.append(f"EXTRACT(YEAR FROM sale_date) >= ${idx}"); params.append(min_year); idx += 1
        if max_year is not None:
            filters.append(f"EXTRACT(YEAR FROM sale_date) <= ${idx}"); params.append(max_year); idx += 1
        filters.append(f"LOWER(county) = LOWER(${idx})"); params.append(county); idx += 1
        idx = _append_area_filter(filters, params, idx, area_ts, area_rk)

        where = " AND ".join(filters)
        params.append(limit)

        rows = await db_pool.fetch(f"""
            SELECT
                id, sale_date, address, county, eircode, price,
                not_full_market_price, vat_exclusive, description,
                size_description, latitude, longitude,
                routing_key, bedrooms, property_type,
                {PRICE_INCL_VAT} AS price_incl_vat,
                ST_Distance(geog, ST_MakePoint($2, $1)::geography) AS distance_m
            FROM properties
            WHERE {where}
            ORDER BY {SEARCH_ORDER[sort]}
            LIMIT ${idx}
        """, *params)

        # If no results with county filter at original radius, remove filter and try again
        if len(rows) == 0:
            logger.info(f"No results at {radius_km}km with county filter '{county}' for query '{q}', removing county filter")
            county_filter_removed = True

    # Main search loop (with or without county filter)
    if len(rows) < MIN_RESULTS:
        for attempt_radius in RADIUS_INCREMENTS:
            if attempt_radius > MAX_RADIUS_KM:
                attempt_radius = MAX_RADIUS_KM

            filters = ["ST_DWithin(geog, ST_MakePoint($2, $1)::geography, $3)", "geocode_suspect IS NOT TRUE", STATS_EXCLUDE_FILTER]
            if sort == "price":
                filters.append(BULK_ADDR_FILTER)
            params  = [lat, lon, attempt_radius * 1000]
            idx     = 4

            if min_price is not None:
                filters.append(f"price >= ${idx}"); params.append(min_price); idx += 1
            if max_price is not None:
                filters.append(f"price <= ${idx}"); params.append(max_price); idx += 1
            if min_year is not None:
                filters.append(f"EXTRACT(YEAR FROM sale_date) >= ${idx}"); params.append(min_year); idx += 1
            if max_year is not None:
                filters.append(f"EXTRACT(YEAR FROM sale_date) <= ${idx}"); params.append(max_year); idx += 1
            # Only add county filter if not removed
            if county and not county_filter_removed:
                filters.append(f"LOWER(county) = LOWER(${idx})"); params.append(county); idx += 1
            idx = _append_area_filter(filters, params, idx, area_ts, area_rk)

            where = " AND ".join(filters)
            params.append(limit)

            rows = await db_pool.fetch(f"""
                SELECT
                    id, sale_date, address, county, eircode, price,
                    not_full_market_price, vat_exclusive, description,
                    size_description, latitude, longitude,
                    routing_key, bedrooms, property_type,
                    {PRICE_INCL_VAT} AS price_incl_vat,
                    ST_Distance(geog, ST_MakePoint($2, $1)::geography) AS distance_m
                FROM properties
                WHERE {where}
                ORDER BY {SEARCH_ORDER[sort]}
                LIMIT ${idx}
            """, *params)

            actual_radius = attempt_radius

            # If we have enough results or reached max radius, stop expanding
            if len(rows) >= MIN_RESULTS or attempt_radius >= MAX_RADIUS_KM:
                if attempt_radius != radius_km:
                    radius_expanded = True
                    logger.info(f"Auto-expanded radius from {radius_km}km to {actual_radius}km for query '{q}' "
                              f"(found {len(rows)} results)")
                break

    # With nearest=1 (the home search list), sorted by date or value, the two sales
    # closest to the searched point (within 200m) still lead the list, tagged "nearest". Not on area pages (locality
    # filters: their centre is not a home), and not the searched address's own sales,
    # which the page shows as "This address" from /search/exact.
    nearest_ids: set = set()
    if nearest and rows and sort != "distance" and not (area_ts or area_rk):
        own = normalize_for_search(q)
        if not re.match(r"(\d|apt |unit |flat )", own, re.IGNORECASE):
            own = None         # not an address: there are no "own" sales to skip
        near_rows = await db_pool.fetch(f"""
            SELECT
                id, sale_date, address, county, eircode, price,
                not_full_market_price, vat_exclusive, description,
                size_description, latitude, longitude,
                routing_key, bedrooms, property_type,
                {PRICE_INCL_VAT} AS price_incl_vat,
                ST_Distance(geog, ST_MakePoint($2, $1)::geography) AS distance_m
            FROM properties
            WHERE {where}
              AND ST_DWithin(geog, ST_MakePoint($2, $1)::geography, 200)
              AND (${idx}::text IS NULL OR NOT address_normalized ^@ ${idx}::text)
            ORDER BY distance_m
            LIMIT 2
        """, *params[:-1], own)
        nearest_ids = {r["id"] for r in near_rows}
        rows = near_rows + [r for r in rows if r["id"] not in nearest_ids][:max(0, limit - len(near_rows))]

    result = {
        "center": {"lat": lat, "lon": lon},
        "radius_km": actual_radius,
        "radius_expanded": radius_expanded,
        "county_filter_removed": county_filter_removed,
        "requested_radius_km": radius_km,
        "count": len(rows),
        "results": [{**serialize_row(r), **({"nearest": True} if r["id"] in nearest_ids else {})}
                    for r in rows],
    }

    # CRITICAL: Monitor county filter breaches
    if county and not county_filter_removed and len(rows) > 0:
        result_counties = {r["county"] for r in result["results"]}
        if county not in result_counties or len(result_counties) > 1:
            # Alert: county filter not working correctly!
            wrong_county_count = sum(1 for r in result["results"] if r["county"] != county)
            if SENTRY_DSN:
                sentry_sdk.capture_message(
                    f"County filter breach in radius search: requested {county}, got {result_counties}",
                    level="error",
                    extras={
                        "query": q,
                        "county_requested": county,
                        "counties_in_results": list(result_counties),
                        "wrong_county_count": wrong_county_count,
                        "total_results": len(rows),
                        "lat": lat,
                        "lon": lon,
                        "radius_km": actual_radius,
                    }
                )
            logger.error(f"COUNTY FILTER BREACH: query='{q}', county={county}, result_counties={result_counties}")

    cache.set("search", cache_params, result, TTL_SEARCH)

    # Log search query for analytics (fire and forget). The home page sends each
    # search twice, the date-sorted list plus its 10 nearest pins (sort=distance);
    # log only the list so one search is one row.
    elapsed_ms = int((time.time() - start_time) * 1000)
    if not rows and sort != "distance":
        asyncio.create_task(_log_search_failure(
            "/search", q, county, "no_results", f"radius {actual_radius}km"))
    if sort != "distance":
        asyncio.create_task(_log_search_query(
            query=q,
            resolved_lat=lat,
            resolved_lon=lon,
            radius_km=radius_km,
            result_count=len(rows),
            elapsed_ms=elapsed_ms,
            county_filter=county,
            min_price=min_price,
            max_price=max_price,
            min_year=min_year,
            max_year=max_year,
            geocode_source=geocode_source,
            user_agent=request.headers.get("user-agent"),
            ip_address=_client_ip(request),
        ))

    # Enrich missing eircodes in the background — does not block the response
    asyncio.create_task(_enrich_eircodes(result["results"]))

    # Add CDN cache headers for edge caching (Vercel Edge Network)
    headers = {
        "Cache-Control": "public, s-maxage=300, stale-while-revalidate=600",  # 5min cache, 10min stale OK
        "CDN-Cache-Control": "max-age=300",
        "Vary": "Accept-Encoding",
    }

    return JSONResponse(content=result, headers=headers)


@app.get("/search/exact")
async def search_exact(
    request: Request,
    address: str = Query(..., description="Exact address to search for"),
    county: Optional[str] = Query(None, description="County filter (e.g., Dublin, Cork)"),
):
    """Get ALL sales for an exact address match using normalized addresses."""
    start_time = time.time()
    _rate_limit_check(request, 60, "search_exact")

    # A pasted postal address ends with an Eircode and "County X", which stored
    # addresses don't hold ("1 Wellington Place, Trim, County Meath, C15V6RT"):
    # the Eircode is looked up on its own, and both come off the address.
    address_only, eircode, county_hint = _split_postal_address(address)
    search_normalized = normalize_for_search(address_only)

    # Golden rule: a bare street-level address with no county is first looked for in
    # Dublin, and that filter applies to the full-text fallback too. Only when Dublin
    # was assumed (no county passed or typed) and has no match is every county tried.
    dublin_assumed = _dublin_was_assumed(address, county)
    if not county:
        county = county_hint or ("Dublin" if not COUNTY_KEYWORDS.search(address.lower()) else None)

    # Check cache first (include county in cache key)
    cache_key = {"address": search_normalized, "county": county, "eircode": eircode}
    cached = cache.get("exact_search", cache_key)
    if cached is not None:
        return cached

    rows = await _exact_rows(search_normalized, county, eircode)
    if rows and eircode and all((r["eircode"] or "").replace(" ", "").upper() == eircode for r in rows):
        county = None          # an Eircode is one home, whatever the county filter said
    # Not for a bare "number street" whose street is in Dublin: /search places it from
    # its Dublin neighbours, so another county's sale of that number is a different
    # house ("36 Fairfield Road" is Glasnevin, not Farranree, Cork). A typed area
    # ("..., Farranree") is specific enough to search every county.
    if (not rows and dublin_assumed
            and not (not eircode and "," not in search_normalized
                     and await _geocode_db_nearest_number(address_only, "Dublin"))):
        rows = await _exact_rows(search_normalized, None, eircode)
        if rows:
            county = None      # found outside Dublin: no county filter breach below

    result = {
        "address": address,
        "count": len(rows),
        "results": [serialize_row(r) for r in rows],
    }
    return _finish_exact(result, rows, address, county, search_normalized, cache_key)


_COUNTY_TAIL = re.compile(r"[\s,]+(?:co\.?|county)\s+([a-z]+)\s*$", re.IGNORECASE)


def _split_postal_address(address: str) -> "tuple[str, Optional[str], Optional[str]]":
    """(address, eircode, county) from a pasted postal address: "1 Wellington Place,
    Trim, County Meath, C15V6RT" -> ("1 Wellington Place, Trim", "C15V6RT", "Meath").
    The Eircode may sit anywhere ("..., K36 CF98, Ireland"). A bare Eircode is left
    alone (the caller's full-text match handles it)."""
    # Every sale is in Ireland: drop a trailing country first ("..., K36 CF98, Ireland").
    address = re.sub(r"[\s,]*\b(?:republic of )?ireland\s*$", "", address, flags=re.IGNORECASE) or address
    eircode = None
    found, rest = _find_eircode(address)
    if found and rest:
        eircode, address = found, rest
    county = None
    m = _COUNTY_TAIL.search(address)
    if m and m.group(1).lower() in _COUNTY_NAMES and m.start() > 0:
        county = m.group(1).title()
        address = address[:m.start()]
    return address.strip(" ,"), eircode, county


def _drop_bare_county(address: str) -> "Optional[tuple[str, str]]":
    """("117 Betaghstown Wood, Bettystown", "Meath") from "117 Betaghstown Wood,
    Bettystown, Meath": a bare county name as the last of 3+ comma parts. Stored
    addresses often leave the county out ("117 Betaghstown Wood, Eastham Road,
    Bettystown"), so as a required full-text word it can hide the home's own sales.
    Two parts are left alone: in "12 Main Street, Kildare" the last part is the town."""
    parts = [p.strip() for p in address.split(",") if p.strip()]
    if len(parts) >= 3 and parts[-1].lower() in _COUNTY_NAMES:
        return ", ".join(parts[:-1]), parts[-1].title()
    return None


async def _exact_rows(search_normalized: str, county: Optional[str], eircode: Optional[str]) -> list:
    """Sales of one address: its Eircode when one was given, else the address
    prefix, else every word of it (full text)."""
    if eircode:
        rows = await db_pool.fetch(f"""
            SELECT
                id, sale_date, address, county, eircode, price,
                not_full_market_price, vat_exclusive, description,
                size_description, {VISIBLE_LAT_LON},
                routing_key, bedrooms, property_type,
                {PRICE_INCL_VAT} AS price_incl_vat
            FROM properties
            WHERE REPLACE(UPPER(eircode), ' ', '') = $1 AND eircode IS NOT NULL
            ORDER BY sale_date DESC
        """, eircode)
        if rows:
            return rows

    # Step 1: Find exact address match with prefix search
    # ^@ on the bare column so idx_properties_address_normalized_prefix (text_pattern_ops)
    # is used; starts_with(COALESCE(...)) matched no index and scanned the whole table.
    # Rows with NULL address_normalized are still found by the full-text fallback below.
    # Apply county filter if provided
    if county:
        exact_rows = await db_pool.fetch(f"""
            SELECT
                id, sale_date, address, county, eircode, price,
                not_full_market_price, vat_exclusive, description,
                size_description, {VISIBLE_LAT_LON},
                routing_key, bedrooms, property_type,
                {PRICE_INCL_VAT} AS price_incl_vat
            FROM properties
            WHERE address_normalized ^@ $1
              AND county = $2
            ORDER BY sale_date DESC
        """, search_normalized, county)
    else:
        exact_rows = await db_pool.fetch(f"""
            SELECT
                id, sale_date, address, county, eircode, price,
                not_full_market_price, vat_exclusive, description,
                size_description, {VISIBLE_LAT_LON},
                routing_key, bedrooms, property_type,
                {PRICE_INCL_VAT} AS price_incl_vat
            FROM properties
            WHERE address_normalized ^@ $1
            ORDER BY sale_date DESC
        """, search_normalized)

    # Step 2: Use exact matches only - DO NOT use spatial search
    # S1 page shows sales history for the SPECIFIC property only, not nearby comparables
    if exact_rows:
        # Return exact matches only
        rows = exact_rows
    else:
        # Step 3: No exact match - try full-text search as fallback
        # A leading house number must come straight before the next word, or "25 Clare
        # Road" matches "25 Doonbeg House, Clare Hall, Malahide Road".
        words = search_normalized.split()
        if len(words) > 1 and words[0].isdigit():
            words[:2] = [f"{words[0]} <-> {words[1]}"]
        search_terms = ' & '.join(words)
        # 'simple' must match idx_properties_address_fts, or Postgres seq-scans every row
        if county:
            rows = await db_pool.fetch(f"""
                SELECT
                    id, sale_date, address, county, eircode, price,
                    not_full_market_price, vat_exclusive, description,
                    size_description, {VISIBLE_LAT_LON},
                    routing_key, bedrooms, property_type,
                    {PRICE_INCL_VAT} AS price_incl_vat,
                    ts_rank(to_tsvector('simple', COALESCE(address_normalized, address)), to_tsquery('simple', $1)) as rank
                FROM properties
                WHERE to_tsvector('simple', COALESCE(address_normalized, address)) @@ to_tsquery('simple', $1)
                  AND county = $2
                ORDER BY rank DESC, sale_date DESC
                LIMIT 100
            """, search_terms, county)
        else:
            rows = await db_pool.fetch(f"""
                SELECT
                    id, sale_date, address, county, eircode, price,
                    not_full_market_price, vat_exclusive, description,
                    size_description, {VISIBLE_LAT_LON},
                    routing_key, bedrooms, property_type,
                    {PRICE_INCL_VAT} AS price_incl_vat,
                    ts_rank(to_tsvector('simple', COALESCE(address_normalized, address)), to_tsquery('simple', $1)) as rank
                FROM properties
                WHERE to_tsvector('simple', COALESCE(address_normalized, address)) @@ to_tsquery('simple', $1)
                ORDER BY rank DESC, sale_date DESC
                LIMIT 100
            """, search_terms)

    # Nothing found and the address ends in a bare county ("..., Bettystown, Meath"):
    # look again without that word, filtered to the county instead.
    if not rows:
        bare = _drop_bare_county(search_normalized)
        if bare and (county is None or county.lower() == bare[1].lower()):
            return await _exact_rows(bare[0], bare[1], None)

    return rows


def _finish_exact(result: dict, rows: list, address: str, county: Optional[str],
                  search_normalized: str, cache_key: dict) -> dict:
    # CRITICAL: Monitor county filter breaches in exact search
    if county and len(rows) > 0:
        wrong_county = [r for r in rows if r["county"] != county]
        if len(wrong_county) > 0:
            # Alert: exact search returned wrong county!
            result_counties = {r["county"] for r in rows}
            if SENTRY_DSN:
                sentry_sdk.capture_message(
                    f"County filter breach in exact search: requested {county}, got {result_counties}",
                    level="error",
                    extras={
                        "address": address,
                        "county_requested": county,
                        "counties_in_results": list(result_counties),
                        "wrong_county_count": len(wrong_county),
                        "total_results": len(rows),
                        "search_normalized": search_normalized,
                    }
                )
            logger.error(f"EXACT SEARCH COUNTY FILTER BREACH: address='{address}', county={county}, result_counties={result_counties}")

    if not rows:
        asyncio.create_task(_log_search_failure(
            "/search/exact", address, county, "no_results", search_normalized))

    # Cache the result
    cache.set("exact_search", cache_key, result, TTL_EXACT_SEARCH)

    return result


# "Did you mean" for a search that couldn't be placed or is ambiguous: places whose
# name is close to a word run of the query (typos: "lepperdstown" -> Leopardstown) and
# the distinct streets/estates holding all its words ("st george" -> Saint George's
# Avenue, Killiney; Parish of Saint George, Dublin 7). Every county is searched.
_SUGGEST_SIMILARITY = 0.4
_SUGGEST_MAX = 6
TTL_SUGGEST = 86400


@app.get("/search/suggest")
async def search_suggest(
    request: Request,
    q: str = Query(..., min_length=2, max_length=200, description="The query that failed or is ambiguous"),
):
    """Up to _SUGGEST_MAX {label, query, county, kind ('place'|'street'), sales}:
    what a query could mean. The frontend lists them when /search can't place it."""
    _rate_limit_check(request, 60, "search_suggest")
    normalized = normalize_for_search(q)
    cache_key = {"q": normalized.lower()}
    cached = cache.get("suggest", cache_key)
    if cached is not None:
        return cached

    suggestions: list = []
    windows = query_windows(normalized)
    if windows:
        try:
            rows = await asyncio.wait_for(db_pool.fetch("""
                SELECT name, county, sales, MAX(similarity(name, w)) AS sim
                FROM places, unnest($1::text[]) AS w
                WHERE similarity(name, w) > $2
                GROUP BY name, county, sales
                ORDER BY sim DESC, sales DESC
                LIMIT 12
            """, windows, _SUGGEST_SIMILARITY), timeout=2.0)
        except Exception as e:
            logger.warning(f"Place suggestions failed for {q!r}: {e}")
            rows = []
        for r in rows:
            label = f"{r['name'].title()}, {r['county']}"
            suggestions.append({"label": label, "query": label, "county": r["county"],
                                "kind": "place", "sales": r["sales"], "score": float(r["sim"])})

    tokens = _address_tokens(normalized)
    if tokens and tokens[0].isdigit():
        tokens = tokens[1:]
    if tokens:
        try:
            rows = await asyncio.wait_for(db_pool.fetch(f"""
                SELECT address_normalized, county, latitude, longitude
                FROM properties
                WHERE {_ADDRESS_TSVECTOR} @@ to_tsquery('simple', $1)
                  AND latitude IS NOT NULL
                  AND geocode_suspect IS NOT TRUE
                LIMIT 500
            """, _token_tsquery(tokens)), timeout=2.0)
        except Exception as e:
            logger.warning(f"Street suggestions failed for {q!r}: {e}")
            rows = []
        for g in street_groups([dict(r) for r in rows], tokens):
            suggestions.append({"label": g["label"], "query": g["label"], "county": g["county"],
                                "kind": "street", "sales": g["sales"], "score": 0.5})

    # Exact place names first, then streets, then fuzzy place matches; one per label.
    suggestions.sort(key=lambda x: (-(x["score"] >= 0.99), x["kind"] != "street", -x["score"], -x["sales"]))
    seen, out = set(), []
    for x in suggestions:
        key = normalize_place(x["label"])
        if key in seen:
            continue
        seen.add(key)
        out.append({k: v for k, v in x.items() if k != "score"})
        if len(out) >= _SUGGEST_MAX:
            break
    result = {"query": q, "suggestions": out}
    cache.set("suggest", cache_key, result, TTL_SUGGEST)
    return result


class PolygonSearchRequest(BaseModel):
    coordinates: list[list[float]] = Field(..., description="List of [lat, lon] coordinates forming a polygon")
    min_price: Optional[int] = None
    max_price: Optional[int] = None
    min_year: Optional[int] = None
    max_year: Optional[int] = None
    limit: int = Field(50, ge=1, le=50)


@app.post("/search/polygon")
async def search_polygon(
    request: Request,
    search_request: PolygonSearchRequest,
):
    """Search properties within a polygon defined by coordinates."""
    _rate_limit_check(request, 30, "polygon_search")

    # Validate polygon has at least 3 points
    if len(search_request.coordinates) < 3:
        raise HTTPException(status_code=400, detail="Polygon must have at least 3 coordinates")

    # Build PostGIS polygon from coordinates
    # PostGIS expects lon,lat order, not lat,lon
    # SECURITY: Validate coordinates are numeric to prevent SQL injection
    try:
        # Validate all coordinates are floats and within reasonable bounds
        validated_coords = []
        for lat, lon in search_request.coordinates:
            lat_f = float(lat)
            lon_f = float(lon)
            # Validate reasonable geographic bounds (world coordinates)
            if not (-90 <= lat_f <= 90) or not (-180 <= lon_f <= 180):
                raise ValueError(f"Coordinates out of bounds: ({lat_f}, {lon_f})")
            validated_coords.append((lat_f, lon_f))

        # PostGIS/GEOS requires a closed linear ring (first point == last point).
        # Leaflet omits the closing vertex, so close it here defensively; without
        # this ST_GeomFromText raises and the request 500s.
        if validated_coords and validated_coords[0] != validated_coords[-1]:
            validated_coords.append(validated_coords[0])

        # Build WKT string with validated float values
        points_str = ", ".join([f"{lon} {lat}" for lat, lon in validated_coords])
        polygon_wkt = f"POLYGON(({points_str}))"
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid coordinate format: {str(e)}")

    # Build query (polygon_wkt is now safe - all values are validated floats)
    # geocode_suspect: exclude known-wrong coordinates from spatial results.
    filters = [f"ST_Within(geog::geometry, ST_GeomFromText('{polygon_wkt}', 4326))",
               "geocode_suspect IS NOT TRUE", STATS_EXCLUDE_FILTER]
    params: list = []
    idx = 1

    if search_request.min_price is not None:
        filters.append(f"price >= ${idx}")
        params.append(search_request.min_price)
        idx += 1
    if search_request.max_price is not None:
        filters.append(f"price <= ${idx}")
        params.append(search_request.max_price)
        idx += 1
    if search_request.min_year is not None:
        filters.append(f"EXTRACT(YEAR FROM sale_date) >= ${idx}")
        params.append(search_request.min_year)
        idx += 1
    if search_request.max_year is not None:
        filters.append(f"EXTRACT(YEAR FROM sale_date) <= ${idx}")
        params.append(search_request.max_year)
        idx += 1

    where = " AND ".join(filters)
    params.append(search_request.limit)

    try:
        rows = await db_pool.fetch(f"""
            SELECT
                id, sale_date, address, county, eircode, price,
                not_full_market_price, vat_exclusive, description,
                size_description, {VISIBLE_LAT_LON},
                routing_key, bedrooms, property_type,
                {PRICE_INCL_VAT} AS price_incl_vat
            FROM properties
            WHERE {where}
            ORDER BY sale_date DESC
            LIMIT ${idx}
        """, *params)
    except Exception as e:
        # Most likely an invalid polygon geometry (e.g. self-intersecting or
        # degenerate ring). Return a clean 400 rather than a raw 500.
        logger.warning(f"Polygon search query failed: {e}")
        raise HTTPException(status_code=400, detail="Invalid polygon geometry — please redraw the area.")

    results = [serialize_row(r) for r in rows]

    logger.info(f"Polygon search: {len(results)} properties found within polygon")

    return {
        "count": len(results),
        "results": results,
    }


@app.get("/trends")
async def trends(
    request: Request,
    q: Optional[str] = None,
    radius_km: float = Query(5.0, ge=0.5, le=50.0),
    county: Optional[str] = None,
    locality: Optional[str] = Query(None, description="Comma-separated area locality terms (area pages); scopes the spatial q= branch to matching addresses OR routing_keys."),
    routing_keys: Optional[str] = Query(None, description="Comma-separated eircode routing keys (area pages); scopes the spatial q= branch."),
):
    """Median price by year, with optional geographic or county filter."""
    _rate_limit_check(request, 60, "trends")
    # Cache all trends queries (county-only AND area q= queries, both used
    # heavily by content/area guide pages) so repeat renders skip the DB.
    cache_params = {"q": q, "radius_km": radius_km, "county": county,
                    "locality": locality, "routing_keys": routing_keys}
    cached = cache.get("trends", cache_params)
    if cached is not None:
        # Return cached result with proper headers
        headers = {
            "Cache-Control": "public, s-maxage=3600, stale-while-revalidate=7200",
            "CDN-Cache-Control": "max-age=3600",
        }
        return SafeJSONResponse(content=cached, headers=headers)

    filters = ["not_full_market_price = FALSE", TREND_PRICE_FILTER, BULK_ADDR_FILTER]
    params: list = []
    idx = 1

    if q:
        lat, lon, _source = await resolve_location(q)
        filters.append(f"ST_DWithin(geog, ST_MakePoint(${idx+1}, ${idx})::geography, ${idx+2})")
        # Exclude known-wrong coordinates from spatial trends (see /search guard).
        filters.append("geocode_suspect IS NOT TRUE")
        params.extend([lat, lon, radius_km * 1000])
        idx += 3
        # Scope area-page trends to the area (same locality filter as /search) so a
        # mis-geocoded wrong-town sale can't skew the median/average.
        idx = _append_area_filter(filters, params, idx,
                                  _locality_tsquery(locality), _parse_routing_keys(routing_keys))
    elif county:
        filters.append(f"LOWER(county) = LOWER(${idx})")
        params.append(county)
        idx += 1

    where = " AND ".join(filters)

    rows = await db_pool.fetch(f"""
        SELECT
            EXTRACT(YEAR FROM sale_date)::int AS year,
            COUNT(*)                          AS count,
            ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {PRICE_INCL_VAT})::numeric, 0) AS median_price,
            ROUND(AVG({PRICE_INCL_VAT})::numeric, 0) AS avg_price,
            MIN(price)                        AS min_price,
            MAX(price)                        AS max_price
        FROM properties
        WHERE {where}
        GROUP BY year
        ORDER BY year
    """, *params)

    result = {"data": [serialize_row(r) for r in rows]}
    cache.set("trends", cache_params, result, TTL_TRENDS)

    # CDN cache headers (trends change infrequently)
    headers = {
        "Cache-Control": "public, s-maxage=3600, stale-while-revalidate=7200",  # 1h cache, 2h stale OK
        "CDN-Cache-Control": "max-age=3600",
    }

    return JSONResponse(content=result, headers=headers)


@app.get("/eircode")
async def eircode_search(
    request: Request,
    code: str = Query(..., description="Routing key (e.g. D04) or full Eircode (e.g. D04 XY12)"),
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    min_year: Optional[int] = None,
    max_year: Optional[int] = None,
    limit: int = Query(500, ge=1, le=2000),
):
    """
    Return all sales matching an Eircode or routing key prefix, with summary stats.
    Routing key (3 chars): returns all sales whose eircode starts with that prefix.
    Full Eircode (7 chars): returns sales at that exact address code.
    """
    _rate_limit_check(request, 60, "eircode")
    norm = _normalise_eircode(code)
    if not norm:
        raise HTTPException(status_code=400, detail="code must not be empty")

    cache_params = {"code": norm, "min_price": min_price, "max_price": max_price,
                    "min_year": min_year, "max_year": max_year, "limit": limit}
    cached = cache.get("eircode", cache_params)
    if cached is not None:
        return SafeJSONResponse(content=cached)

    is_full = len(norm) >= 5  # full eircode vs routing key prefix

    filters = [
        "REPLACE(UPPER(eircode), ' ', '') = $1" if is_full
        else "REPLACE(UPPER(eircode), ' ', '') LIKE $1",
        STATS_EXCLUDE_FILTER,  # keep out-of-band prices out of the row list
    ]
    params = [norm if is_full else norm[:3] + "%"]
    idx = 2

    if min_price is not None:
        filters.append(f"price >= ${idx}"); params.append(min_price); idx += 1
    if max_price is not None:
        filters.append(f"price <= ${idx}"); params.append(max_price); idx += 1
    if min_year is not None:
        filters.append(f"EXTRACT(YEAR FROM sale_date) >= ${idx}"); params.append(min_year); idx += 1
    if max_year is not None:
        filters.append(f"EXTRACT(YEAR FROM sale_date) <= ${idx}"); params.append(max_year); idx += 1

    where = " AND ".join(filters)

    rows = await db_pool.fetch(f"""
        SELECT
            id, sale_date, address, county, eircode, price,
            not_full_market_price, vat_exclusive, description,
            size_description, {VISIBLE_LAT_LON},
            routing_key, bedrooms, property_type,
            {PRICE_INCL_VAT} AS price_incl_vat
        FROM properties
        WHERE {where}
        ORDER BY sale_date DESC
        LIMIT ${idx}
    """, *params, limit)

    # Summary stats (unaffected by limit)
    stats_row = await db_pool.fetchrow(f"""
        SELECT
            COUNT(*)                                                          AS total_count,
            ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {PRICE_INCL_VAT})::numeric, 0) AS median_price,
            ROUND(AVG({PRICE_INCL_VAT})::numeric, 0)                         AS avg_price,
            MIN(sale_date)                                                    AS earliest_sale,
            MAX(sale_date)                                                    AS latest_sale
        FROM properties
        WHERE {where}
          AND not_full_market_price = FALSE
          AND {TREND_PRICE_FILTER}
          AND {BULK_ADDR_FILTER}
    """, *params)

    result = {
        "code":       norm[:3] if not is_full else norm,
        "match_type": "full_eircode" if is_full else "routing_key",
        "stats":      serialize_row(stats_row),
        "count":      len(rows),
        "results":    [serialize_row(r) for r in rows],
    }
    cache.set("eircode", cache_params, result, TTL_EIRCODE)
    return result


@app.get("/routing-keys")
async def routing_keys_list(
    request: Request,
    limit: int = Query(100, ge=1, le=200),
    sort: str = Query("count", regex="^(count|name)$"),
):
    """
    List all Eircode routing keys with statistics and centroids.
    Used for autocomplete, area browse, and analytics.
    """
    _rate_limit_check(request, 60, "routing_keys")

    cache_params = {"limit": limit, "sort": sort}
    cached = cache.get("routing_keys", cache_params)
    if cached is not None:
        return SafeJSONResponse(content=cached)

    order_by = "property_count DESC" if sort == "count" else "routing_key"

    rows = await db_pool.fetch(f"""
        SELECT
            routing_key,
            primary_county,
            property_count,
            counties,
            earliest_sale,
            latest_sale,
            median_price,
            centroid_lat,
            centroid_lon,
            geocoded_count,
            geocoded_pct
        FROM routing_key_stats
        ORDER BY {order_by}
        LIMIT $1
    """, limit)

    result = {
        "count": len(rows),
        "routing_keys": [serialize_row(r) for r in rows],
    }
    cache.set("routing_keys", cache_params, result, TTL_EIRCODE)  # 1 hour cache
    return result


@app.get("/routing-keys/autocomplete")
async def routing_keys_autocomplete(
    request: Request,
    prefix: str = Query(..., min_length=1, max_length=3, description="Routing key prefix (1-3 chars)"),
):
    """
    Autocomplete Eircode routing keys as user types.
    Returns matching routing keys with county context and property counts.
    """
    _rate_limit_check(request, 120, "routing_keys_autocomplete")

    prefix_upper = prefix.upper().strip()
    cache_params = {"prefix": prefix_upper}
    cached = cache.get("routing_keys_autocomplete", cache_params)
    if cached is not None:
        return SafeJSONResponse(content=cached)

    rows = await db_pool.fetch("""
        SELECT
            routing_key,
            primary_county,
            property_count,
            centroid_lat,
            centroid_lon,
            geocoded_pct
        FROM routing_key_stats
        WHERE routing_key LIKE $1 || '%'
        ORDER BY property_count DESC
        LIMIT 20
    """, prefix_upper)

    result = {
        "prefix": prefix_upper,
        "count": len(rows),
        "matches": [serialize_row(r) for r in rows],
    }
    cache.set("routing_keys_autocomplete", cache_params, result, 3600)  # 1 hour
    return result


@app.get("/counties")
async def counties(request: Request):
    _rate_limit_check(request, 30, "counties")
    cached = cache.get("counties", {})
    if cached is not None:
        return SafeJSONResponse(content=cached)

    rows = await db_pool.fetch("""
        SELECT county, COUNT(*) as count
        FROM properties
        WHERE county IS NOT NULL
        GROUP BY county
        ORDER BY county
    """)
    result = [serialize_row(r) for r in rows]
    cache.set("counties", {}, result, TTL_COUNTIES)
    return result


@app.get("/county-recent")
async def county_recent(
    request: Request,
    county: str = Query(..., description="County name, e.g. 'Kerry'"),
    limit: int = Query(10, ge=1, le=100),
):
    """Most recent sales in a whole county, ordered by sale_date.

    County pages need the latest sales across the entire county. /search is
    radius-based (capped at 20km), so it cannot cover a county — this endpoint
    filters by county alone with no geographic radius. Returns the same row
    shape as /search (minus distance_m) so the frontend reuses its row type.
    """
    _rate_limit_check(request, 60, "county_recent")
    cache_params = {"county": county.lower(), "limit": limit}
    cached = cache.get("county_recent", cache_params)
    if cached is not None:
        return SafeJSONResponse(content=cached)

    rows = await db_pool.fetch("""
        SELECT
            id, sale_date, address, county, eircode, price,
            not_full_market_price, vat_exclusive, description,
            size_description, {VISIBLE_LAT_LON},
            routing_key, bedrooms, property_type,
            {PRICE_INCL_VAT} AS price_incl_vat
        FROM properties
        WHERE LOWER(county) = LOWER($1)
          AND {STATS_EXCLUDE_FILTER}
        ORDER BY sale_date DESC, id DESC
        LIMIT $2
    """.format(STATS_EXCLUDE_FILTER=STATS_EXCLUDE_FILTER, PRICE_INCL_VAT=PRICE_INCL_VAT,
               VISIBLE_LAT_LON=VISIBLE_LAT_LON), county, limit)

    result = {"count": len(rows), "results": [serialize_row(r) for r in rows]}
    cache.set("county_recent", cache_params, result, TTL_SEARCH)
    return SafeJSONResponse(content=result)


# ---------------------------------------------------------------------------
# Manual geocoding endpoints — admin workflow for hard-to-geocode addresses
# ---------------------------------------------------------------------------


@app.get("/geocoding-queue/next", dependencies=[Depends(verify_admin_token)])
async def get_next_property_to_geocode(request: Request):
    """
    Return the next high-priority property that needs manual geocoding.
    Priority order: price (>€500k first), then recency.
    Returns properties without coordinates (latitude IS NULL).

    **Authentication required:** Bearer token in Authorization header
    """
    _rate_limit_check(request, 60, "geocoding_queue")
    row = await db_pool.fetchrow("""
        SELECT id, sale_date, address, county, eircode, price,
               not_full_market_price, vat_exclusive, description,
               size_description, latitude, longitude
        FROM properties
        WHERE latitude IS NULL
        ORDER BY (price > 500000) DESC, sale_date DESC
        LIMIT 1
    """)
    if not row:
        return {"property": None}
    return {"property": dict(row)}


class GeocodeUpdatePayload(BaseModel):
    property_id: int = Field(..., description="Property ID to update")
    latitude: float = Field(..., ge=51.4, le=55.5, description="Latitude (Ireland bounds)")
    longitude: float = Field(..., ge=-10.7, le=-5.4, description="Longitude (Ireland bounds)")
    address: Optional[str] = Field(None, max_length=500, description="Updated address")
    eircode: Optional[str] = Field(None, max_length=10, description="Updated Eircode")


@app.post("/geocoding-queue/update", dependencies=[Depends(verify_admin_token)])
async def update_property_geocode(request: Request, payload: GeocodeUpdatePayload):
    """
    Manually assign geocode coordinates to a property.
    Updates latitude, longitude, geography column, and optionally address/eircode.

    **Authentication required:** Bearer token in Authorization header
    """
    _rate_limit_check(request, 10, "geocoding_queue_update")
    try:
        # Update coordinates always, plus optional address/eircode
        if payload.address and payload.eircode:
            # Update all fields
            result = await db_pool.execute("""
                UPDATE properties
                SET latitude = $1,
                    longitude = $2,
                    geog = ST_SetSRID(ST_MakePoint($2, $1), 4326)::geography,
                    address = $3,
                    eircode = $4
                WHERE id = $5
            """, payload.latitude, payload.longitude, payload.address.strip(),
                 payload.eircode.strip().upper(), payload.property_id)
        elif payload.address:
            # Update coords + address
            result = await db_pool.execute("""
                UPDATE properties
                SET latitude = $1,
                    longitude = $2,
                    geog = ST_SetSRID(ST_MakePoint($2, $1), 4326)::geography,
                    address = $3
                WHERE id = $4
            """, payload.latitude, payload.longitude, payload.address.strip(), payload.property_id)
        elif payload.eircode:
            # Update coords + eircode
            result = await db_pool.execute("""
                UPDATE properties
                SET latitude = $1,
                    longitude = $2,
                    geog = ST_SetSRID(ST_MakePoint($2, $1), 4326)::geography,
                    eircode = $3
                WHERE id = $4
            """, payload.latitude, payload.longitude, payload.eircode.strip().upper(), payload.property_id)
        else:
            # Update coords only
            result = await db_pool.execute("""
                UPDATE properties
                SET latitude = $1,
                    longitude = $2,
                    geog = ST_SetSRID(ST_MakePoint($2, $1), 4326)::geography
                WHERE id = $3
            """, payload.latitude, payload.longitude, payload.property_id)

        if result == "UPDATE 0":
            raise HTTPException(status_code=404, detail="Property not found")

        logger.info(f"Manual geocode applied to property {payload.property_id}: "
                   f"({payload.latitude}, {payload.longitude})"
                   f"{', address updated' if payload.address else ''}"
                   f"{', eircode updated' if payload.eircode else ''}")
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Manual geocode update failed: {e}")
        raise HTTPException(status_code=500, detail="Could not update property")


@app.post("/geocoding-queue/skip", dependencies=[Depends(verify_admin_token)])
async def skip_property_geocode(request: Request, property_id: int = Query(...)):
    """
    Skip manual geocoding for this property — keeps needs_geocoding = TRUE
    but could be extended to flag as 'skipped' if needed.

    **Authentication required:** Bearer token in Authorization header
    """
    _rate_limit_check(request, 10, "geocoding_queue_skip")
    row = await db_pool.fetchrow("SELECT id FROM properties WHERE id = $1", property_id)
    if not row:
        raise HTTPException(status_code=404, detail="Property not found")
    logger.info(f"Skipped manual geocode for property {property_id}")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Contact / Feedback forms — stored in the submissions DB table
# ---------------------------------------------------------------------------


_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

def _validate_optional_email(v: str) -> str:
    """Allow blank; validate format when non-empty."""
    if v and not _EMAIL_RE.match(v):
        raise ValueError("Invalid email address")
    return v


class FeedbackPayload(BaseModel):
    datasets:  str = Field("", max_length=5000)
    comments:  str = Field("", max_length=5000)
    name:      str = Field("", max_length=200)
    email:     str = Field("", max_length=200)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v): return _validate_optional_email(v)


class ContactPayload(BaseModel):
    message:       str  = Field("", max_length=5000)
    price_updates: bool = False
    name:          str  = Field("", max_length=200)
    email:         str  = Field("", max_length=200)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v): return _validate_optional_email(v)


@app.post("/feedback")
async def submit_feedback(request: Request, payload: FeedbackPayload):
    _rate_limit_check(request, 5, "feedback")
    try:
        await db_pool.execute("""
            INSERT INTO submissions (kind, name, email, datasets, comments)
            VALUES ('feedback', $1, $2, $3, $4)
        """, payload.name or None, payload.email or None,
             payload.datasets or None, payload.comments or None)
        logger.info("Feedback submission saved")
    except Exception as e:
        logger.error(f"Feedback DB write failed: {e}")
        raise HTTPException(status_code=500, detail="Could not save feedback")
    return {"ok": True}


@app.post("/contact")
async def submit_contact(request: Request, payload: ContactPayload):
    _rate_limit_check(request, 5, "contact")
    try:
        await db_pool.execute("""
            INSERT INTO submissions (kind, name, email, message, price_updates)
            VALUES ('contact', $1, $2, $3, $4)
        """, payload.name or None, payload.email or None,
             payload.message or None, payload.price_updates)
        logger.info("Contact submission saved")
    except Exception as e:
        logger.error(f"Contact DB write failed: {e}")
        raise HTTPException(status_code=500, detail="Could not save message")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Email alerts — property notification subscriptions
# ---------------------------------------------------------------------------


class EmailAlertSubscription(BaseModel):
    email: str = Field(..., max_length=255)
    address: str = Field(..., max_length=500)
    radius_km: float = Field(2.0, ge=0.5, le=20.0)
    county: Optional[str] = Field(None, max_length=100)

    @field_validator('email')
    @classmethod
    def validate_email(cls, v: str) -> str:
        if not _EMAIL_RE.match(v):
            raise ValueError('Invalid email address')
        return v.lower().strip()


@app.post("/email-alerts/subscribe")
async def subscribe_email_alert(
    request: Request,
    subscription: EmailAlertSubscription,
):
    """
    Subscribe to email alerts for properties matching search criteria.
    Stores subscription in email_alerts table and sends confirmation email.
    """
    _rate_limit_check(request, 10, "email_alerts_subscribe")

    try:
        from email_service import send_confirmation_email

        unsubscribe_token = None

        # Check if email already has an active subscription for this address
        existing = await db_pool.fetchrow("""
            SELECT id, is_active, unsubscribe_token
            FROM email_alerts
            WHERE email = $1 AND address = $2
            ORDER BY created_at DESC
            LIMIT 1
        """, subscription.email, subscription.address)

        if existing:
            unsubscribe_token = existing['unsubscribe_token']
            if existing['is_active']:
                # Update existing active subscription
                await db_pool.execute("""
                    UPDATE email_alerts
                    SET radius_km = $1,
                        county = $2,
                        created_at = CURRENT_TIMESTAMP
                    WHERE id = $3
                """, subscription.radius_km, subscription.county, existing['id'])
                logger.info(f"Updated email alert subscription for {subscription.email}")
            else:
                # Reactivate inactive subscription
                await db_pool.execute("""
                    UPDATE email_alerts
                    SET is_active = TRUE,
                        radius_km = $1,
                        county = $2,
                        created_at = CURRENT_TIMESTAMP
                    WHERE id = $3
                """, subscription.radius_km, subscription.county, existing['id'])
                logger.info(f"Reactivated email alert subscription for {subscription.email}")
        else:
            # Create new subscription and get the token
            row = await db_pool.fetchrow("""
                INSERT INTO email_alerts (email, address, radius_km, county)
                VALUES ($1, $2, $3, $4)
                RETURNING unsubscribe_token
            """, subscription.email, subscription.address, subscription.radius_km,
                 subscription.county)
            unsubscribe_token = row['unsubscribe_token']
            logger.info(f"Created new email alert subscription for {subscription.email}")

        # Fetch recent properties to include in confirmation email
        recent_properties = []
        try:
            # Geocode the address to get lat/lon (use substring match to find properties containing the search term)
            geocode_result = await db_pool.fetchrow("""
                SELECT latitude, longitude
                FROM properties
                WHERE address ILIKE '%' || $1 || '%'
                  AND latitude IS NOT NULL
                  AND geocode_suspect IS NOT TRUE
                LIMIT 1
            """, subscription.address)

            if geocode_result and geocode_result['latitude']:
                lat = geocode_result['latitude']
                lon = geocode_result['longitude']

                # Find recent 10 properties matching criteria
                query = """
                    SELECT id, address, price, sale_date, county
                    FROM properties
                    WHERE geog IS NOT NULL
                      AND geocode_suspect IS NOT TRUE
                      AND ST_DWithin(geog, ST_MakePoint($1, $2)::geography, $3 * 1000)
                      AND not_full_market_price = FALSE
                """
                params = [lon, lat, subscription.radius_km]

                if subscription.county:
                    query += " AND county = $4"
                    params.append(subscription.county)

                query += " ORDER BY sale_date DESC LIMIT 10"

                rows = await db_pool.fetch(query, *params)

                for row in rows:
                    recent_properties.append({
                        "id": row['id'],
                        "address": row['address'],
                        "price": float(row['price']) if row['price'] else 0,
                        "sale_date": row['sale_date'].strftime("%Y-%m-%d") if row['sale_date'] else "",
                        "county": row['county'] or "",
                    })

        except Exception as geocode_error:
            logger.warning(f"Could not fetch recent properties for confirmation email: {geocode_error}")
            # Continue without properties

        # Send confirmation email (async, don't block on failure)
        try:
            send_confirmation_email(
                email=subscription.email,
                address=subscription.address,
                radius_km=subscription.radius_km,
                county=subscription.county,
                unsubscribe_token=unsubscribe_token,
                properties=recent_properties
            )
        except Exception as email_error:
            logger.error(f"Failed to send confirmation email (subscription still active): {email_error}")
            # Don't fail the subscription if email fails

        return {
            "ok": True,
            "message": "Successfully subscribed to email alerts"
        }

    except Exception as e:
        logger.error(f"Email alert subscription failed: {e}")
        raise HTTPException(status_code=500, detail="Could not create subscription")


@app.post("/email-alerts/unsubscribe/{token}")
async def unsubscribe_email_alert(
    request: Request,
    token: str,
):
    """
    Unsubscribe from email alerts using the unsubscribe token.
    """
    _rate_limit_check(request, 10, "email_alerts_unsubscribe")

    try:
        result = await db_pool.execute("""
            UPDATE email_alerts
            SET is_active = FALSE
            WHERE unsubscribe_token = $1::uuid AND is_active = TRUE
        """, token)

        if result == "UPDATE 0":
            raise HTTPException(status_code=404, detail="Subscription not found or already unsubscribed")

        logger.info(f"Unsubscribed email alert with token {token[:8]}...")
        return {"ok": True, "message": "Successfully unsubscribed"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Email alert unsubscribe failed: {e}")
        raise HTTPException(status_code=500, detail="Could not unsubscribe")


@app.get("/email-alerts/active", dependencies=[Depends(verify_admin_token)])
async def get_active_email_alerts(request: Request):
    """
    Get all active email alert subscriptions.
    For admin/cron use to send out alerts.

    **Authentication required:** Bearer token in Authorization header
    **Returns sensitive PII:** Email addresses, unsubscribe tokens
    """
    _rate_limit_check(request, 10, "email_alerts_active")

    rows = await db_pool.fetch("""
        SELECT id, email, address, radius_km, county,
               created_at, last_sent_at, unsubscribe_token
        FROM email_alerts
        WHERE is_active = TRUE
        ORDER BY created_at DESC
    """)

    return [serialize_row(r) for r in rows]


@app.get("/cron/new-subscribers", dependencies=[Depends(verify_cron_secret)])
async def cron_new_subscribers():
    """
    Property-alert sign-ups in the previous calendar month, for the monthly GitHub
    Actions check that tells the site owner about new subscribers. Counts only:
    the workflow posts them to a public repo, so no emails or addresses.

    **Authentication required:** X-Cron-Secret header
    """
    row = await db_pool.fetchrow("""
        SELECT to_char(date_trunc('month', now()) - interval '1 month', 'YYYY-MM') AS month,
               COUNT(*) FILTER (WHERE created_at >= date_trunc('month', now()) - interval '1 month'
                                  AND created_at <  date_trunc('month', now())) AS new,
               COUNT(*) FILTER (WHERE is_active) AS active
        FROM email_alerts
    """)
    return {"month": row["month"], "new": row["new"], "active": row["active"]}


@app.post("/cron/send-monthly-alerts", dependencies=[Depends(verify_cron_secret)])
async def cron_send_monthly_alerts(request: Request):
    """
    Cron endpoint to send monthly property alerts.
    Protected by CRON_SECRET environment variable.
    Called by GitHub Actions on 1st of each month.

    **Authentication required:** X-Cron-Secret header
    """
    # Check authorization
    cron_secret = os.getenv("CRON_SECRET")
    if cron_secret:
        auth_header = request.headers.get("Authorization", "")
        provided_secret = auth_header.replace("Bearer ", "").strip()
        if provided_secret != cron_secret:
            logger.warning(f"Unauthorized cron attempt from {request.client.host}")
            raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        from email_service import send_monthly_digest

        # Get all active subscriptions
        subscriptions = await db_pool.fetch("""
            SELECT id, email, address, radius_km, county, created_at, last_sent_at, unsubscribe_token
            FROM email_alerts
            WHERE is_active = TRUE
            ORDER BY created_at ASC
        """)

        logger.info(f"Processing {len(subscriptions)} active subscriptions")

        emails_sent = 0
        errors = 0
        skipped = 0

        for sub in subscriptions:
            try:
                # Geocode the address (use substring match to find properties containing the search term)
                geocode_result = await db_pool.fetchrow("""
                    SELECT latitude, longitude
                    FROM properties
                    WHERE address ILIKE '%' || $1 || '%'
                      AND latitude IS NOT NULL
                      AND geocode_suspect IS NOT TRUE
                    LIMIT 1
                """, sub['address'])

                if not geocode_result or not geocode_result['latitude']:
                    logger.warning(f"Could not geocode address: {sub['address']}")
                    skipped += 1
                    continue

                lat = geocode_result['latitude']
                lon = geocode_result['longitude']

                # Find properties added since last_sent_at (or created_at if never sent)
                since_date = sub['last_sent_at'] or sub['created_at']

                query = """
                    SELECT id, address, price, sale_date, county, description
                    FROM properties
                    WHERE geog IS NOT NULL
                      AND geocode_suspect IS NOT TRUE
                      AND ST_DWithin(geog, ST_MakePoint($1, $2)::geography, $3 * 1000)
                      AND created_at > $4
                      AND not_full_market_price = FALSE
                """

                params = [lon, lat, sub['radius_km'], since_date]

                if sub['county']:
                    query += " AND county = $5"
                    params.append(sub['county'])

                query += " ORDER BY sale_date DESC LIMIT 50"

                rows = await db_pool.fetch(query, *params)

                if rows:
                    properties = []
                    for row in rows:
                        properties.append({
                            "id": row['id'],
                            "address": row['address'],
                            "price": float(row['price']) if row['price'] else 0,
                            "sale_date": row['sale_date'].strftime("%Y-%m-%d") if row['sale_date'] else "",
                            "county": row['county'] or "",
                            "description": row['description'] or "",
                        })

                    # Send digest email
                    success = send_monthly_digest(
                        email=sub['email'],
                        address=sub['address'],
                        radius_km=sub['radius_km'],
                        county=sub['county'],
                        properties=properties,
                        unsubscribe_token=sub['unsubscribe_token']
                    )

                    if success:
                        # Update last_sent_at timestamp
                        await db_pool.execute("""
                            UPDATE email_alerts
                            SET last_sent_at = CURRENT_TIMESTAMP
                            WHERE id = $1
                        """, sub['id'])
                        emails_sent += 1
                        logger.info(f"✓ Sent digest to {sub['email']}: {len(properties)} properties")
                    else:
                        errors += 1
                        logger.error(f"✗ Failed to send digest to {sub['email']}")
                else:
                    skipped += 1
                    logger.info(f"No new properties for {sub['email']} ({sub['address']})")

            except Exception as e:
                logger.error(f"Error processing subscription {sub['id']} ({sub['email']}): {e}")
                errors += 1

        logger.info(f"Monthly alerts job complete: {emails_sent} sent, {skipped} skipped, {errors} errors")

        return {
            "ok": True,
            "subscriptions_processed": len(subscriptions),
            "emails_sent": emails_sent,
            "skipped": skipped,
            "errors": errors
        }

    except Exception as e:
        logger.error(f"Fatal error in monthly alerts cron: {e}")
        raise HTTPException(status_code=500, detail=str(e))
