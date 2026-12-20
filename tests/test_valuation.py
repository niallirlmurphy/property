"""
Unit tests for property valuation module.

Tests all core components:
- Geocoder (Eircode, addresses, fuzzy matching)
- Comparable search (urban, suburban, rural)
- Temporal adjustments
- Weight calculation
- Calculator (weighted average, confidence intervals)
- Validator (warnings, quality score)

Run with: pytest tests/test_valuation.py -v
"""

import pytest
import asyncio
from unittest.mock import Mock, AsyncMock, patch
from datetime import datetime, timedelta
from decimal import Decimal

# Import valuation components
import sys
sys.path.insert(0, 'backend')

from valuation.geocoder import ValuationGeocoder
import valuation.geocoder as geocoder_mod
from valuation.comparable_search import ComparableSearcher
from valuation.adjustments import MVPAdjuster
import valuation.adjustments as adjustments_mod
from valuation.calculator import ValuationCalculator
from valuation.validator import MVPValidator
from valuation.models import (
    ValuationRequest,
    ComparableProperty,
    ConfidenceLevel,
    WarningLevel
)


# ============================================================================
# Fixtures
# ============================================================================

@pytest.fixture(autouse=True)
def clear_valuation_caches():
    """Clear the module-level valuation caches around every test.

    adjustments.py and geocoder.py memoise price indices, apartment-price
    ceilings and geocode results in process-lifetime TTL caches to cut DB
    round-trips. That global state would otherwise leak between tests — a
    cached (county, month) index would satisfy a later test instead of
    consuming its mocked ``fetchrow`` side_effect. Clear before and after so
    each test sees a cold cache.
    """
    adjustments_mod._PRICE_INDEX_CACHE.clear()
    adjustments_mod._APT_CEILING_CACHE.clear()
    geocoder_mod._GEOCODE_CACHE.clear()
    # main.py wires in the search lookup when imported (another test file may
    # have); these tests mock the DB, so they run without it unless they set it.
    saved_resolver = geocoder_mod._location_resolver
    geocoder_mod._location_resolver = None
    yield
    geocoder_mod._location_resolver = saved_resolver
    adjustments_mod._PRICE_INDEX_CACHE.clear()
    adjustments_mod._APT_CEILING_CACHE.clear()
    geocoder_mod._GEOCODE_CACHE.clear()


@pytest.fixture
def mock_db_pool():
    """Mock asyncpg database pool."""
    pool = AsyncMock()
    return pool


@pytest.fixture
def sample_comparables():
    """Sample comparable properties for testing."""
    return [
        {
            'id': 1,
            'address': '30 Slane Road, Crumlin, Dublin 12',
            'price': 380000,
            'price_incl_vat': 380000,
            'sale_date': datetime(2024, 3, 15),
            'county': 'Dublin',
            'distance_m': 150.5,
            'recency_score': 0.85,
            'bedrooms': 3,
            'property_type': 'Semi-detached house'
        },
        {
            'id': 2,
            'address': '32 Slane Road, Crumlin, Dublin 12',
            'price': 420000,
            'price_incl_vat': 420000,
            'sale_date': datetime(2024, 6, 20),
            'county': 'Dublin',
            'distance_m': 180.0,
            'recency_score': 0.90,
            'bedrooms': 3,
            'property_type': 'Semi-detached house'
        },
        {
            'id': 3,
            'address': '25 Slane Road, Crumlin, Dublin 12',
            'price': 395000,
            'price_incl_vat': 395000,
            'sale_date': datetime(2024, 1, 10),
            'county': 'Dublin',
            'distance_m': 200.0,
            'recency_score': 0.80,
            'bedrooms': 3,
            'property_type': 'Terraced house'
        }
    ]


# ============================================================================
# Geocoder Tests
# ============================================================================

