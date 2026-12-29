#!/usr/bin/env python3
"""
Batch 6 enrichment: Target all 2026 properties missing enrichment data.
Prioritizes June 2026 properties first, then works backwards through the year.
"""

import os
import sys
import functools
import psycopg2
import requests
import time
import random
import re
import json
from datetime import datetime
from dotenv import load_dotenv
from urllib.parse import quote_plus
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from propagate_enrichment import propagate_from  # noqa: E402

load_dotenv('backend/.env')
DATABASE_URL = os.getenv('DATABASE_URL')

# DB writes can fail two ways during a multi-hour run: Supabase drops a
# long/idle connection (SSL SYSCALL error: EOF), or this machine briefly loses
# network/DNS entirely (No route to host / could not translate host name —
# WiFi sleep, VPN drop). Each helper opens its own fresh connection, so retrying
# the whole call transparently reconnects. The backoff is deliberately patient
# (exponential, ~2.5 min total) so a short network outage is ridden out rather
# than killing the batch and losing the remaining work.
DB_RETRY_ATTEMPTS = 6
DB_RETRY_BASE = 5     # seconds; wait = min(BASE * 2**(attempt-1), CAP)
DB_RETRY_CAP = 120    # cap any single wait


def with_db_retry(fn):
    """Retry a self-contained DB operation on transient connection errors.

    The wrapped function must open (and close) its own connection so a retry
    starts cleanly. All DB writes here are idempotent, so re-running is safe."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        last = None
        for attempt in range(1, DB_RETRY_ATTEMPTS + 1):
            try:
                return fn(*args, **kwargs)
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
                last = e
                if attempt == DB_RETRY_ATTEMPTS:
                    break
                wait = min(DB_RETRY_BASE * (2 ** (attempt - 1)), DB_RETRY_CAP)
                print(f"  ⏳ DB/network error ({e.__class__.__name__}); "
                      f"reconnecting, retry {attempt}/{DB_RETRY_ATTEMPTS - 1} in {wait}s")
                time.sleep(wait)
        raise last
    return wrapper

def extract_bedrooms(text):
    """Extract bedroom count from text."""
    if not text:
        return None

    text = text.lower()
    patterns = [
        r'(\d+)\s*bed',
        r'(\d+)\s*-\s*bed',
        r'(\d+)\s*br\b'
    ]

    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            count = int(match.group(1))
            if 1 <= count <= 10:
                return count

    return None

def extract_property_type(text):
    """Extract property type from text.

    Uses word-boundary regex (so 'apt' doesn't match inside other words) and
    recognises common listing abbreviations ('Semi-D', 'end of terrace').
    Generic dual-category boilerplate ('house/apartment', a listing-site label
    rather than a real type) is stripped first so it can't win by position.
    """
    if not text:
        return None

    text = text.lower()

    # Remove dual-category boilerplate that names both types generically
    # (e.g. 'house/apartment', 'house / apartment', 'houses & apartments').
    # These are listing-site category labels, not a real property type.
    text = re.sub(r'\bhouses?\s*[/&]\s*apartments?\b', ' ', text)
    text = re.sub(r'\bapartments?\s*[/&]\s*houses?\b', ' ', text)
    text = re.sub(r'\bhouses?\s+and\s+apartments?\b', ' ', text)

    # Ordered most-specific first; each entry is a list of regex alternatives.
    type_patterns = [
        ('semi-detached', [r'semi[\s-]?detached', r'semi[\s-]?d\b']),
        ('detached',      [r'\bdetached\b']),
        ('terraced',      [r'\bterraced\b', r'\bterrace\b',
                           r'end[\s-]?of[\s-]?terrace', r'\bmid[\s-]?terrace\b']),
        ('duplex',        [r'\bduplex\b']),
        ('bungalow',      [r'\bbungalow\b']),
        ('cottage',       [r'\bcottage\b']),
        ('apartment',     [r'\bapartment\b', r'\bapt\b']),
        ('house',         [r'\bhouse\b']),
    ]

    for prop_type, patterns in type_patterns:
        if any(re.search(p, text) for p in patterns):
            return prop_type

    return None


def _focused_result_text(soup, address, county, eircode=None):
    """Return text from only the search-result blocks that match the target
    address, so extraction is not polluted by unrelated listings or site
    boilerplate. Falls back to whole-page text if no block clearly matches.

    If an Eircode is known it is the strongest signal: any block containing it
    is definitively about this property (regardless of street-name variants),
    so those blocks are used exclusively when present.
    """
    blocks = soup.select('.result__body') or soup.select('.result')
    if not blocks:
        return soup.get_text()

    block_texts = [b.get_text(' ', strip=True) for b in blocks]

    # 1) Eircode match — unambiguous. Compare ignoring spaces/case.
    if eircode:
        ec_norm = eircode.replace(' ', '').upper()
        ec_hits = [bt for bt in block_texts
                   if ec_norm in bt.replace(' ', '').upper()]
        if ec_hits:
            return ' '.join(ec_hits)

    # 2) Fall back to distinctive address tokens: letters len>=3, excluding
    # generic street words and the county name (they recur across results).
    stop = {'the', 'and', 'of', 'co', 'county', 'ireland', 'road', 'street',
            'avenue', 'drive', 'close', 'court', 'park', 'lane', 'apt',
            'apartment', 'flat', 'unit', 'block', 'property', 'properties',
            'town', 'saint'}
    if county:
        stop |= set(re.findall(r'[a-z]{3,}', county.lower()))
    tokens = set(t for t in re.findall(r'[a-z]{3,}', address.lower()) if t not in stop)
    if not tokens:
        return soup.get_text()

    scored = [(sum(1 for t in tokens if t in bt.lower()), bt) for bt in block_texts]
    best = max(c for c, _ in scored)
    if best >= 2:
        thr = max(2, best - 1)
        matched = [bt for c, bt in scored if c >= thr]
    elif best == 1:
        matched = [bt for c, bt in scored if c == 1]
    else:
        matched = []

    return ' '.join(matched) if matched else soup.get_text()

# Search engines, tried in order. DuckDuckGo blocks long runs with 202
# bot-check pages (26 Nov 2026), so a blocked engine is skipped for
# ENGINE_COOLDOWN seconds and Brave takes over. Bing was tested and rejected:
# for scripted clients it answers only the house number ("5" -> the number 5).
# Test on 15 already-enriched sales (2026-11-27): Brave right on 10 bedrooms
# (1 wrong) and 11 types, no blocks at a 30s rate.
ENGINES = [
    ('duckduckgo', 'https://html.duckduckgo.com/html/', 'q', '.result__body'),
    ('brave', 'https://search.brave.com/search', 'q', 'div.snippet'),
]
ENGINE_COOLDOWN = 3600          # first block: skip the engine this long (--cooldown)
ENGINE_COOLDOWN_MAX = 8 * 3600  # repeated blocks double it, up to this
_engine_blocked_until = {}
_engine_strikes = {}            # blocks in a row per engine; reset on a good answer
ENGINE_USED = {}
# --single-request: make exactly one HTTP request to this engine, no retries,
# no waiting. A blocked answer ends the run without marking the row attempted.
SINGLE_REQUEST_ENGINE = None
BLOCKED = 'blocked'


def _search_engine(name, url, param, selector, search_query):
    """Return the result page soup with result blocks tagged .result__body,
    or None if the engine is blocked / errors."""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/120 Safari/537.36',
        'Accept-Language': 'en-IE,en;q=0.9',
    }
    response = requests.get(url, params={param: search_query}, headers=headers, timeout=30)
    soup = BeautifulSoup(response.text, 'html.parser') if response.status_code == 200 else None
    blocks = soup.select(selector) if soup else []
    if not blocks:
        # 202 bot-check, 429, or an empty/captcha page: treat as blocked
        strikes = _engine_strikes.get(name, 0)
        cooldown = min(ENGINE_COOLDOWN * 2 ** strikes, ENGINE_COOLDOWN_MAX)
        _engine_strikes[name] = strikes + 1
        _engine_blocked_until[name] = time.time() + cooldown
        print(f"  ⚠️  {name} blocked/empty (HTTP {response.status_code}); "
              f"skipping it for {cooldown // 60} min (block #{strikes + 1})")
        return None
    _engine_strikes[name] = 0
    for b in blocks:
        b['class'] = list(b.get('class', [])) + ['result__body']
    return soup


def search_web_for_property(address, county, max_retries=2, eircode=None):
    """Search the web for property details: DuckDuckGo, else Brave."""
    search_query = f"{address} {county} Ireland property"
    if SINGLE_REQUEST_ENGINE:
        name, url, param, selector = next(e for e in ENGINES if e[0] == SINGLE_REQUEST_ENGINE)
        try:
            soup = _search_engine(name, url, param, selector, search_query)
        except Exception as e:
            print(f"  ⚠️  {name} search failed: {e}")
            soup = None
        if soup is None:
            return BLOCKED, BLOCKED
        ENGINE_USED[name] = ENGINE_USED.get(name, 0) + 1
        text_content = _focused_result_text(soup, address, county, eircode).lower()
        return extract_bedrooms(text_content), extract_property_type(text_content)
    while all(_engine_blocked_until.get(n, 0) > time.time() for n, *_ in ENGINES):
        # Wait for the first cooldown to end rather than marking this
        # address attempted on an empty answer.
        wait = min(_engine_blocked_until.values()) - time.time()
        print(f"  ⏸  All search engines blocked; waiting {wait / 60:.0f} min", flush=True)
        time.sleep(max(wait, 1))
    for name, url, param, selector in ENGINES:
        if _engine_blocked_until.get(name, 0) > time.time():
            continue
        for attempt in range(max_retries):
            try:
                soup = _search_engine(name, url, param, selector, search_query)
                break
            except Exception as e:
                print(f"  ⚠️  {name} search failed (attempt {attempt + 1}/{max_retries}): {e}")
                soup = None
                if attempt < max_retries - 1:
                    time.sleep(5)
        if soup is None:
            continue
        ENGINE_USED[name] = ENGINE_USED.get(name, 0) + 1
        # Focus on the result blocks that match this address (or Eircode),
        # so unrelated listings and site boilerplate don't pollute extraction.
        text_content = _focused_result_text(soup, address, county, eircode).lower()
        return extract_bedrooms(text_content), extract_property_type(text_content)
    # Every engine got blocked during this call: retry once cooldowns end
    return search_web_for_property(address, county, max_retries, eircode)


def fetch_properties_to_enrich(conn, limit=100, year=2026, since=None, ids=None):
    """Fetch properties missing enrichment data, most recent first.

    By default targets the whole `year`; if `since` (YYYY-MM-DD) is given it is
    used as the lower date bound instead — e.g. to enrich only a fresh import
    window rather than the full year.
    """
    cur = conn.cursor()
    start_date = since if since else f'{year}-01-01'

    # Prioritize most recent sales first (December → January of the year).
    # Only fetch properties missing BOTH fields to maximize impact.
    # Use a sargable date RANGE (not EXTRACT(YEAR ...)) so the planner can use
    # properties_sale_date_idx as an Index Cond instead of a full index filter.
    # Eligible rows fall into three priority tiers (lower = scraped first):
    #   0  never attempted        (untyped, source NULL)        -> biggest info gain
    #   1  low-confidence guess   (source 'address_house_guess') -> upgrade to real data
    #   2  attempted, found empty (untyped, source 'web_enrichment') -> lowest yield, retry last
    # Census area guesses (scripts/census_property_types.py) keep this order: 'census_sa' was
    # never scraped (tier 0), 'census_sa_tried' was scraped empty before the guess (tier 2).
    # Within a tier, most-recent sales first.
    # Sargable date RANGE keeps properties_sale_date_idx usable.
    if ids:
        # Explicit id list (e.g. a fresh import): ignore the date window.
        date_filter, params = "id = ANY(%s)", (list(ids),)
    else:
        date_filter, params = "sale_date >= %s AND sale_date < %s", (start_date, f'{year + 1}-01-01')
    cur.execute(f"""
        SELECT id, address, county, sale_date, price, eircode
        FROM properties
        WHERE {date_filter}
          AND (
              (bedrooms IS NULL AND property_type IS NULL)
              OR property_type_source = 'address_house_guess'
              OR (bedrooms IS NULL AND property_type_source IN ('census_sa', 'census_sa_tried'))
          )
        ORDER BY
            CASE
                WHEN bedrooms IS NULL AND property_type IS NULL
                     AND property_type_source IS NULL           THEN 0
                WHEN property_type_source = 'census_sa'         THEN 0   -- type is an area guess, never scraped
                WHEN property_type_source = 'address_house_guess' THEN 1
                ELSE 2   -- attempted but empty ('web_enrichment' / 'census_sa_tried')
            END,
            sale_date DESC
        LIMIT %s
    """, params + (limit,))

    properties = []
    for row in cur.fetchall():
        properties.append({
            'id': row[0],
            'address': row[1],
            'county': row[2],
            'sale_date': row[3],
            'price': row[4],
            'eircode': row[5]
        })

    return properties

@with_db_retry
def update_property_enrichment(property_id, address, bedrooms, property_type):
    """Update property with enrichment data, applying to all sales of the same address.

    Web enrichment is treated as the authoritative source: on an address match it
    overwrites lower-confidence data (house guesses, legacy/unknown, NULL) but never
    the high-confidence 'address_apartment' labels from the address rule.

    Uses a fresh connection for each update to avoid pooling issues.
    """

    updates = []
    params = []

    if bedrooms is not None:
        updates.append("bedrooms = %s")
        params.append(bedrooms)

    if property_type is not None:
        # Stamp provenance so future runs know this is authoritative listing data.
        updates.append("property_type = %s")
        params.append(property_type)
        updates.append("property_type_source = 'web_enrichment'")

    if not updates:
        return False, 0

    # Guard: never let web enrichment overwrite the high-confidence apartment
    # labels derived from the address (~99% accurate vs the scraper's ~90%).
    # bedrooms may still be filled in for those rows.
    protect_type = "property_type_source IS DISTINCT FROM 'address_apartment'"

    # If we are only setting property_type (no bedrooms), skip rows already
    # protected; otherwise still allow the bedrooms-only update to proceed by
    # dropping the property_type assignment for protected rows would complicate
    # the SQL, so we simply exclude protected rows from the type overwrite.
    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()

        # Two sales can share identical address TEXT but be different dwellings
        # (e.g. subdivided/duplex units) distinguishable only by Eircode. Fetch
        # the subject property's Eircode so we can avoid propagating enrichment
        # to a same-address row whose Eircode contradicts it. Only enforce the
        # match when BOTH Eircodes exist; a NULL on either side can't be judged.
        cur.execute("SELECT eircode FROM properties WHERE id = %s", (property_id,))
        row = cur.fetchone()
        subject_eircode = row[0] if row else None
        subject_norm = (subject_eircode or "").replace(" ", "").upper() or None

        if subject_norm:
            # Sibling kept if it has no Eircode, or its Eircode matches ours.
            eircode_guard = (
                "(eircode IS NULL OR REPLACE(UPPER(eircode), ' ', '') = %s)"
            )
        else:
            eircode_guard = "TRUE"  # subject has no Eircode -> cannot discriminate

        # Find all sales of the same address that still need this update:
        # missing bedrooms, or a property_type that is safe to overwrite.
        select_params = [address]
        if subject_norm:
            select_params.append(subject_norm)
        cur.execute(f"""
            SELECT id, sale_date
            FROM properties
            WHERE address = %s
              AND {eircode_guard}
              AND (
                  bedrooms IS NULL
                  OR (property_type IS NULL AND {protect_type})
                  OR property_type_source IN ('address_house_guess', 'census_sa', 'census_sa_tried')
              )
            ORDER BY sale_date DESC
        """, select_params)

        rows = cur.fetchall()
        if not rows:
            return False, 0

        # Build the WHERE clause for the write. When we are overwriting the
        # property_type we must protect address_apartment rows. The Eircode
        # guard applies to the write too, so contradicting rows are untouched.
        if property_type is not None:
            where = f"address = %s AND {eircode_guard} AND {protect_type}"
        else:
            where = f"address = %s AND {eircode_guard}"

        params_copy = params.copy()
        params_copy.append(address)
        if subject_norm:
            params_copy.append(subject_norm)
        query = f"UPDATE properties SET {', '.join(updates)} WHERE {where}"
        cur.execute(query, params_copy)
        affected = cur.rowcount
        conn.commit()
        return True, affected
    finally:
        conn.close()

@with_db_retry
def propagate_to_other_sales(property_id):
    """Copy a freshly enriched sale's details to other sales of the same dwelling."""
    conn = psycopg2.connect(DATABASE_URL)
    try:
        return propagate_from(conn, property_id)
    finally:
        conn.close()


@with_db_retry
def mark_enrichment_attempted(address):
    """Record that an address was scraped but yielded nothing.

    Sets property_type_source = 'web_enrichment' on never-attempted rows (type
    and bedrooms still NULL) for this address, so they are DEPRIORITISED behind
    rows that have not yet been scraped at all. Only touches rows that are both
    untyped and unattempted; never downgrades apartment labels or house guesses
    (both carry a non-NULL property_type)."""
    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()
        cur.execute("""
            UPDATE properties
            SET property_type_source = 'web_enrichment'
            WHERE address = %s
              AND property_type IS NULL
              AND bedrooms IS NULL
              AND property_type_source IS NULL
        """, (address,))
        n = cur.rowcount
        # Census-typed rows keep their area guess but move to the retry-last tier.
        cur.execute("""
            UPDATE properties SET property_type_source = 'census_sa_tried'
            WHERE address = %s AND bedrooms IS NULL AND property_type_source = 'census_sa'
        """, (address,))
        conn.commit()
        return n + cur.rowcount
    finally:
        conn.close()


def run_enrichment_batch(batch_size=100, rate_limit_seconds=10, report_interval=5, year=2026, since=None, ids=None,
                         jitter_seconds=0):
    """Run batch enrichment process."""
    print("=" * 70)
    print(f"BATCH 6 ENRICHMENT: {year} Properties")
    print("=" * 70)
    print(f"Target: Properties missing both bedrooms AND property_type")
    if ids:
        print(f"Window: {len(ids)} ids from --ids-file (most recent first)")
    elif since:
        print(f"Window: sale_date >= {since} (most recent first)")
    else:
        print(f"Priority: December {year} → January {year} (most recent first)")
    print(f"Batch size: {batch_size}")
    print(f"Rate limit: {rate_limit_seconds}s + up to {jitter_seconds}s random between requests; "
          f"block cooldown {ENGINE_COOLDOWN // 60} min, doubling to {ENGINE_COOLDOWN_MAX // 60} min")
    print(f"Progress reports: Every {report_interval} properties")
    print()

    conn = psycopg2.connect(DATABASE_URL)

    # Fetch properties to enrich
    print("📊 Fetching properties to enrich...")
    properties = fetch_properties_to_enrich(conn, limit=batch_size, year=year, since=since, ids=ids)
    # Close immediately: the loop below uses its own short-lived connections per
    # write, so there is no reason to hold this one idle for the whole run (idle
    # connections are exactly what Supabase drops).
    conn.close()

    if not properties:
        print("✅ No properties to enrich!")
        return

    print(f"Found {len(properties)} properties to enrich")
    print()

    # Track statistics
    stats = {
        'total': len(properties),
        'enriched': 0,
        'partial': 0,
        'failed': 0,
        'duplicate_updates': 0,  # Track how many duplicate sales we updated
        'by_month': {}
    }

    results = []

    for i, prop in enumerate(properties, 1):
        month = prop['sale_date'].strftime('%Y-%m')
        if month not in stats['by_month']:
            stats['by_month'][month] = {'total': 0, 'enriched': 0}
        stats['by_month'][month]['total'] += 1

        print(f"[{i}/{len(properties)}] {prop['address'][:50]}")
        print(f"  📅 {prop['sale_date'].strftime('%d %b %Y')} | €{prop['price']:,.0f}")

        # Search web for property details
        bedrooms, property_type = search_web_for_property(
            prop['address'], prop['county'], eircode=prop.get('eircode'))
        if bedrooms == BLOCKED:
            print("  ⏹  Engine blocked; stopping without marking this row attempted")
            break

        # A dwelling with 4+ bedrooms is a house, not an apartment. Web results
        # for large properties sometimes still carry apartment boilerplate, so
        # treat a high bedroom count as decisive for the house/apartment split.
        if bedrooms is not None and bedrooms >= 4 and property_type in (None, 'apartment', 'duplex'):
            property_type = 'house'

        if bedrooms or property_type:
            success, count = update_property_enrichment(prop['id'], prop['address'], bedrooms, property_type)
            if success:
                # Same dwelling sold under a different spelling ("Dublin" vs
                # "Dublin 4", "Rd" vs "Road"): copy the details there too.
                count += propagate_to_other_sales(prop['id'])

            if success:
                if bedrooms and property_type:
                    if count > 1:
                        print(f"  ✅ Fully enriched: {bedrooms} bed, {property_type} (updated {count} sales)")
                        stats['duplicate_updates'] += (count - 1)
                    else:
                        print(f"  ✅ Fully enriched: {bedrooms} bed, {property_type}")
                    stats['enriched'] += 1
                    stats['by_month'][month]['enriched'] += 1
                else:
                    if count > 1:
                        print(f"  ⚠️  Partial: {bedrooms or '?'} bed, {property_type or '?'} (updated {count} sales)")
                    else:
                        print(f"  ⚠️  Partial: {bedrooms or '?'} bed, {property_type or '?'}")
                    stats['partial'] += 1
            else:
                print(f"  ❌ Update failed")
                stats['failed'] += 1
        else:
            # Record the attempt so this address is deprioritised behind
            # never-scraped rows on future runs.
            mark_enrichment_attempted(prop['address'])
            print(f"  ❌ No data found (marked attempted)")
            stats['failed'] += 1

        results.append({
            'id': prop['id'],
            'address': prop['address'],
            'sale_date': prop['sale_date'].isoformat(),
            'bedrooms': bedrooms,
            'property_type': property_type
        })

        # Progress report every N properties
        if i % report_interval == 0:
            print()
            print("─" * 70)
            print(f"📊 PROGRESS REPORT: {i}/{len(properties)} ({i/len(properties)*100:.1f}%)")
            print(f"   ✅ Fully enriched: {stats['enriched']} ({stats['enriched']/i*100:.1f}%)")
            print(f"   ⚠️  Partially enriched: {stats['partial']} ({stats['partial']/i*100:.1f}%)")
            print(f"   ❌ Failed: {stats['failed']} ({stats['failed']/i*100:.1f}%)")
            if stats['duplicate_updates'] > 0:
                print(f"   🎁 Bonus updates: {stats['duplicate_updates']} additional sales")
            print(f"   🔎 Engines used: {ENGINE_USED}")
            print("─" * 70)
            print()

        # Rate limiting
        if i < len(properties):
            time.sleep(rate_limit_seconds + random.uniform(0, jitter_seconds))

    # Save results to logs/enrichment_results/ (resolved relative to the
    # project root so it works regardless of the current working directory)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    results_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'logs', 'enrichment_results'
    )
    os.makedirs(results_dir, exist_ok=True)
    output_file = os.path.join(results_dir, f'enrichment_batch6_results_{timestamp}.json')
    with open(output_file, 'w') as f:
        json.dump(results, f, indent=2)

    print("=" * 70)
    print("BATCH 6 ENRICHMENT COMPLETE")
    print("=" * 70)
    print(f"Total processed: {stats['total']}")
    print(f"Fully enriched: {stats['enriched']} ({stats['enriched']/stats['total']*100:.1f}%)")
    print(f"Partially enriched: {stats['partial']} ({stats['partial']/stats['total']*100:.1f}%)")
    print(f"Failed: {stats['failed']} ({stats['failed']/stats['total']*100:.1f}%)")
    if stats['duplicate_updates'] > 0:
        print(f"Bonus: {stats['duplicate_updates']} additional sales enriched via duplicate detection!")
    print()
    print("Breakdown by month:")
    for month in sorted(stats['by_month'].keys(), reverse=True):
        m_stats = stats['by_month'][month]
        print(f"  {month}: {m_stats['enriched']}/{m_stats['total']} enriched")
    print()
    print(f"Results saved to: {output_file}")

