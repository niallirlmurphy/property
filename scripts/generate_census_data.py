#!/usr/bin/env python3
"""Write frontend/src/data/census.json: Census 2022 age-of-homes and heating mix for the
area, Eircode and county pages (and Ireland as a whole, for comparison).

Source: CSO Census 2022 Small Area Population Statistics (SAPS), tables T6_2 (permanent
private households by year built) and T6_5 (by central heating fuel); Small Area
boundaries from Tailte Éireann. Both CC BY 4.0: credit "Central Statistics Office" (no
CSO logo). Files in data/census/ (gitignored), see scripts/census_enrich.py.

Which Small Areas count for a page:
  area     Small Areas whose inside point is within the page's radius_km of its centre
           (frontend/src/data/areas/*.json)
  eircode  Small Areas where most of our geocoded sales carry that routing key
  county   Small Areas where most of our sales carry that county
The last two come from data/census/sa_links.json, written by a full
`python3 scripts/census_enrich.py --apply`.

Census 2022 doesn't change until the next census (2027), so this needs re-running only
when the area list or sa_links.json changes. No database, no monthly stamp.
Usage: python3 scripts/generate_census_data.py
"""
import csv
import glob
import json
import math
import os
from pathlib import Path

from shapely.geometry import shape

ROOT = Path(__file__).resolve().parent.parent
CENSUS = ROOT / "data" / "census"
FRONT = ROOT / "frontend" / "src" / "data"
OUT = FRONT / "census.json"
MIN_HOMES = 200      # fewer households than this: too few to show percentages

BUILT = [   # label, SAPS T6_2 columns (households)
    ("Before 1946", ["T6_2_PRE19H", "T6_2_19_45H"]),
    ("1946–1970", ["T6_2_46_60H", "T6_2_61_70H"]),
    ("1971–1990", ["T6_2_71_80H", "T6_2_81_90H"]),
    ("1991–2000", ["T6_2_91_00H"]),
    ("2001–2010", ["T6_2_01_10H"]),
    ("2011 or later", ["T6_2_11_15H", "T6_2_16LH"]),
]
HEAT = [    # label, SAPS T6_5 columns (households)
    ("Oil", ["T6_5_OCH"]),
    ("Natural gas", ["T6_5_NGCH"]),
    ("Electricity (incl. heat pumps)", ["T6_5_ECH"]),
    ("Solid fuel (coal, peat, wood)", ["T6_5_CCH", "T6_5_PCH", "T6_5_WCH"]),
    ("LPG", ["T6_5_LPGCH"]),
    ("Other or none", ["T6_5_OTH", "T6_5_NCH"]),
]


def county_slug(name):
    return name.strip().lower().replace(" ", "-")


def km(lat1, lon1, lat2, lon2):
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    return 6371 * math.hypot(x, math.radians(lat2 - lat1))


def main():
    sa = {}
    with open(CENSUS / "saps_sa.csv", newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            sa[r["GUID"]] = {
                "built": [sum(int(r[c] or 0) for c in cols) for _, cols in BUILT],
                "heat": [sum(int(r[c] or 0) for c in cols) for _, cols in HEAT],
            }
    pts = {}
    for f in json.load(open(CENSUS / "sa2022.geojson"))["features"]:
        g = shape(f["geometry"])
        p = (g if g.is_valid else g.buffer(0)).representative_point()
        pts[f["properties"]["SA_GUID_2022"]] = (p.y, p.x)
    links = json.load(open(CENSUS / "sa_links.json")) if (CENSUS / "sa_links.json").exists() else {}

    def summarise(guids):
        built = [0] * len(BUILT)
        heat = [0] * len(HEAT)
        for g in guids:
            if g in sa:
                built = [a + b for a, b in zip(built, sa[g]["built"])]
                heat = [a + b for a, b in zip(heat, sa[g]["heat"])]
        nb, nh = sum(built), sum(heat)
        if nb < MIN_HOMES or nh < MIN_HOMES:
            return None

        def pct(v, n):
            return round(100 * v / n, 1)
        return {
            "homes": nb, "small_areas": len(guids),
            "built": [{"label": lab, "pct": pct(v, nb)} for (lab, _), v in zip(BUILT, built)],
            "heat": [{"label": lab, "pct": pct(v, nh)} for (lab, _), v in zip(HEAT, heat)],
        }

    out = {"source": "Central Statistics Office, Census 2022 Small Area Population Statistics "
                     "(tables 6.2 and 6.5); Small Area boundaries: Tailte Éireann. CC BY 4.0.",
           "source_url": "https://www.cso.ie/en/census/census2022/census2022smallareapopulationstatistics/",
           "national": summarise(list(sa)), "areas": {}, "routing_keys": {}, "counties": {}}

    for f in sorted(glob.glob(str(FRONT / "areas" / "*.json"))):
        d = json.load(open(f))
        c, r = d.get("center"), d.get("radius_km")
        if not c or not r:
            continue
        guids = [g for g, (lat, lon) in pts.items() if km(c["lat"], c["lon"], lat, lon) <= r]
        s = summarise(guids)
        if s:
            out["areas"][d["slug"]] = s

    by_rk, by_county = {}, {}
    for g, l in links.items():
        if l.get("routing_key"):
            by_rk.setdefault(l["routing_key"], []).append(g)
        if l.get("county"):
            by_county.setdefault(county_slug(l["county"]), []).append(g)
    for k, gs in sorted(by_rk.items()):
        if (s := summarise(gs)):
            out["routing_keys"][k] = s
    for k, gs in sorted(by_county.items()):
        if (s := summarise(gs)):
            out["counties"][k] = s

    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    print(f"wrote {OUT.relative_to(ROOT)}: {len(out['areas'])} areas, {len(out['routing_keys'])} "
          f"routing keys, {len(out['counties'])} counties ({OUT.stat().st_size // 1024} KB)"
          + ("" if links else "  [no sa_links.json yet: run census_enrich.py --apply]"))


if __name__ == "__main__":
    main()