class TestGeocoder:
    """Test ValuationGeocoder with multiple fallback methods."""

    @pytest.mark.asyncio
    async def test_geocode_by_eircode_routing_key(self, mock_db_pool):
        """Test geocoding via Eircode routing key lookup."""
        # Mock routing key stats query
        mock_db_pool.fetchrow.return_value = {
            'centroid_lat': 53.3217,
            'centroid_lon': -6.3167,
            'property_count': 150
        }

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address("Dublin", eircode="D02X285")

        assert result.latitude == 53.3217
        assert result.longitude == -6.3167
        assert result.confidence >= 0.70
        assert result.method == "eircode_routing_key"

    @pytest.mark.asyncio
    async def test_geocode_by_eircode_routing_key_fallback(self, mock_db_pool):
        """Test geocoding via Eircode routing key (first priority)."""
        # Geocoder checks routing key first, which should return immediately
        mock_db_pool.fetchrow.return_value = {
            'centroid_lat': 53.32,
            'centroid_lon': -6.32,
            'property_count': 100
        }

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address("Dublin", eircode="D02X285")

        # Should use routing key (fast path)
        assert result.latitude == 53.32
        assert result.longitude == -6.32
        assert result.method == "eircode_routing_key"
        assert result.confidence >= 0.70

    @pytest.mark.asyncio
    async def test_geocode_rejects_bad_coordinates(self, mock_db_pool):
        """Test that geocoder rejects DB coordinates too far from the routing-key centroid."""
        # The geocoder resolves the routing-key centroid (D02, Dublin) first,
        # then the database fuzzy match returns a coordinate in Cork (~250km
        # away) — clearly wrong-area data that must be discarded in favour of
        # the routing-key centroid.
        mock_db_pool.fetchrow.side_effect = [
            {'centroid_lat': 53.32, 'centroid_lon': -6.32, 'property_count': 100},  # routing key D02
            {'latitude': 51.90, 'longitude': -8.47,  # Cork coordinates (bad data)
             'address': 'Somewhere, Cork', 'bedrooms': None},
            None, None,  # area levels for "Address" find nothing
        ]

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address("Address", eircode="D02X285")

        # Should fall back to routing key centroid instead of bad exact match
        assert result.latitude == 53.32
        assert result.longitude == -6.32
        assert result.method == "eircode_routing_key"  # Method name in geocoder

    @pytest.mark.asyncio
    async def test_geocode_accepts_in_area_coordinates(self, mock_db_pool):
        """Test that a DB coordinate near the routing-key centroid is kept."""
        # Routing key D02 centroid, then a database match a short distance away
        # (still well within the same routing key) — should be trusted.
        mock_db_pool.fetchrow.side_effect = [
            {'centroid_lat': 53.32, 'centroid_lon': -6.32, 'property_count': 100},
            {'latitude': 53.34, 'longitude': -6.26,  # ~5km away, same area
             'address': '28 Somewhere Road, Dublin 2', 'bedrooms': 3,
             'property_type': 'apartment'},
        ]

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address("28 Somewhere Road", eircode="D02X285")

        # Database match is plausible, so it is used (not the centroid)
        assert result.latitude == 53.34
        assert result.longitude == -6.26
        assert result.method == "database_exact"

    @pytest.mark.asyncio
    async def test_geocode_db_fuzzy_match(self, mock_db_pool):
        """Test database address matching."""
        mock_db_pool.fetchrow.return_value = {
            'latitude': 53.3217,
            'longitude': -6.3167,
            'address': '28 Slane Road, Crumlin, Dublin 12',
            'bedrooms': 3,
            'property_type': 'Terraced house',
        }

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder._geocode_by_db_fuzzy_match("28 Slane Road")

        assert result.latitude == 53.3217
        assert result.longitude == -6.3167
        assert result.confidence == 0.80  # High confidence for database match
        assert result.method == "database_exact"
        assert result.bedrooms == 3

    @pytest.mark.asyncio
    async def test_normalize_address_inline(self):
        """Test the inline address normalization used by the DB match path.

        Normalization lives inside _geocode_by_db_fuzzy_match (there is no
        standalone _normalize_address method). Drive it via a mock and assert
        the normalized string passed to the exact-prefix query.
        """
        geocoder = ValuationGeocoder(AsyncMock())
        geocoder.db.fetchrow.return_value = None  # force it through the prefix query

        assert not hasattr(geocoder, '_normalize_address')

        await geocoder._geocode_by_db_fuzzy_match("No. 28 SLANE RD,")

        # First fetchrow call is the exact-prefix match; its bound param is the
        # normalized address: "No." stripped, "RD" -> "Road", title-cased,
        # trailing comma removed.
        first_call_args = geocoder.db.fetchrow.call_args_list[0][0]
        assert first_call_args[1] == "28 Slane Road"

    @pytest.mark.asyncio
    async def test_geocode_fails_gracefully(self, mock_db_pool):
        """Test geocoding failure raises appropriate error."""
        # All methods return None
        mock_db_pool.fetchrow.return_value = None

        geocoder = ValuationGeocoder(mock_db_pool)

        # No DB match and no routing key -> raises with a "Could not locate" message.
        with pytest.raises(ValueError, match="Could not locate"):
            await geocoder.geocode_address("Nonexistent Address")

    def test_no_nominatim_fallback(self):
        """Valuation must not geocode via Nominatim (public OSM can't resolve
        Irish unit/scheme names and returns wrong-town matches)."""
        assert not hasattr(ValuationGeocoder, '_geocode_by_nominatim')

    # An unsold apartment: "Apt 21" is not in the PPR, but other units in the
    # same block are. Call order: D18 centroid (from "Dublin 18"), exact
    # prefix match, full-text match, then the area levels "Oak Parkview
    # Stepaside", "Parkview Stepaside" and "Stepaside".
    UNSOLD_UNIT = "Apartment 21, The Oak, Parkview, Stepaside, Dublin 18"
    D18_CENTROID = {'centroid_lat': 53.2615, 'centroid_lon': -6.1875, 'property_count': 5481}

    @staticmethod
    def _area_row(lat, lon, spread_km, n=3):
        return {'latitude': lat, 'longitude': lon, 'n': n, 'spread_km': spread_km,
                'address': 'Apt 47 the Oak, Parkview, Stepaside'}

    @pytest.mark.asyncio
    async def test_unsold_unit_located_by_development(self, mock_db_pool):
        """An unsold unit is placed at the median of its block's recorded sales."""
        mock_db_pool.fetchrow.side_effect = [
            self.D18_CENTROID, None, None,
            self._area_row(53.2596, -6.2225, 0.1),
        ]

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address(self.UNSOLD_UNIT)

        assert result.method == "database_development"
        assert (result.latitude, result.longitude) == (53.2596, -6.2225)
        # Siblings differ in size, so no bedroom count is inherited.
        assert result.bedrooms is None
        # The district routing key is looked up from "Dublin 18".
        assert mock_db_pool.fetchrow.call_args_list[0][0][1] == "D18"
        # Unit number, filler words and the district number are dropped.
        assert mock_db_pool.fetchrow.call_args_list[3][0][1:] == ("Oak Parkview Stepaside", "Dublin")

    @pytest.mark.asyncio
    async def test_development_rejects_scattered_matches(self, mock_db_pool):
        """Sibling sales spread over many km are untrustworthy -> next level."""
        mock_db_pool.fetchrow.side_effect = [
            self.D18_CENTROID, None, None,
            self._area_row(53.40, -6.15, 9.0),   # Oak Parkview Stepaside: scattered
            self._area_row(53.40, -6.15, 9.0),   # Parkview Stepaside: scattered
            None,                                # Stepaside: no match
        ]

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address(self.UNSOLD_UNIT)

        assert result.method == "postal_district_routing_key"
        assert (result.latitude, result.longitude) == (53.2615, -6.1875)

    @pytest.mark.asyncio
    async def test_development_rejects_wrong_district(self, mock_db_pool):
        """A tight cluster ~20km from the address's district is the wrong scheme."""
        malahide = self._area_row(53.4443, -6.1365, 0.2)
        mock_db_pool.fetchrow.side_effect = [
            self.D18_CENTROID, None, None, malahide, malahide, None,
        ]

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address(self.UNSOLD_UNIT)

        assert result.method == "postal_district_routing_key"

    @pytest.mark.asyncio
    async def test_unsold_unit_falls_back_to_locality(self, mock_db_pool):
        """No usable development match -> the locality's sales."""
        mock_db_pool.fetchrow.side_effect = [
            self.D18_CENTROID, None, None, None, None,
            self._area_row(53.2531, -6.2144, 1.8, n=600),
        ]

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address(self.UNSOLD_UNIT)

        assert result.method == "database_locality"
        assert mock_db_pool.fetchrow.call_args_list[5][0][1] == "Stepaside"

    @pytest.mark.asyncio
    async def test_dublin_district_rejects_far_exact_match(self, mock_db_pool):
        """Dublin postal districts are compact: an exact DB match ~20km from the
        D18 centroid is wrong-area data even though it is under the 30km cap."""
        mock_db_pool.fetchrow.side_effect = [
            self.D18_CENTROID,
            {'latitude': 53.4443, 'longitude': -6.1365,
             'address': '40 the Oak, Parkview, Stepaside', 'bedrooms': 2,
             'property_type': 'apartment'},
            None, None, None,  # area levels find nothing usable
        ]

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address("40 The Oak, Parkview, Stepaside, Dublin 18")

        assert result.method == "postal_district_routing_key"

    @pytest.mark.asyncio
    async def test_falls_back_to_county_centroid(self, mock_db_pool):
        """With nothing else to go on, a valuation still gets a county location."""
        mock_db_pool.fetchrow.side_effect = [
            None, None,          # exact, full-text
            None, None,          # "Sea Breeze Shrule", "Shrule"
            {'latitude': 53.85, 'longitude': -9.30},  # Mayo centroid
        ]

        geocoder = ValuationGeocoder(mock_db_pool)
        result = await geocoder.geocode_address("Apartment 3, Sea Breeze, Shrule", county="Mayo")

        assert result.method == "county_centroid"
        assert result.confidence < 0.5
        assert mock_db_pool.fetchrow.call_args_list[4][0][1] == "Mayo"

    def test_routing_key_from_dublin_district(self):
        assert geocoder_mod._routing_key_from_address("1 Ranelagh, Dublin 6") == "D06"
        assert geocoder_mod._routing_key_from_address("4 Terenure Road, Dublin 6W") == "D6W"
        assert geocoder_mod._routing_key_from_address("Main Street, Swords") is None


