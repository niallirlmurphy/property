export interface Property {
  id: number;
  sale_date: string;
  address: string;
  county: string | null;
  eircode: string | null;
  price: number;
  /** For medians/averages: new homes are listed ex-VAT, this adds it back. Display `price`. */
  price_incl_vat?: number;
  not_full_market_price: boolean;
  vat_exclusive: boolean;
  description: string | null;
  size_description: string | null;
  latitude: number | null;
  longitude: number | null;
  bedrooms: number | null;
  property_type: string | null;
  distance_m?: number;
  /** One of the two sales within 200m of the search point, listed first whatever the sort. */
  nearest?: boolean;
}

export interface SearchResponse {
  center: { lat: number; lon: number };
  radius_km: number;
  requested_radius_km?: number;
  county_filter_removed?: boolean;
  count: number;
  results: Property[];
}

export interface TrendPoint {
  year: number;
  count: number;
  median_price: number;
  avg_price: number;
  min_price: number;
  max_price: number;
}

export interface SearchParams {
  q: string;
  radius_km: number;
  min_year?: number;
  county?: string;
  limit?: number;
  sort?: SearchSort;
  /** Lead with the two sales within 200m (home search results only). */
  nearest?: boolean;
}

// "date" = most recent first, "price" = highest price first, "distance" = nearest first
export type SearchSort = "date" | "price" | "distance";

export interface AreaSummary {
  name: string;
  slug: string;
  center: { lat: number; lon: number };
  radius_km: number;
  total_count: number;
  median_price: number | null;
  avg_price: number | null;
  min_year: number | null;
  max_year: number | null;
  recent: Property[];
  trends: TrendPoint[];
  cso?: CsoSlice;   // added by areaLoader
  census?: CensusHomes;   // Census 2022 age of homes / heating, added by areaLoader
  county_trends?: TrendPoint[];                       // parent county, added by areaLoader
  nearby?: { slug: string; name: string; km: number }[]; // closest area pages, added by areaLoader
}

export interface CountySummary {
  county: string;
  total_count: number;
  median_price: number | null;
  avg_price: number | null;
  trends: TrendPoint[];
  recent: Property[];
  cso?: CsoSlice;   // added by countyLoader
  census?: CensusHomes;   // added by countyLoader
}

export interface EircodeStats {
  total_count: number;
  median_price: number | null;
  avg_price: number | null;
  earliest_sale: string | null;
  latest_sale: string | null;
}

export interface EircodeResponse {
  code: string;
  match_type: "full_eircode" | "routing_key";
  stats: EircodeStats;
  count: number;
  results: Omit<Property, "distance_m">[];
}

export interface EircodePageData {
  eircode: EircodeResponse;
  trends: TrendPoint[];
  cso?: CsoSlice;   // added by eircodeLoader
  census?: CensusHomes;   // added by eircodeLoader
}

// Valuation types
export interface ValuationRequest {
  address: string;
  eircode?: string;
  county?: string;
  valuation_date?: string;
  bedrooms?: number;
  ber_rating?: string;
}

export interface ComparableProperty {
  id: number;
  address: string;
  price: number;
  adjusted_price: number;
  sale_date: string;
  distance_m: number;
  weight: number;
  bedrooms?: number | null;
  property_type?: string | null;
  temporal_adjustment_factor?: number;
  recency_score?: number;
}

export interface ConfidenceInterval {
  lower: number;
  upper: number;
  width_pct: number;
}

export interface ValidationWarning {
  level: "info" | "warning" | "error";
  message: string;
  code?: string;
}

export interface ValidationResult {
  is_valid: boolean;
  confidence_level: "high" | "medium" | "low";
  quality_score: number;
  warnings: ValidationWarning[];
  n_comparables: number;
  avg_distance_km: number;
  price_dispersion_cv?: number;
}

export interface ValuationStatistics {
  mean_price: number;
  median_price: number;
  std_dev: number;
  coefficient_of_variation: number;
  min_price: number;
  max_price: number;
}

