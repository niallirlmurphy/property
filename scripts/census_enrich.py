#!/usr/bin/env python3
"""Census 2022 small areas and the register's new-home flag -> per-sale data, in ONE
table read and ONE write per changed row (Disk IO budget).

1. House vs apartment (property_type, source 'census_sa' / 'census_sa_tried')
   Blank types only, for visible geocodes with no APT/FLAT token in the address. The sale's
   Census 2022 Small Area (~80-120 homes) must be >= --min-share one type (SAPS T6_1:
   houses HB_H vs flats FA_H). Tested 2026-12-28 on 4,176 web-enriched sales: areas >=95%
   one type agree 89%, 85-95% agree 84%, below that 61-75% (scripts/tmp/saps_prior_test.py).
   'census_sa_tried' keeps the enrichment queue's "scraped, found nothing" marker.
   Enrichment and propagation replace either with real data.

2. Year built (year_built, migration 011), exact only:
   'ppr_new'         the sale is "New Dwelling house /Apartment": its sale year
   'ppr_new_resale'  a later sale of the same dwelling (propagate_enrichment rules: same
                     Eircode + house number, or same house/street key within 25 m)
   Sales of that address BEFORE its first new-home sale are an older building: left blank.

3. data/census/sa_links.json (full run only): Small Area -> the routing key and county most
   of its sales carry, for scripts/generate_census_data.py (area/Eircode/county pages).

Data in data/census/ (gitignored; CC BY 4.0, credit "Central Statistics Office" and
"Tailte Éireann"): saps_sa.csv (CSO Census 2022 SAPS by Small Area), sa2022.geojson
(Tailte Small Areas 2022, generalised 20 m, EPSG:4326).

Usage:
  python3 scripts/census_enrich.py                          # dry run: counts only
  python3 scripts/census_enrich.py --apply                  # full table (one read)
  python3 scripts/census_enrich.py --ids-file logs/new_ids_X.txt --apply   # a new import
  python3 scripts/census_enrich.py --undo --apply           # clear census types + year_built
"""
import argparse
import collections
import csv
import json
import os
import re
import sys
import time
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values
from shapely import points
from shapely.geometry import shape
from shapely.strtree import STRtree

sys.path.insert(0, os.path.dirname(__file__))
from propagate_enrichment import BULK_RE, _same_dwelling, eir, house_no, text_key  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CENSUS = ROOT / "data" / "census"
APT_RE = re.compile(r"\b(APT|APTS|APARTMENT|APARTMENTS|FLAT)\b", re.I)
NEW_RE = re.compile(r"^(new dwelling|teach/.*nua)", re.I)     # English + Irish wording
CENSUS_SOURCES = ("census_sa", "census_sa_tried")