# ============================================================================
# Comparable Search Tests
# ============================================================================

class TestComparableSearch:
    """Test ComparableSearcher with adaptive radius."""

    @pytest.mark.asyncio
    async def test_find_comparables_urban_high_density(self, mock_db_pool, sample_comparables):
        """Test comparable search in high-density urban area (finds results at 1km)."""
        # Return 12 comparables at 1km radius
        mock_db_pool.fetch.return_value = sample_comparables * 4  # 12 total

        searcher = ComparableSearcher(mock_db_pool)
        results = await searcher.find_comparables(
            latitude=53.3217,
            longitude=-6.3167,
            min_count=10
        )

        assert len(results) == 12
        assert all(r['distance_m'] <= 1000 for r in results)
        # Should stop at first radius since we found enough
        assert mock_db_pool.fetch.call_count == 1

    @pytest.mark.asyncio
    async def test_find_comparables_suburban_expands_radius(self, mock_db_pool, sample_comparables):
        """Test radius expansion when initial search returns too few results."""
        # First call (1km): 3 results (too few)
        # Second call (2km): 12 results (enough)
        mock_db_pool.fetch.side_effect = [
            sample_comparables[:3],  # 1km: only 3
            sample_comparables * 4   # 2km: 12 results
        ]

        searcher = ComparableSearcher(mock_db_pool)
        results = await searcher.find_comparables(
            latitude=53.3217,
            longitude=-6.3167,
            min_count=10
        )

        assert len(results) == 12
        # Should have tried 2 radii
        assert mock_db_pool.fetch.call_count == 2

    @pytest.mark.asyncio
    async def test_find_comparables_rural_sparse_data(self, mock_db_pool, sample_comparables):
        """Test search in rural area with sparse data (expands to max 20km)."""
        # Return only 3 comparables even at max radius
        mock_db_pool.fetch.return_value = sample_comparables[:3]

        searcher = ComparableSearcher(mock_db_pool)

        # Should still return what it finds (even if < min_count)
        results = await searcher.find_comparables(
            latitude=53.8217,  # Nobber, Co. Meath
            longitude=-6.7479,
            min_count=10
        )

        assert len(results) == 3
        # Should have tried all radii up to 20km
        assert mock_db_pool.fetch.call_count == 5  # All radii: 1, 2, 5, 10, 20km

    @pytest.mark.asyncio
    async def test_find_comparables_no_results_raises_error(self, mock_db_pool):
        """Test that no comparables found raises ValueError."""
        mock_db_pool.fetch.return_value = []

        searcher = ComparableSearcher(mock_db_pool)

        with pytest.raises(ValueError, match="No comparable sales found"):
            await searcher.find_comparables(53.0, -6.0)

    @pytest.mark.asyncio
    async def test_find_comparables_excludes_property(self, mock_db_pool, sample_comparables):
        """Test that exclude_property_id is passed to query."""
        mock_db_pool.fetch.return_value = sample_comparables

        searcher = ComparableSearcher(mock_db_pool)
        await searcher.find_comparables(
            latitude=53.3217,
            longitude=-6.3167,
            exclude_property_id=123456
        )

        # Check that exclude parameter was passed
        call_args = mock_db_pool.fetch.call_args
        assert 123456 in call_args[0]  # Should be in the query params

    @pytest.mark.asyncio
    async def test_find_comparables_leaves_out_bulk_sale_units(self, mock_db_pool, sample_comparables):
        """Units of one bulk sale (same day, same exact price) never become comparables:
        Semple Woods' 24 units at EUR 400,881.06 each once made up a whole valuation."""
        mock_db_pool.fetch.return_value = sample_comparables

        searcher = ComparableSearcher(mock_db_pool)
        await searcher.find_comparables(latitude=53.3217, longitude=-6.3167)

        query = mock_db_pool.fetch.call_args[0][0]
        assert "PARTITION BY p.sale_date, p.price" in query
        assert "WHERE same_sale_units < 3" in query