if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='Batch 6: Enrich properties by sale year')
    parser.add_argument('--batch-size', type=int, default=100, help='Number of properties to process')
    parser.add_argument('--rate-limit', type=int, default=10, help='Seconds between requests')
    parser.add_argument('--jitter', type=int, default=0, help='Extra random 0..N seconds added to each gap')
    parser.add_argument('--cooldown', type=int, default=ENGINE_COOLDOWN // 60,
                        help='Minutes to skip an engine after its first block (doubles on repeat blocks)')
    parser.add_argument('--report-interval', type=int, default=5, help='Progress report every N properties')
    parser.add_argument('--year', type=int, default=2026, help='Sale year to target (default: 2026)')
    parser.add_argument('--since', type=str, default=None,
                        help='Lower sale_date bound YYYY-MM-DD (overrides year start; e.g. a fresh import window)')
    parser.add_argument('--ids-file', type=str, default=None,
                        help='File of property ids (whitespace-separated) to enrich; overrides --year/--since')
    parser.add_argument('--single-request', choices=[e[0] for e in ENGINES], default=None,
                        help='Make exactly one request to this engine (no retries/waits) and enrich one row; '
                             'for the once-a-day drip feed')

    args = parser.parse_args()
    if args.single_request:
        SINGLE_REQUEST_ENGINE = args.single_request
        args.batch_size = 1
    ENGINE_COOLDOWN = args.cooldown * 60
    ENGINE_COOLDOWN_MAX = max(ENGINE_COOLDOWN_MAX, ENGINE_COOLDOWN)

    run_enrichment_batch(
        batch_size=args.batch_size,
        rate_limit_seconds=args.rate_limit,
        jitter_seconds=args.jitter,
        report_interval=args.report_interval,
        year=args.year,
        since=args.since,
        ids=[int(x) for x in open(args.ids_file).read().split()] if args.ids_file else None
    )