def load_areas():
    saps = {}
    with open(CENSUS / "saps_sa.csv", newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            saps[r["GUID"]] = (int(r["T6_1_HB_H"] or 0), int(r["T6_1_FA_H"] or 0))
    gj = json.load(open(CENSUS / "sa2022.geojson"))
    geoms, guids = [], []
    for feat in gj["features"]:
        g = shape(feat["geometry"])
        geoms.append(g if g.is_valid else g.buffer(0))   # generalisation leaves self-intersections
        guids.append(feat["properties"]["SA_GUID_2022"])
    return saps, geoms, guids


def read_rows(cur, ids):
    where, params = "", []
    if ids is not None:
        where, params = "WHERE id = ANY(%s)", [ids]
    cur.execute(f"""
        SELECT id, COALESCE(address_normalized, address), eircode, county, routing_key,
               sale_date, description, property_type, property_type_source, year_built,
               CASE WHEN geog IS NOT NULL AND NOT COALESCE(geocode_suspect, false)
                    THEN ST_X(geog::geometry) END,
               CASE WHEN geog IS NOT NULL AND NOT COALESCE(geocode_suspect, false)
                    THEN ST_Y(geog::geometry) END
        FROM properties {where}""", params)
    return cur.fetchall()


def year_built_updates(rows, earlier=()):
    """{id: (year, source)} for rows whose year_built should change.
    rows: tuples as read_rows (the sales to update); earlier: other sales of the same
    addresses (ids mode), which can pass on a stored year."""
    I_ID, I_ADDR, I_EIR, I_CO, I_DATE, I_DESC, I_YB, I_LON, I_LAT = 0, 1, 2, 3, 5, 6, 9, 10, 11
    out = {}
    for r in rows:   # every new-home sale: its own sale year
        if NEW_RE.match(r[I_DESC] or "") and r[I_DATE] and r[I_YB] != r[I_DATE].year:
            out[r[I_ID]] = (r[I_DATE].year, "ppr_new")

    buckets = collections.defaultdict(list)
    for r in list(rows) + list(earlier):
        if BULK_RE.search(r[I_ADDR] or ""):
            continue
        k, e, h = text_key(r[I_ADDR]), eir(r[I_EIR]), house_no(r[I_ADDR])
        if k:
            buckets[("t", k, (r[I_CO] or "").lower())].append(r)
        if e and h:
            buckets[("e", e, h)].append(r)

    def as_src(r):
        return dict(addr=r[I_ADDR], eir=eir(r[I_EIR]),
                    pt=(r[I_LAT], r[I_LON]) if r[I_LAT] is not None else None)

    def year_of(r):   # a sale that fixes the build year: sold new, or already carries one
        if NEW_RE.match(r[I_DESC] or "") and r[I_DATE]:
            return r[I_DATE].year
        return r[I_YB]

    targets = {r[I_ID] for r in rows}
    done = set(out)
    for group in buckets.values():
        if len(group) < 2:
            continue
        sources = sorted((r for r in group if r[I_DATE] and year_of(r)), key=lambda r: r[I_DATE])
        if not sources:
            continue
        for c in group:
            # A sale BEFORE the first new-home sale of its address is an older building: skip.
            if c[I_ID] not in targets or c[I_ID] in done or not c[I_DATE]:
                continue
            for src in sources:
                if src[I_DATE] >= c[I_DATE]:
                    break
                if src[I_ID] != c[I_ID] and _same_dwelling(as_src(src), as_src(c)):
                    done.add(c[I_ID])
                    if c[I_YB] != year_of(src):
                        out[c[I_ID]] = (year_of(src), "ppr_new_resale")
                    break
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    ap.add_argument("--min-share", type=float, default=0.85,
                    help="minimum share of the majority type in the Small Area (default 0.85)")
    ap.add_argument("--ids-file", help="only these ids (one per line), e.g. a fresh import")
    ap.add_argument("--batch", type=int, default=2000, help="rows per committed update")
    ap.add_argument("--undo", action="store_true", help="clear census types and year_built")
    a = ap.parse_args()

    if not os.environ.get("DATABASE_URL"):
        sys.exit("DATABASE_URL not set")
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    cur = conn.cursor()
    cur.execute("SET statement_timeout = '300s'; SET work_mem = '32MB'")

    if a.undo:
        cur.execute("""SELECT count(*) FILTER (WHERE property_type_source IN %s),
                              count(*) FILTER (WHERE year_built IS NOT NULL) FROM properties""",
                    (CENSUS_SOURCES,))
        print("census types: {:,}, year_built: {:,}".format(*cur.fetchone()))
        if a.apply:
            cur.execute("""UPDATE properties SET property_type = NULL,
                               property_type_source = CASE WHEN property_type_source = 'census_sa_tried'
                                                           THEN 'web_enrichment' END
                           WHERE property_type_source IN %s""", (CENSUS_SOURCES,))
            cur.execute("UPDATE properties SET year_built = NULL, year_built_source = NULL "
                        "WHERE year_built IS NOT NULL")
            conn.commit()
            print("cleared")
        return

    ids = None
    if a.ids_file:
        ids = [int(x) for x in open(a.ids_file).read().split() if x.strip()]
    t0 = time.time()
    rows = read_rows(cur, ids)
    print(f"read {len(rows):,} rows ({time.time() - t0:.0f}s)")
    earlier = []
    if ids is not None:   # earlier sales of the same addresses (indexed address_normalized)
        addrs = sorted({r[1] for r in rows if r[1]})
        cur.execute("""
            SELECT id, COALESCE(address_normalized, address), eircode, county, routing_key,
                   sale_date, description, property_type, property_type_source, year_built,
                   ST_X(geog::geometry), ST_Y(geog::geometry)
            FROM properties WHERE address_normalized = ANY(%s) AND NOT (id = ANY(%s))""",
                    (addrs, ids))
        earlier = cur.fetchall()

    # --- Small Area per visible point
    saps, geoms, guids = load_areas()
    tree = STRtree(geoms)
    vis = [i for i, r in enumerate(rows) if r[10] is not None]
    p_idx, s_idx = tree.query(points([(rows[i][10], rows[i][11]) for i in vis]), predicate="within")
    sa_of = {vis[p]: guids[s] for p, s in zip(p_idx.tolist(), s_idx.tolist())}
    print(f"visible geocodes: {len(vis):,}, inside a Small Area: {len(sa_of):,}")

    # --- 1. house / apartment
    type_upd, tc = {}, collections.Counter()
    for i, r in enumerate(rows):
        if r[7] is not None or i not in sa_of or APT_RE.search(r[1] or ""):
            continue
        h, f = saps.get(sa_of[i], (0, 0))
        if not h + f:
            continue
        if max(h, f) / (h + f) < a.min_share:
            tc["mixed"] += 1
            continue
        t = "apartment" if f > h else "house"
        tc[t] += 1
        type_upd[r[0]] = (t, "census_sa_tried" if r[8] == "web_enrichment" else "census_sa")
    print(f"house/apartment (min share {a.min_share:.0%}): house {tc['house']:,}, "
          f"apartment {tc['apartment']:,}, mixed area left blank {tc['mixed']:,}")

    # --- 2. year built
    yb_upd = year_built_updates(rows, earlier)
    yc = collections.Counter(s for _, s in yb_upd.values())
    print(f"year built: {yc['ppr_new']:,} new-home sales, {yc['ppr_new_resale']:,} later resales")

    # --- 3. Small Area -> routing key / county (full run only)
    if ids is None:
        rk, co = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
        for i, g in sa_of.items():
            if rows[i][4]:
                rk[g][rows[i][4]] += 1
            if rows[i][3]:
                co[g][rows[i][3]] += 1
        links = {g: {"routing_key": rk[g].most_common(1)[0][0] if rk[g] else None,
                     "county": co[g].most_common(1)[0][0] if co[g] else None,
                     "sales": sum(co[g].values())} for g in set(rk) | set(co)}
        if a.apply:
            json.dump(links, open(CENSUS / "sa_links.json", "w"))
        print(f"Small Areas with sales: {len(links):,} of {len(guids):,}"
              + (" -> data/census/sa_links.json" if a.apply else ""))

    if not a.apply:
        print("dry run: nothing written (add --apply)")
        return
    upd = [(pid, *(type_upd.get(pid) or (None, None)), *(yb_upd.get(pid) or (None, None)))
           for pid in sorted(set(type_upd) | set(yb_upd))]
    done = 0
    for i in range(0, len(upd), a.batch):
        execute_values(cur, """
            UPDATE properties p SET
              property_type = CASE WHEN v.t IS NOT NULL AND p.property_type IS NULL
                                   THEN v.t ELSE p.property_type END,
              property_type_source = CASE WHEN v.t IS NOT NULL AND p.property_type IS NULL
                                          THEN v.ts ELSE p.property_type_source END,
              year_built = COALESCE(v.y, p.year_built),
              year_built_source = CASE WHEN v.y IS NOT NULL THEN v.ys ELSE p.year_built_source END
            FROM (VALUES %s) AS v(id, t, ts, y, ys)
            WHERE p.id = v.id""", upd[i:i + a.batch],
            template="(%s, %s::text, %s::text, %s::smallint, %s::text)", page_size=a.batch)
        conn.commit()
        done += cur.rowcount
        if (i // a.batch) % 25 == 0:
            print(f"  {done:,} / {len(upd):,} rows written", flush=True)
        time.sleep(0.5)    # spread the writes out (Disk IO budget)
    print(f"✅ wrote {done:,} rows")


if __name__ == "__main__":
    main()