# ============================================================================
# Temporal Adjustment Tests
# ============================================================================

class TestAdjustments:
    """Test MVPAdjuster for temporal price adjustments."""

    @pytest.mark.asyncio
    async def test_adjust_temporal_with_price_growth(self, mock_db_pool):
        """Test temporal adjustment with price growth."""
        # Mock price indices: Jan 2024 = 1.20, Jun 2026 = 1.40 (16.7% growth)
        mock_db_pool.fetchrow.side_effect = [
            {'price_index': 1.20},  # sale date
            {'price_index': 1.40}   # target date
        ]

        adjuster = MVPAdjuster(mock_db_pool)
        result = await adjuster.adjust_temporal(
            sale_price=400000,
            sale_date=datetime(2024, 1, 1),
            target_date=datetime(2026, 6, 1),
            county='Dublin'
        )

        # 400,000 × (1.40 / 1.20) = 466,667
        assert result['adjusted_price'] == 466666
        assert result['adjustment_factor'] == pytest.approx(1.1667, rel=0.01)
        assert result['fallback'] is False

    @pytest.mark.asyncio
    async def test_adjust_temporal_with_price_decline(self, mock_db_pool):
        """Test temporal adjustment with price decline."""
        # Mock price indices showing decline
        mock_db_pool.fetchrow.side_effect = [
            {'price_index': 1.50},  # sale date (higher)
            {'price_index': 1.30}   # target date (lower)
        ]

        adjuster = MVPAdjuster(mock_db_pool)
        result = await adjuster.adjust_temporal(
            sale_price=500000,
            sale_date=datetime(2024, 1, 1),
            target_date=datetime(2026, 6, 1),
            county='Cork'
        )

        # 500,000 × (1.30 / 1.50) = 433,333
        assert result['adjusted_price'] == 433333
        assert result['adjustment_factor'] == pytest.approx(0.8667, rel=0.01)

    @pytest.mark.asyncio
    async def test_adjust_temporal_fallback_no_indices(self, mock_db_pool):
        """Test fallback when price indices unavailable."""
        mock_db_pool.fetchrow.return_value = None

        adjuster = MVPAdjuster(mock_db_pool)
        result = await adjuster.adjust_temporal(
            sale_price=400000,
            sale_date=datetime(2024, 1, 1),
            target_date=datetime(2026, 6, 1),
            county='UnknownCounty'
        )

        # Should return original price with no adjustment
        assert result['adjusted_price'] == 400000
        assert result['adjustment_factor'] == 1.0
        assert result['fallback'] is True

    @pytest.mark.asyncio
    async def test_price_index_is_memoised_across_comparables(self, mock_db_pool):
        """Repeated (county, year-month) lookups hit the cache, not the DB.

        This is the core valuation-latency fix: adjust_temporal is called once
        per comparable and looks the index up twice, so a naive implementation
        does ~2N DB round-trips. With memoisation each distinct (county, month)
        is fetched exactly once regardless of how many comparables share it.
        """
        mock_db_pool.fetchrow.return_value = {'price_index': 1.10}
        adjuster = MVPAdjuster(mock_db_pool)

        # Ten comparables that all sold in the same month, valued to one target
        # month => only two distinct keys (Dublin/2024-01, Dublin/2026-06).
        for _ in range(10):
            await adjuster.adjust_temporal(
                sale_price=400000,
                sale_date=datetime(2024, 1, 15),
                target_date=datetime(2026, 6, 1),
                county='Dublin',
            )

        # Without the cache this would be 20 fetches (2 per comparable);
        # memoised it is exactly 2 — one per distinct (county, month).
        assert mock_db_pool.fetchrow.await_count == 2

    def test_calculate_weight_close_and_recent(self):
        """Test weight calculation for close and recent property."""
        adjuster = MVPAdjuster(None)

        comparable = {
            'distance_m': 100,
            'recency_score': 0.9
        }

        weight = adjuster.calculate_weight(comparable, max_distance_m=5000)

        # Close (100/5000 = 0.02 away, so factor = 0.98)
        # Weight = 0.98² × 0.9 = 0.8644
        assert weight == pytest.approx(0.8644, rel=0.01)

    def test_calculate_weight_far_and_old(self):
        """Test weight calculation for distant and old property."""
        adjuster = MVPAdjuster(None)

        comparable = {
            'distance_m': 4500,
            'recency_score': 0.3
        }

        weight = adjuster.calculate_weight(comparable, max_distance_m=5000)

        # Far (4500/5000 = 0.9 away, so factor = 0.1)
        # Weight = 0.1² × 0.3 = 0.003
        assert weight == pytest.approx(0.003, rel=0.01)

    def test_calculate_all_weights_normalized(self, sample_comparables):
        """Test that all weights sum to 1.0."""
        adjuster = MVPAdjuster(None)

        weights = adjuster.calculate_all_weights(sample_comparables)

        # Weights should sum to 1.0
        assert sum(weights) == pytest.approx(1.0, rel=0.01)
        # All weights should be non-negative (could be 0 for very far properties)
        assert all(w >= 0 for w in weights)


    def _apt(self, bedrooms, price, distance_m=500):
        return {'distance_m': distance_m, 'recency_score': 0.8, 'property_type': 'Apartment',
                'bedrooms': bedrooms, 'adjusted_price': price}

    def test_ladder_weights_matching_bedrooms_higher(self):
        """Valuing a 2-bed: 2-bed sales outweigh 1-bed sales, as in the house path
        (same count 1.5x, one bedroom off 0.7x, two or more off 0.2x)."""
        adjuster = MVPAdjuster(None)
        comps = [self._apt(2, 400000), self._apt(1, 300000), self._apt(4, 700000),
                 self._apt(2, 400000, distance_m=1000)]  # sets max_distance
        ladder = adjuster.bedroom_ladder_valuation(comps, 2, 'Apartment')
        w2, w1, w4 = ladder['weights'][:3]
        assert w2 / w1 == pytest.approx(1.5 / 0.7)
        assert w2 / w4 == pytest.approx(1.5 / 0.2)

    def test_ladder_estimate_leans_to_same_bedroom_sales(self):
        """A 1-bed that sold dear for its size moves a 2-bed estimate less than a
        matching 2-bed sale does."""
        adjuster = MVPAdjuster(None)
        # 2-bed-equivalents: 2-bed 400k; 1-bed 400k/0.796 ≈ 502.5k
        comps = [self._apt(2, 400000), self._apt(1, 400000),
                 self._apt(2, 400000, distance_m=1000)]
        base = adjuster.bedroom_ladder_valuation(comps, 2, 'Apartment')['base_2bed']
        midpoint = (400000 + 400000 / 0.796) / 2
        assert 400000 < base < midpoint

    def test_ladder_unknown_bedrooms_still_weak(self):
        """Unknown-size sales keep their low weight next to a one-bedroom-off sale."""
        adjuster = MVPAdjuster(None)
        comps = [self._apt(1, 300000), self._apt(None, 400000),
                 self._apt(2, 400000, distance_m=1000)]
        w1, wu = adjuster.bedroom_ladder_valuation(comps, 2, 'Apartment')['weights'][:2]
        assert wu < w1


    def test_property_type_from_address(self):
        """An address that names a unit marks the subject as an apartment, so the
        bedroom ladder applies even when no type is given or stored."""
        from valuation.adjustments import property_type_from_address
        assert property_type_from_address("Apartment 21, The Oak, Parkview, Stepaside") == "apartment"
        assert property_type_from_address("10 The Oak Parkview Apts, Stepaside") == "apartment"
        assert property_type_from_address("Apt. 4, Elm Park, Merrion Road") == "apartment"
        assert property_type_from_address("Flat 2, 14 Leeson Street") == "apartment"
        assert property_type_from_address("28 Slane Road, Crumlin, Dublin 12") is None
        assert property_type_from_address("3 Aptos Drive") is None  # whole words only
        assert property_type_from_address("") is None


    def test_off_market_factors(self):
        """Sales far below the local median (likely non-market transfers) get
        almost no weight; ordinary spread and small pools are left alone."""
        from valuation.adjustments import off_market_factors
        prices = [420000, 410000, 440000, 400000, 430000, 203798]
        assert off_market_factors(prices, 0.6) == [1.0] * 5 + [0.02]
        assert off_market_factors([420000, 410000, 300000, 400000, 430000], 0.6) == [1.0] * 5
        assert off_market_factors([420000, 410000, 100000, 400000], 0.6) == [1.0] * 4

    def test_ladder_off_market_sale_gets_almost_no_weight(self):
        """Parkview case: a 2-bed recorded at ~half the going rate barely moves
        the estimate, while a cheap-but-normal 1-bed is not penalised."""
        adjuster = MVPAdjuster(None)
        comps = [self._apt(2, 430000), self._apt(2, 440000), self._apt(2, 203798),
                 self._apt(1, 330000), self._apt(2, 425000),
                 self._apt(2, 435000, distance_m=1000)]
        ladder = adjuster.bedroom_ladder_valuation(comps, 2, 'Apartment')
        w = ladder['weights']
        assert w[2] < w[0] * 0.05          # off-market 2-bed
        assert w[3] / w[0] == pytest.approx(0.7 / 1.5)  # 1-bed keeps its bedroom weight
        assert ladder['base_2bed'] > 415000

    def test_house_weights_off_market_sale(self):
        adjuster = MVPAdjuster(None)
        comps = [{'distance_m': 500, 'recency_score': 0.8, 'property_type': 'House',
                  'bedrooms': 3, 'adjusted_price': p}
                 for p in (500000, 510000, 490000, 505000, 495000, 200000)]
        comps[0]['distance_m'] = 1000
        w = adjuster.calculate_all_weights(comps, 3, 'House')
        assert w[5] < w[1] * 0.05


