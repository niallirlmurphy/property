"""Year built from the register's new-home sales (scripts/census_enrich.py). No database."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from census_enrich import year_built_updates  # noqa: E402

NEW, OLD = "New Dwelling house /Apartment", "Second-Hand Dwelling house /Apartment"


def sale(i, addr, d, desc, eir=None, yb=None, pt=(53.5, -6.5), county="Meath"):
    # Same tuple layout as census_enrich.read_rows
    return (i, addr, eir, county, None, dt.date(*d), desc, None, None, yb, pt[1], pt[0])


def test_new_sale_year_passes_to_later_resales_of_the_same_dwelling():
    rows = [
        sale(1, "12 Oak Drive, Ashbourne", (2016, 5, 1), NEW),
        sale(2, "12 Oak Drive, Ashbourne", (2021, 3, 1), OLD),
        sale(3, "12 Oak Drive, Ashbourne", (2012, 1, 1), OLD),                    # older building
        sale(4, "12 Oak Drive, Ashbourne", (2022, 1, 1), OLD, pt=(53.6, -6.5)),   # 11 km away
        sale(5, "Apt 3, The Moorings, Navan", (2019, 1, 1), NEW, eir="C15AB12"),
        sale(6, "Apartment 3, The Moorings, Navan", (2023, 1, 1), OLD, eir="C15AB12", pt=(53.7, -6.7)),
        sale(7, "Apt 4, The Moorings, Navan", (2023, 1, 1), OLD, eir="C15AB99"),  # other unit
        sale(8, "Units 1-40 Bridge Hall", (2018, 1, 1), NEW),                     # bulk: own year only
        sale(9, "Teach Nua, Cill Mhantáin", (2020, 1, 1), "Teach/Árasán Cónaithe Nua"),
    ]
    assert year_built_updates(rows) == {
        1: (2016, "ppr_new"), 2: (2016, "ppr_new_resale"),
        5: (2019, "ppr_new"), 6: (2019, "ppr_new_resale"),
        8: (2018, "ppr_new"), 9: (2020, "ppr_new"),
    }


def test_new_import_resale_picks_up_a_stored_year():
    earlier = [sale(10, "5 Elm Park, Navan", (2015, 1, 1), NEW, yb=2015)]
    rows = [sale(11, "5 Elm Park, Navan", (2026, 12, 1), OLD)]
    assert year_built_updates(rows, earlier) == {11: (2015, "ppr_new_resale")}


def test_unchanged_year_is_not_rewritten():
    rows = [sale(1, "12 Oak Drive, Ashbourne", (2016, 5, 1), NEW, yb=2016),
            sale(2, "12 Oak Drive, Ashbourne", (2021, 3, 1), OLD, yb=2016)]
    assert year_built_updates(rows) == {}