export interface NearbyAmenity {
  kind: string;        // rail | luas | primary_school | secondary_school
  label: string;       // e.g. "DART / rail"
  name: string;        // e.g. "DART Sandymount"
  category?: string;   // e.g. "Luas Station (Green Line)"
  distance_m: number;
}

export interface ValuationResponse {
  estimate: number;
  confidence_interval: ConfidenceInterval;
  validation: ValidationResult;
  comparables: ComparableProperty[];
  statistics: ValuationStatistics;
  nearby_amenities?: NearbyAmenity[] | null;
  metadata: {
    geocoded_location: {
      latitude: number;
      longitude: number;
      confidence: number;
      method: string;
      address_matched?: string;
    };
    valuation_date: string;
    algorithm_version: string;
    processing_time_ms: number;
  };
}

export interface StreetTransaction {
  date: string;            // YYYY-MM-DD
  address: string;
  price: number;
  bedrooms: number | null;
  propertyType: string | null;
  eircode: string | null;
}

export interface StreetData {
  slug: string;
  stats: {
    count: number;
    median: number;
    avg: number;
    min: number;
    max: number;
    firstYear: number | null;
    lastYear: number | null;
  };
  trends: TrendPoint[];         // reuses existing TrendPoint (year, count, median_price, avg_price, min_price, max_price)
  transactions: StreetTransaction[];
  totalTransactions: number;
}

// Development landing pages (/development/:slug); generated by
// scripts/generate_development_data.py.
export interface DevelopmentTransaction {
  date: string;            // YYYY-MM-DD
  address: string;
  price: number;
  bedrooms: number | null;
  propertyType: string | null;
  newHome: boolean;
}

export interface DevelopmentBreakdownRow {
  count: number;
  median: number;
  avg: number;
}

export interface DevelopmentData {
  slug: string;
  stats: {
    count: number;
    median: number;
    avg: number;
    min: number;
    max: number;
    firstYear: number | null;
    lastYear: number | null;
    recentMedian: number | null;  // last two years; null under 5 sales
    recentCount: number;
  };
  trends: TrendPoint[];
  bedrooms: (DevelopmentBreakdownRow & { bedrooms: number })[];
  types: (DevelopmentBreakdownRow & { type: string })[];
  development: {
    firstSaleYear: number | null;
    newHomeSales: number;
    resales: number;
    bedroomsKnown: number;
  };
  bulkSales: DevelopmentTransaction[];
  amenities: {
    transport: { name: string; mode: string; distance_m: number }[];
    schools: { name: string; level: string; distance_m: number }[];
  };
  transactions: DevelopmentTransaction[];
  totalTransactions: number;
}

// Official CSO figures shown next to ours (frontend/src/data/cso.json, from
// scripts/generate_cso_data.py). Rolling figures cover the 12 months to
// `latest_month`; medians include VAT on new homes, as ours do.
export interface CsoRollingFigures {
  median_12m: number | null;
  median_12m_prev: number | null;
  existing_12m: number | null;
  new_12m: number | null;
  volume_12m: number | null;
}

export interface CsoRegion extends CsoRollingFigures {
  name: string;
  house: { median: number | null; volume: number | null };
  apartment: { median: number | null; volume: number | null };
}

export interface CsoRoutingKey extends CsoRollingFigures {
  key: string;
  name: string;
}

export interface CsoSlice {
  latest_month: string;    // e.g. "August 2026"
  rppi_month: string;
  annual_year: string;     // year of the house/apartment split
  source_url: string;
  rppi?: { label: string; change_12m: number | null }[];
  regions?: CsoRegion[];
  routing_keys?: CsoRoutingKey[];
}

// Census 2022 age-of-homes and heating mix for a page's area (frontend/src/data/census.json,
// scripts/generate_census_data.py). Percentages of occupied households.
export interface CensusShare { label: string; pct: number }
export interface CensusFigures { homes: number; small_areas: number; built: CensusShare[]; heat: CensusShare[] }
export interface CensusHomes { place: CensusFigures; national: CensusFigures; source: string; source_url: string }