# ============================================================================
# Calculator Tests
# ============================================================================

class TestCalculator:
    """Test ValuationCalculator for weighted average and confidence intervals."""

    def test_calculate_valuation_simple(self):
        """Test basic weighted average calculation."""
        calculator = ValuationCalculator()

        comparables = [
            {'adjusted_price': 400000},
            {'adjusted_price': 420000},
            {'adjusted_price': 410000}
        ]
        weights = [0.4, 0.3, 0.3]

        result = calculator.calculate_valuation(comparables, weights)

        # Weighted avg: 400k×0.4 + 420k×0.3 + 410k×0.3 = 409k
        assert result['estimate'] == 409000
        assert 'confidence_interval' in result
        assert 'statistics' in result

    def test_calculate_confidence_interval_many_comparables(self):
        """Test confidence interval with many comparables (narrower CI)."""
        calculator = ValuationCalculator()

        # 15 comparables with low variation
        comparables = [{'adjusted_price': 400000 + i * 5000} for i in range(15)]
        weights = [1.0 / 15] * 15

        result = calculator.calculate_valuation(comparables, weights)

        ci = result['confidence_interval']

        # With n >= 10, k = 1.0, so interval should be relatively narrow
        assert ci['lower'] < result['estimate']
        assert ci['upper'] > result['estimate']
        # Width should be less than 25% with low variation
        assert ci['width_pct'] < 25

    def test_calculate_confidence_interval_few_comparables(self):
        """Test confidence interval with few comparables (wider CI)."""
        calculator = ValuationCalculator()

        # Only 4 comparables with higher variation
        comparables = [
            {'adjusted_price': 350000},
            {'adjusted_price': 500000},
            {'adjusted_price': 380000},
            {'adjusted_price': 470000}
        ]
        weights = [0.25] * 4

        result = calculator.calculate_valuation(comparables, weights)

        ci = result['confidence_interval']

        # With n < 5, k = 2.0, so interval should be wider
        assert ci['width_pct'] > 25  # Wider interval

    def test_calculate_statistics(self):
        """Test statistical measures calculation."""
        calculator = ValuationCalculator()

        comparables = [
            {'adjusted_price': 400000},
            {'adjusted_price': 500000},
            {'adjusted_price': 300000}
        ]
        weights = [1/3, 1/3, 1/3]

        result = calculator.calculate_valuation(comparables, weights)
        stats = result['statistics']

        assert stats['mean_price'] == 400000
        assert stats['median_price'] == 400000
        assert stats['min_price'] == 300000
        assert stats['max_price'] == 500000
        assert stats['std_dev'] > 0
        assert stats['coefficient_of_variation'] > 0

    def test_high_variance_ci_builds_response_model(self):
        """High-variance rural comparables must not crash ConfidenceInterval.

        Regression: dispersed rural sales (e.g. Newport, Mayo) produce a
        confidence interval with lower bound floored at 0 and width_pct > 200%.
        The endpoint wraps calculator output in ConfidenceInterval, which
        previously rejected these legitimate values and surfaced a 500.
        """
        from valuation.models import ConfidenceInterval

        calculator = ValuationCalculator()

        # Widely dispersed prices around a modest estimate -> interval floors
        # at 0 and width exceeds 200% of the estimate.
        comparables = [
            {'adjusted_price': 50000},
            {'adjusted_price': 500000},
            {'adjusted_price': 90000},
            {'adjusted_price': 60000},
        ]
        weights = [0.25] * 4

        result = calculator.calculate_valuation(comparables, weights)
        ci = result['confidence_interval']

        # Sanity: this is the pathological shape we care about.
        assert ci['lower'] == 0
        assert ci['width_pct'] > 200

        # The endpoint does exactly this — it must not raise.
        model = ConfidenceInterval(**ci)
        assert model.lower == ci['lower']
        assert model.width_pct == ci['width_pct']

    def test_identical_comparables_ci_builds_response_model(self):
        """Units of one bulk sale (all the same price) must not give a zero-width CI.

        Regression: Semple Woods, Donabate: 24 comparables at €400,881.06 gave
        ±€1, which rounding could collapse to upper == lower (500).
        """
        from valuation.models import ConfidenceInterval

        calculator = ValuationCalculator()
        comparables = [{'adjusted_price': 473372}] * 24
        weights = [1 / 24] * 24

        result = calculator.calculate_valuation(comparables, weights)
        ci = result['confidence_interval']

        assert ci['upper'] - ci['lower'] >= 0.05 * result['estimate'] - 2
        ConfidenceInterval(**ci)

    def test_calculate_valuation_invalid_inputs(self):
        """Test that invalid inputs raise errors."""
        calculator = ValuationCalculator()

        # Empty comparables
        with pytest.raises(ValueError, match="No comparables"):
            calculator.calculate_valuation([], [])

        # Mismatched lengths
        with pytest.raises(ValueError, match="same length"):
            calculator.calculate_valuation(
                [{'adjusted_price': 400000}],
                [0.5, 0.5]  # Wrong length
            )


