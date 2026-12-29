-- Year built per sale, only where the register proves it (scripts/census_enrich.py):
--   'ppr_new'         this sale is a "New Dwelling house /Apartment" sale: built about its sale year
--   'ppr_new_resale'  a later sale of a home first sold new (same dwelling rules as
--                     scripts/propagate_enrichment.py)
-- Homes never sold new since 2010 stay NULL: a Census small-area guess would be right
-- only ~37-47% of the time, so area year-built mixes go on the area pages instead.
-- Nullable columns with no default: metadata-only change, no table rewrite.
ALTER TABLE properties ADD COLUMN IF NOT EXISTS year_built SMALLINT;
ALTER TABLE properties ADD COLUMN IF NOT EXISTS year_built_source TEXT;
