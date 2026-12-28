"""Pure helpers behind the search fallbacks in backend/main.py (no DB needed)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
os.environ.setdefault("DATABASE_URL", "postgresql://localhost/unused")
from main import _drop_bare_county, _dublin_was_assumed, _expand_dublin_district, _find_eircode, _split_postal_address  # noqa: E402


def test_split_postal_address_strips_eircode_and_county():
    assert _split_postal_address("1 wellington place, trim, county meath, c15v6rt") == \
        ("1 wellington place, trim", "C15V6RT", "Meath")
    assert _split_postal_address("26 the chase, stillorgan, dublin, a94 fk68") == \
        ("26 the chase, stillorgan, dublin", "A94FK68", None)
    assert _split_postal_address("12 Main St, Co. Cork") == ("12 Main St", None, "Cork")


def test_split_postal_address_finds_eircode_anywhere():
    assert _split_postal_address(
        "9 st patrick's terrace, ballalease, donabate, co. dublin, k36 cf98, ireland") == \
        ("9 st patrick's terrace, ballalease, donabate", "K36CF98", "Dublin")
    assert _split_postal_address("K36 CF98, 9 St Patricks Terrace, Donabate") == \
        ("9 St Patricks Terrace, Donabate", "K36CF98", None)


def test_find_eircode_anywhere_in_query():
    assert _find_eircode("a92ek06 laytown") == ("A92EK06", "laytown")
    assert _find_eircode("laytown A92 EK06 meath") == ("A92EK06", "laytown, meath")
    assert _find_eircode("6 pelletstown avenue, dublin 15, d15c6he") == ("D15C6HE", "6 pelletstown avenue, dublin 15")
    assert _find_eircode("D6W Y123 rathfarnham") == ("D6WY123", "rathfarnham")


def test_find_eircode_ignores_road_numbers_and_plain_words():
    for q in ["N11 Dart station", "12 R132 Road, Swords", "Dublin 15", "1316857nh",
              "Apt 12 Block B, Main Street", "M50 Business Park"]:
        assert _find_eircode(q) == (None, q), q


def test_split_postal_address_leaves_bare_eircodes_and_street_names():
    assert _split_postal_address("F91P7Y7") == ("F91P7Y7", None, None)
    assert _split_postal_address("D6W Y123") == ("D6W Y123", None, None)
    assert _split_postal_address("25 Clare Road") == ("25 Clare Road", None, None)


def test_dublin_only_assumed_when_nobody_chose_it():
    assert _dublin_was_assumed("tipperstown", None)
    assert not _dublin_was_assumed("tipperstown", "Dublin")
    assert not _dublin_was_assumed("Swords, Dublin", None)
    assert not _dublin_was_assumed("Main St, Tuam, Co Galway", None)


def test_place_typos_corrected():
    from address_normalize import normalize_address as n
    assert n("12 Main St, Castlenock, Dublin 15") == "12 Main Street, Castleknock, Dublin 15"
    assert n("Apt 3, Harold Cross Road, Dublin 6W").startswith("Apt 3, Harolds Cross Road")
    assert n("2 Saint Georges Avenue, Kiliiney") == "2 Saint Georges Avenue, Killiney"
    assert n("Rathoath Road, Finglas") == "Ratoath Road, Finglas"
    assert (n("Apt 4 Charletown Centre, Charlsetown Place, St Margeret's Rd, Finglas")
            == "Apt 4 Charlestown Centre, Charlestown Place, Saint Margaret's Road, Finglas")
    assert n("Cahrlestown Centre, St Magaret's Road") == "Charlestown Centre, Saint Margaret's Road"
    assert n("12 St Margerets Road, Finglas") == "12 Saint Margarets Road, Finglas"
    assert n("14 Wolftone Street, Sligo") == "14 Wolfe Tone Street, Sligo"
    assert n("3 wolfetone park") == "3 Wolfe Tone Park"


def test_real_lookalike_places_untouched():
    from address_normalize import normalize_address as n
    for a in ["Croghan, Offaly", "Carrigaloe, Cobh", "Kinsalebeg, Youghal", "Bagnalstown, Carlow",
              "Ballincrokig, Cork", "Milltown Malbay, Clare", "10 Tallaght Road"]:
        assert n(a) == a


def test_st_before_and_is_street():
    from address_normalize import normalize_address as n
    assert n("Clarence St and Georges Place, Dun Laoghaire") == "Clarence Street and Georges Place, Dun Laoghaire"
    assert n("5 St Mobhi Road, Dublin 9") == "5 Saint Mobhi Road, Dublin 9"


def test_dublin_road_is_not_the_county():
    assert _dublin_was_assumed("carton wood, dublin road", None)
    assert _dublin_was_assumed("rinuccini, dublin rd", None)
    assert not _dublin_was_assumed("Dublin Road, Swords, Dublin", None)
    assert not _dublin_was_assumed("Carton Wood, Dublin", None)


def test_dms_coordinates():
    from main import _parse_dms
    lat, lon = _parse_dms("53°22'19.8\"N 8°49'23.3\"W")
    assert abs(lat - 53.37217) < 1e-4 and abs(lon + 8.82314) < 1e-4
    assert _parse_dms("53 Main Street") is None


def test_sentence_lead_in_stripped():
    from main import _strip_lead_in
    assert _strip_lead_in("3 bedroom house in stepaside") == "stepaside"
    assert _strip_lead_in("houses for sale in Lucan") == "Lucan"
    assert _strip_lead_in("semi-detached house near Swords, Dublin") == "Swords, Dublin"
    assert _strip_lead_in("12 Main Street, Lucan") == "12 Main Street, Lucan"
    assert _strip_lead_in("Apartments, Block A, Smithfield") == "Apartments, Block A, Smithfield"


def test_american_center_becomes_centre():
    from address_normalize import normalize_address as n
    from places import normalize_place
    assert n("Unit 4, Dundrum Town Center, Dublin 16") == "Unit 4, Dundrum Town Centre, Dublin 16"
    assert normalize_place("Dundrum Town Center") == "dundrum town centre"
    assert n("12 Centenary Road") == "12 Centenary Road"


def test_wolfe_tone_spellings():
    from address_normalize import normalize_address as n
    from places import normalize_place
    for q in ["wolftone street limerick", "wolf tone street limerick", "wolfetone street limerick"]:
        assert normalize_place(q) == "wolfe tone street limerick", q
    assert n("43 WOLF TONE ST, SLIGO") == "43 Wolfe Tone Street, Sligo"


def test_relax_tokens_drops_qualifiers_and_trailing_county():
    from main import _relax_tokens
    tokens = ["rear", "34", "upper", "william", "street", "listowel", "county", "kerry"]
    assert _relax_tokens(tokens) == (["34", "william", "street", "listowel"], "Kerry")
    # Dublin stays the default, not a hint; a county word mid-address is kept.
    assert _relax_tokens(["12", "main", "street", "dublin"]) == (["12", "main", "street", "dublin"], None)
    assert _relax_tokens(["25", "clare", "road"]) == (["25", "clare", "road"], None)


def test_expand_dublin_district_shorthand():
    assert _expand_dublin_district("grace park manor d9") == "grace park manor Dublin 9"
    assert _expand_dublin_district("x road, D6W") == "x road, Dublin 6W"
    assert _expand_dublin_district("x road d 15, dublin") == "x road Dublin 15, dublin"
    for q in ["Apartment D1, The Courtyard", "apt d1", "block d2", "road d19", "d9 grace park", "D15C6HE"]:
        assert _expand_dublin_district(q) == q, q


def test_drop_bare_county_only_after_street_and_town():
    # Stored as "117 Betaghstown Wood, Eastham Road, Bettystown": "Meath" must not be required.
    assert _drop_bare_county("117 Betaghstown Wood, Bettystown, Meath") == \
        ("117 Betaghstown Wood, Bettystown", "Meath")
    assert _drop_bare_county("12 Main Street, Kildare") is None        # Kildare is the town
    assert _drop_bare_county("4 Kildare Road, Crumlin, Dublin 12") is None
    assert _drop_bare_county("25 Clare Road") is None