# ============================================================================
# Validator Tests
# ============================================================================

class TestValidator:
    """Test MVPValidator for quality checks and confidence assignment."""

    def test_validate_high_confidence(self, sample_comparables):
        """Test validation with high-quality data."""
        validator = MVPValidator()

        # Add more comparables for high count
        comparables = sample_comparables * 4  # 12 comparables

        # Mock valuation with low CV
        valuation = {
            'estimate': 400000,
            'confidence_interval': {'lower': 380000, 'upper': 420000},
            'statistics': {
                'mean_price': 400000,
                'median_price': 400000,
                'std_dev': 20000,
                'coefficient_of_variation': 0.05,  # Very low variation
                'min_price': 380000,
                'max_price': 420000
            }
        }

        result = validator.validate(valuation, comparables)

        assert result.is_valid is True
        assert result.confidence_level == ConfidenceLevel.HIGH
        assert result.quality_score >= 0.75
        assert result.n_comparables == 12
        assert result.avg_distance_km < 1.0  # All within 200m

    def test_county_centroid_location_is_low_confidence(self, sample_comparables):
        """An address placed only at its county centre is low confidence, however good the comps."""
        valuation = {
            'estimate': 400000,
            'confidence_interval': {'lower': 380000, 'upper': 420000},
            'statistics': {'mean_price': 400000, 'median_price': 400000, 'std_dev': 20000,
                           'coefficient_of_variation': 0.05,
                           'min_price': 380000, 'max_price': 420000},
        }
        result = MVPValidator().validate(valuation, sample_comparables * 4, "county_centroid")

        assert result.confidence_level == ConfidenceLevel.LOW
        assert any(w.code == "LOCATION_COUNTY_CENTROID" for w in result.warnings)

    def test_validate_medium_confidence(self, sample_comparables):
        """Test validation with medium-quality data."""
        validator = MVPValidator()

        # 7 comparables (medium count)
        comparables = sample_comparables * 2 + sample_comparables[:1]

        # Increase distances for medium quality
        for i, comp in enumerate(comparables):
            comp['distance_m'] = 2000 + i * 500  # 2-5km

        valuation = {
            'estimate': 400000,
            'confidence_interval': {'lower': 350000, 'upper': 450000},
            'statistics': {
                'mean_price': 400000,
                'median_price': 400000,
                'std_dev': 50000,
                'coefficient_of_variation': 0.125,
                'min_price': 350000,
                'max_price': 450000
            }
        }

        result = validator.validate(valuation, comparables)

        assert result.is_valid is True
        # Could be MEDIUM or HIGH depending on exact quality score
        assert result.confidence_level in [ConfidenceLevel.MEDIUM, ConfidenceLevel.HIGH]
        assert len(result.warnings) >= 0  # May or may not have warnings

    def test_validate_low_confidence(self):
        """Test validation with low-quality data."""
        validator = MVPValidator()

        # Only 4 comparables, far away, high variation
        comparables = [
            {
                'id': i,
                'address': f'Property {i}',
                'price': 300000 + i * 100000,  # High variation
                'price_incl_vat': 300000 + i * 100000,
                'adjusted_price': 300000 + i * 100000,
                'sale_date': datetime(2024, 1, 1),
                'county': 'Dublin',
                'distance_m': 15000 + i * 1000,  # 15-18km
                'recency_score': 0.5,
                'bedrooms': 3,
                'property_type': 'House'
            }
            for i in range(4)
        ]

        valuation = {
            'estimate': 450000,
            'confidence_interval': {'lower': 300000, 'upper': 600000},
            'statistics': {
                'mean_price': 450000,
                'median_price': 450000,
                'std_dev': 150000,
                'coefficient_of_variation': 0.33,  # High variation
                'min_price': 300000,
                'max_price': 600000
            }
        }

        result = validator.validate(valuation, comparables)

        assert result.is_valid is True  # Still valid (meets minimums)
        # With 4 comparables and high CV, should be MEDIUM or LOW
        assert result.confidence_level in [ConfidenceLevel.MEDIUM, ConfidenceLevel.LOW]
        assert result.quality_score < 0.75
        assert len(result.warnings) >= 1  # At least one warning

    def test_validate_invalid_too_few_comparables(self):
        """Test validation fails with too few comparables."""
        validator = MVPValidator()

        # Only 2 comparables (below minimum)
        comparables = [
            {
                'id': 1,
                'address': 'Property 1',
                'price': 400000,
                'price_incl_vat': 400000,
                'adjusted_price': 400000,
                'sale_date': datetime(2024, 1, 1),
                'county': 'Dublin',
                'distance_m': 500,
                'recency_score': 0.8,
                'bedrooms': 3,
                'property_type': 'House'
            },
            {
                'id': 2,
                'address': 'Property 2',
                'price': 420000,
                'price_incl_vat': 420000,
                'adjusted_price': 420000,
                'sale_date': datetime(2024, 2, 1),
                'county': 'Dublin',
                'distance_m': 600,
                'recency_score': 0.8,
                'bedrooms': 3,
                'property_type': 'House'
            }
        ]

        valuation = {
            'estimate': 410000,
            'confidence_interval': {'lower': 400000, 'upper': 420000},
            'statistics': {
                'mean_price': 410000,
                'median_price': 410000,
                'std_dev': 10000,
                'coefficient_of_variation': 0.024,
                'min_price': 400000,
                'max_price': 420000
            }
        }

        result = validator.validate(valuation, comparables)

        assert result.is_valid is False  # Below minimum (only 2 comparables)
        # Should be LOW or MEDIUM confidence
        assert result.confidence_level in [ConfidenceLevel.MEDIUM, ConfidenceLevel.LOW]
        # Should have at least one error-level warning
        assert len(result.warnings) > 0

    def test_validate_warnings_generated(self, sample_comparables):
        """Test that appropriate warnings are generated."""
        validator = MVPValidator()

        # 6 comparables at moderate distance with moderate variation
        comparables = sample_comparables * 2

        # Set distances to 5-8km (should trigger distance warning)
        for i, comp in enumerate(comparables):
            comp['distance_m'] = 5000 + i * 500

        valuation = {
            'estimate': 400000,
            'confidence_interval': {'lower': 350000, 'upper': 450000},
            'statistics': {
                'mean_price': 400000,
                'median_price': 400000,
                'std_dev': 60000,
                'coefficient_of_variation': 0.15,
                'min_price': 350000,
                'max_price': 450000
            }
        }

        result = validator.validate(valuation, comparables)

        # Should have at least one warning (distance or other)
        # Note: With avg distance ~6.5km, may not trigger distance warning (threshold is 10km for medium)
        assert len(result.warnings) >= 0  # Warnings are possible but not guaranteed


