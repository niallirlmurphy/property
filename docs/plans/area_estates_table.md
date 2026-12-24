# Plan: "Prices by estate" table on area pages (for the 1 Jan 2027 page-data refresh)

Why: Search Console shows people search estate names ("ardmore hills mullingar",
"rusheen ard sligo", "honeypark"), and no other site publishes per-estate PPR figures. It
also gives each area page a block of content that only that town has.

## What the page shows

On `/area/:slug`, under the year table, add "Prices by estate in {town}": up to 15 estates/streets
with sales in the last 3 full years plus the current year. Columns: estate, sales, median,
latest sale (month). Sorted by sales. Link an estate to its `/street/` or `/development/`
page if one exists.

## Data (one cheap query per area, in the monthly run)

New script `scripts/generate_area_estates.py`. It writes `frontend/src/data/area_estates/{slug}.json`
and follows the monthly page-data stamp (key `area_estates`, `--force` to override).
For each area in `frontend/src/areas.ts` (read slug, centre from `data/areas/{slug}.json`,
radius_km, match, routing_keys):

```sql
SET statement_timeout = '15s'; SET work_mem = '32MB';
SELECT address_normalized, price, sale_date
FROM properties
WHERE ST_DWithin(geog, ST_MakePoint($lon, $lat)::geography, $radius_m)   -- GIST index
  AND sale_date >= make_date(extract(year from now())::int - 3, 1, 1)
  AND NOT not_full_market_price AND NOT COALESCE(stats_excluded, false)
  AND NOT COALESCE(geocode_suspect, false)
```

That's about 1-2k rows per area and 64 areas, all through the geog index. Run it from a local
script with `DATABASE_URL`. Don't add a backend endpoint for this, so nothing new on Railway.

Apply the locality filter (match terms / routing keys) in Python, as `/search` does.

## Estate name from the address (Python, reuse `backend/address_normalize.py`)

- First comma part, with the leading house number removed ("56 Sommerville" → "Sommerville",
  "158 Limekiln Wood" → "Limekiln Wood")
- Apartments ("Apt 3 The Chestnut, Athlumney Wood"): the block name is not the estate, so use
  the next part ("Athlumney Wood")
- Skip parts that are the town itself, a county, or a bare road type ("Main Street" is kept
  only if every one of its rows is in this town)
- Keep estates with ≥5 sales and drop bulk-looking duplicates (same price on the same day)

## Check before publishing

- Spot-check Navan, Athlone, Ennis and Rathgar against `/search` on the local backend
- Run `python3 scripts/cso_compare.py` as usual. Estate medians don't change any page totals.
- Add to the ppr-import skill, step 7 (page data), and to CLAUDE.md's page-data list