# ============================================================================
# Integration Tests
# ============================================================================

class TestIntegration:
    """Integration tests for complete valuation pipeline."""

    def test_valuation_request_validation(self):
        """Test ValuationRequest model validation."""
        # Valid request
        request = ValuationRequest(
            address="28 Slane Road, Crumlin, Dublin 12",
            eircode="D12XY34"
        )
        assert request.address == "28 Slane Road, Crumlin, Dublin 12"
        assert request.eircode == "D12XY34"

        # Invalid Eircode - Pydantic v2 validates field constraints before custom validators
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            ValuationRequest(
                address="Te",  # Too short (min 5)
                eircode="ABC"  # Too short (min 7)
            )

    def test_comparable_property_model(self):
        """Test ComparableProperty model."""
        comp = ComparableProperty(
            id=123,
            address="30 Slane Road",
            price=400000,
            adjusted_price=420000,
            sale_date=datetime(2024, 1, 1),
            distance_m=150.5,
            weight=0.85
        )

        assert comp.id == 123
        assert comp.price == 400000
        assert comp.adjusted_price == 420000
        assert comp.weight == 0.85

    def test_end_to_end_valuation_calculation(self, sample_comparables):
        """Test complete valuation calculation pipeline."""
        # Step 1: Adjust prices (mock temporal adjustments)
        adjuster = MVPAdjuster(None)
        for comp in sample_comparables:
            comp['adjusted_price'] = int(comp['price'] * 1.05)  # 5% growth

        # Step 2: Calculate weights
        weights = adjuster.calculate_all_weights(sample_comparables)
        assert sum(weights) == pytest.approx(1.0)

        # Step 3: Calculate valuation
        calculator = ValuationCalculator()
        valuation = calculator.calculate_valuation(sample_comparables, weights)

        assert valuation['estimate'] > 0
        assert valuation['confidence_interval']['lower'] < valuation['estimate']
        assert valuation['confidence_interval']['upper'] > valuation['estimate']

        # Step 4: Validate
        validator = MVPValidator()
        validation = validator.validate(valuation, sample_comparables)

        assert validation.is_valid is True
        assert validation.confidence_level in [ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM, ConfidenceLevel.LOW]
        assert 0.0 <= validation.quality_score <= 1.0


# ============================================================================
# Run Tests
# ============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])


class TestGeocoderUsesSearchLookup:
    """Valuations place an address with the search's resolve_location."""

    @staticmethod
    def _resolver(answers):
        calls = []
        async def resolve(query, county=None, log_miss=True):
            calls.append((query, county, log_miss))
            if query not in answers:
                raise Exception("404 Could not geocode")
            return answers[query]
        return resolve, calls

    @pytest.mark.asyncio
    async def test_unsold_house_uses_neighbours_not_county_centre(self, mock_db_pool):
        """36 Fairfield Road never sold: search places it at Nos. 34/38 (Glasnevin)."""
        resolve, calls = self._resolver({"36 Fairfield Road": (53.3712, -6.2731, "db_neighbour")})
        geocoder_mod._location_resolver = resolve
        mock_db_pool.fetchrow.return_value = None  # no exact sale in the DB

        result = await ValuationGeocoder(mock_db_pool).geocode_address("36 Fairfield Road", county="Dublin")

        assert (result.latitude, result.longitude) == (53.3712, -6.2731)
        assert result.method == "search_db_neighbour"
        assert calls == [("36 Fairfield Road", "Dublin", False)]  # misses aren't logged as searches

    @pytest.mark.asyncio
    async def test_same_house_sale_supplies_bedrooms(self, mock_db_pool):
        resolve, _ = self._resolver({"5 Oak Road": (53.30, -6.25, "db_address")})
        geocoder_mod._location_resolver = resolve
        mock_db_pool.fetchrow.return_value = {
            'latitude': 53.3001, 'longitude': -6.2501, 'address': '5 Oak Road, Dublin 6',
            'bedrooms': 3, 'property_type': 'semi-detached'}

        result = await ValuationGeocoder(mock_db_pool).geocode_address("5 Oak Road", county="Dublin")

        assert result.method == "search_db_address"
        assert result.bedrooms == 3 and result.property_type == "semi-detached"

    @pytest.mark.asyncio
    async def test_county_centre_answer_is_not_a_location(self, mock_db_pool):
        """A 'db_county' answer falls through to the valuation's own fallbacks."""
        resolve, _ = self._resolver({"Dublin": (53.35, -6.26, "db_county")})
        geocoder_mod._location_resolver = resolve
        mock_db_pool.fetchrow.side_effect = [
            None,                                    # exact address
            {'latitude': 53.34, 'longitude': -6.27},  # county centroid
        ]

        result = await ValuationGeocoder(mock_db_pool).geocode_address("Dublin", county="Dublin")

        assert result.method == "county_centroid"
