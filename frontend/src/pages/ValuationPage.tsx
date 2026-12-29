import { useState, useEffect } from "react";
import { Link, useSearchParams } from "react-router-dom";
import Footer from "../components/Footer";
import SiteHeader from "../components/SiteHeader";
import { usePageMeta } from "../hooks/usePageMeta";
import { estimatePropertyValue } from "../api";
import { track } from "../analytics";
import type { ValuationResponse } from "../types";

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------

function euro(n: number, decimals = 0) {
  return "€" + n.toLocaleString("en-IE", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function formatDate(dateStr: string): string {
  const date = new Date(dateStr);
  return date.toLocaleDateString("en-IE", { year: "numeric", month: "short", day: "numeric" });
}

function formatDistance(meters: number): string {
  if (meters < 1000) return `${Math.round(meters)}m`;
  return `${(meters / 1000).toFixed(2)}km`;
}

// Icon per amenity slot for the "Nearby Transport & Schools" card.
const AMENITY_ICON: Record<string, string> = {
  rail: "🚆",
  luas: "🚋",
  primary_school: "🏫",
  secondary_school: "🎓",
  tertiary: "🏛️",
};

// ---------------------------------------------------------------------------
// Sub-components
// ---------------------------------------------------------------------------

function ConfidenceBadge({ level }: { level: "high" | "medium" | "low" }) {
  const colors = {
    high: "val-badge-high",
    medium: "val-badge-medium",
    low: "val-badge-low",
  };
  return (
    <span className={`val-badge ${colors[level]}`}>
      {level === "high" && "High Confidence"}
      {level === "medium" && "Medium Confidence"}
      {level === "low" && "Low Confidence"}
    </span>
  );
}

// The four points explaining how the valuation is produced. Shared between the
// left-column info box (shown once a query has been made) and the right-pane
// hero (shown in the initial empty state, to make use of the results space).
const HOW_IT_WORKS_STEPS = [
  "We find similar properties sold nearby",
  "Prices are adjusted for time differences",
  "Weighted average based on distance & recency",
  "Confidence level reflects data quality",
];

// Compact version for the left sidebar after a valuation is requested.
function HowItWorksBox() {
  return (
    <div className="val-info-box">
      <h3>How it works</h3>
      <ul>
        {HOW_IT_WORKS_STEPS.map((step, i) => (
          <li key={i}>{step}</li>
        ))}
      </ul>
    </div>
  );
}

// Roomier version that fills the empty right pane before a query is made.
function HowItWorksHero() {
  return (
    <div className="val-empty-hero">
      <div className="val-empty-icon" aria-hidden="true">🏠</div>
      <h2>How your valuation is calculated</h2>
      <p className="val-empty-lead">
        Enter your property details on the left to get a free estimate based on
        real Property Price Register sales.
      </p>
      <ol className="val-how-steps">
        {HOW_IT_WORKS_STEPS.map((step, i) => (
          <li key={i}>
            <span className="val-how-step-num">{i + 1}</span>
            <span>{step}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function WarningBox({ warnings }: { warnings: Array<{ level: string; message: string }> }) {
  if (!warnings.length) return null;

  return (
    <div className="val-warnings">
      {warnings.map((w, i) => (
        <div key={i} className={`val-warning val-warning--${w.level}`}>
          <span className="val-warning-icon">
            {w.level === "error" && "⚠️"}
            {w.level === "warning" && "⚠"}
            {w.level === "info" && "ℹ"}
          </span>
          <span>{w.message}</span>
        </div>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function ValuationPage() {
  const meta = usePageMeta(
    "Property Valuation - Estimate Irish Property Values",
    "Get a free property valuation estimate based on real Property Price Register sales data. Compare your property to similar sales in your area.",
  );

  const [address, setAddress] = useState("");
  const [eircode, setEircode] = useState("");
  const [county, setCounty] = useState("Dublin");
  const [bedrooms, setBedrooms] = useState("");
  const [berRating, setBerRating] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ValuationResponse | null>(null);
  const [buildVersion, setBuildVersion] = useState<string>("unknown");
  const [searchParams] = useSearchParams();

  // Prefill from ?address=&county= (links from searches with no sale at that address);
  // with &run=1 the valuation starts straight away ("Run valuation report for ...").
  // In an effect, not initial state, so the prerendered HTML and hydration agree.
  useEffect(() => {
    const a = searchParams.get("address");
    const c = searchParams.get("county");
    if (a) setAddress(a);
    if (c) setCounty(c);
    if (a?.trim() && searchParams.get("run") === "1") runValuation(a.trim(), c || "Dublin", "", "", "");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams]);

  // Fetch build version on mount
  useEffect(() => {
    fetch('/version.json')
      .then(res => res.json())
      .then(data => setBuildVersion(data.build))
      .catch(() => setBuildVersion('dev'));
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();

    if (!address.trim()) {
      setError("Please enter a property address");
      return;
    }
    await runValuation(address.trim(), county || "Dublin", eircode.trim(), bedrooms, berRating);
  };

  async function runValuation(addr: string, cty: string, eir: string, beds: string, ber: string) {
    setLoading(true);
    setError(null);
    setResult(null);
    track("valuation_start", { with_eircode: !!eir, with_bedrooms: !!beds, with_ber: !!ber });

    try {
      const response = await estimatePropertyValue({
        address: addr,
        eircode: eir || undefined,
        county: cty,
        bedrooms: beds ? parseInt(beds) : undefined,
        ber_rating: ber || undefined,
      });
      setResult(response);
      track("valuation_complete", { comparables: response.comparables.length, located_by: response.metadata.geocoded_location.method });
    } catch (err) {
      track("valuation_failed");
      setError(err instanceof Error ? err.message : "Valuation failed. Please try again.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="val-page">
      {meta}
      <SiteHeader />
      <div className="page-title-band">
        <div className="page-title-band-in"><h1>Property Valuation</h1></div>
      </div>

      <div className="val-layout">
        {/* ── Input Form ── */}
        <aside className="val-inputs">
          <h2>Property Details</h2>

          <form onSubmit={handleSubmit}>
            <div className="val-field">
              <label htmlFor="address">Property Address *</label>
              <input
                id="address"
                type="text"
                placeholder="e.g., 26 Slane Road, Crumlin, Dublin 12"
                value={address}
                onChange={e => setAddress(e.target.value)}
                className="val-input"
                disabled={loading}
              />
            </div>

            <div className="val-field">
              <label htmlFor="county">County</label>
              <select
                id="county"
                value={county}
                onChange={e => setCounty(e.target.value)}
                className="val-input"
                disabled={loading}
              >
                <option value="Dublin">Dublin</option>
                <option value="Cork">Cork</option>
                <option value="Galway">Galway</option>
                <option value="Limerick">Limerick</option>
                <option value="Waterford">Waterford</option>
                <option value="Carlow">Carlow</option>
                <option value="Cavan">Cavan</option>
                <option value="Clare">Clare</option>
                <option value="Donegal">Donegal</option>
                <option value="Kerry">Kerry</option>
                <option value="Kildare">Kildare</option>
                <option value="Kilkenny">Kilkenny</option>
                <option value="Laois">Laois</option>
                <option value="Leitrim">Leitrim</option>
                <option value="Longford">Longford</option>
                <option value="Louth">Louth</option>
                <option value="Mayo">Mayo</option>
                <option value="Meath">Meath</option>
                <option value="Monaghan">Monaghan</option>
                <option value="Offaly">Offaly</option>
                <option value="Roscommon">Roscommon</option>
                <option value="Sligo">Sligo</option>
                <option value="Tipperary">Tipperary</option>
                <option value="Wexford">Wexford</option>
                <option value="Westmeath">Westmeath</option>
                <option value="Wicklow">Wicklow</option>
              </select>
              <p className="val-field-hint">
                Defaults to Dublin, helps with geocoding
              </p>
            </div>

            <div className="val-field">
              <label htmlFor="eircode">Eircode (Optional)</label>
              <input
                id="eircode"
                type="text"
                placeholder="e.g., D12X567"
                value={eircode}
                onChange={e => setEircode(e.target.value.toUpperCase())}
                className="val-input"
                maxLength={8}
                disabled={loading}
              />
              <p className="val-field-hint">
                Improves accuracy &amp; helps enrich our database
              </p>
            </div>

            <div className="val-field">
              <label htmlFor="bedrooms">Number of Bedrooms (Optional)</label>
              <select
                id="bedrooms"
                value={bedrooms}
                onChange={e => setBedrooms(e.target.value)}
                className="val-input"
                disabled={loading}
              >
                <option value="">Not specified</option>
                <option value="1">1 bedroom</option>
                <option value="2">2 bedrooms</option>
                <option value="3">3 bedrooms</option>
                <option value="4">4 bedrooms</option>
                <option value="5">5 bedrooms</option>
                <option value="6">6+ bedrooms</option>
              </select>
              <p className="val-field-hint">
                Helps find better comparables
              </p>
            </div>

            <div className="val-field">
              <label htmlFor="ber">BER Rating (Optional)</label>
              <select
                id="ber"
                value={berRating}
                onChange={e => setBerRating(e.target.value)}
                className="val-input"
                disabled={loading}
              >
                <option value="">Not specified</option>
                <option value="A1">A1 (Best)</option>
                <option value="A2">A2</option>
                <option value="A3">A3</option>
                <option value="B1">B1</option>
                <option value="B2">B2</option>
                <option value="B3">B3</option>
                <option value="C1">C1</option>
                <option value="C2">C2</option>
                <option value="C3">C3</option>
                <option value="D1">D1</option>
                <option value="D2">D2</option>
                <option value="E1">E1</option>
                <option value="E2">E2</option>
                <option value="F">F</option>
                <option value="G">G (Worst)</option>
              </select>
              <p className="val-field-hint">
                Energy efficiency rating
              </p>
            </div>

            <button
              type="submit"
              className="val-submit"
              disabled={loading || !address.trim()}
            >
              {loading ? "Calculating..." : "Get Valuation"}
            </button>
          </form>

          {/* "How it works" lives here once a valuation has been requested.
              Before then it occupies the empty results pane on the right. */}
          {(loading || error || result) && <HowItWorksBox />}
        </aside>

        {/* ── Results ── */}
        <main className="val-output">
          {error && (
            <div className="val-error">
              <span className="val-error-icon">⚠️</span>
              <div>
                <strong>Valuation Failed</strong>
                <p style={{ whiteSpace: 'pre-wrap' }}>{error}</p>
                <details style={{ marginTop: '1rem', fontSize: '0.9rem' }}>
                  <summary style={{ cursor: 'pointer', color: '#666' }}>Debug Information</summary>
                  <div style={{ marginTop: '0.5rem', padding: '0.5rem', background: '#f5f5f5', borderRadius: '4px', fontFamily: 'monospace', fontSize: '0.85rem' }}>
                    <div>Address: {address}</div>
                    {eircode && <div>Eircode: {eircode}</div>}
                    {bedrooms && <div>Bedrooms: {bedrooms}</div>}
                    {berRating && <div>BER: {berRating}</div>}
                    <div>Timestamp: {new Date().toLocaleString('en-IE', {
                      year: 'numeric',
                      month: 'short',
                      day: 'numeric',
                      hour: '2-digit',
                      minute: '2-digit',
                      second: '2-digit'
                    })}</div>
                    <div>Build: {buildVersion}</div>
                    <div>API URL: {import.meta.env.VITE_API_URL || '/api (default)'}</div>
                  </div>
                </details>
                <p className="val-error-meta" style={{ marginTop: '1rem' }}>
                  <small>
                    Need help? Check the browser console (F12) for more details.
                  </small>
                </p>
              </div>
            </div>
          )}

          {loading && (
            <div className="val-loading">
              <div className="val-spinner"></div>
              <p>Analyzing comparable sales...</p>
            </div>
          )}

          {result && (
            <div className="val-results">
              {/* Estimate Card */}
              <div className="val-estimate-card">
                <div className="val-estimate-header">
                  <h2>Estimated Value</h2>
                  <ConfidenceBadge level={result.validation.confidence_level} />
                </div>

                <div className="val-estimate-value">
                  {euro(result.estimate)}
                </div>

                <div className="val-estimate-range">
                  <span>Range: {euro(result.confidence_interval.lower)} - {euro(result.confidence_interval.upper)}</span>
                  <span className="val-estimate-range-pct">±{result.confidence_interval.width_pct.toFixed(1)}%</span>
                </div>

                <div className="val-estimate-meta">
                  <div className="val-meta-item">
                    <span className="val-meta-label">Comparables</span>
                    <span className="val-meta-value">{result.validation.n_comparables}</span>
                  </div>
                  <div className="val-meta-item">
                    <span className="val-meta-label">Avg Distance</span>
                    <span className="val-meta-value">{result.validation.avg_distance_km.toFixed(2)}km</span>
                  </div>
                  <div className="val-meta-item">
                    <span className="val-meta-label">Quality Score</span>
                    <span className="val-meta-value">{(result.validation.quality_score * 100).toFixed(0)}/100</span>
                  </div>
                </div>
              </div>

              {/* Warnings */}
              <WarningBox warnings={result.validation.warnings} />

              {/* Statistics */}
              <div className="val-stats-card">
                <h3>Price Statistics</h3>
                <div className="val-stats-grid">
                  <div className="val-stat">
                    <span className="val-stat-label">Mean Price</span>
                    <span className="val-stat-value">{euro(result.statistics.mean_price)}</span>
                  </div>
                  <div className="val-stat">
                    <span className="val-stat-label">Median Price</span>
                    <span className="val-stat-value">{euro(result.statistics.median_price)}</span>
                  </div>
                  <div className="val-stat">
                    <span className="val-stat-label">Price Range</span>
                    <span className="val-stat-value">
                      {euro(result.statistics.min_price)} - {euro(result.statistics.max_price)}
                    </span>
                  </div>
                  <div className="val-stat">
                    <span className="val-stat-label">Std Deviation</span>
                    <span className="val-stat-value">{euro(result.statistics.std_dev)}</span>
                  </div>
                </div>
              </div>

              {/* Comparables Table */}
              <div className="val-comparables-card">
                <h3>Comparable Sales ({result.comparables.length})</h3>
                <div className="val-table-wrap">
                  <table className="val-table">
                    <thead>
                      <tr>
                        <th>Address</th>
                        <th>Sale Date</th>
                        <th>Bedrooms</th>
                        <th>Original Price</th>
                        <th>Adjusted Price</th>
                        <th>Distance</th>
                        <th>Weight</th>
                      </tr>
                    </thead>
                    <tbody>
                      {result.comparables.map(comp => (
                        <tr key={comp.id}>
                          <td className="val-td-address">{comp.address}</td>
                          <td>{formatDate(comp.sale_date)}</td>
                          <td>{comp.bedrooms ?? '—'}</td>
                          <td>{euro(comp.price)}</td>
                          <td className="val-td-adjusted">{euro(comp.adjusted_price)}</td>
                          <td>{formatDistance(comp.distance_m)}</td>
                          <td>{(comp.weight * 100).toFixed(1)}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              {/* Nearby amenities (Dublin only) */}
              {result.nearby_amenities && result.nearby_amenities.length > 0 && (
                <div className="val-comparables-card val-amenities-card">
                  <h3>Nearby Transport & Schools</h3>
                  <p className="val-amenities-intro">
                    The closest key transport links and schools to this property.
                  </p>
                  <div className="val-amenities-grid">
                    {result.nearby_amenities.map(a => (
                      <div className="val-amenity" key={a.kind}>
                        <span className="val-amenity-icon" aria-hidden="true">
                          {AMENITY_ICON[a.kind] ?? "📍"}
                        </span>
                        <div className="val-amenity-body">
                          <span className="val-amenity-label">{a.label}</span>
                          <span className="val-amenity-name">{a.name}</span>
                          {a.category && <span className="val-amenity-cat">{a.category}</span>}
                        </div>
                        <span className="val-amenity-dist">{formatDistance(a.distance_m)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Metadata */}
              <div className="val-metadata">
                <p className="val-metadata-line">
                  <strong>Geocoded location:</strong> {result.metadata.geocoded_location.method}
                  {result.metadata.geocoded_location.address_matched &&
                    ` (${result.metadata.geocoded_location.address_matched})`}
                </p>
                <p className="val-metadata-line">
                  <strong>Valuation date:</strong> {formatDate(result.metadata.valuation_date)}
                </p>
                <p className="val-metadata-line">
                  <strong>Processing time:</strong> {(result.metadata.processing_time_ms / 1000).toFixed(2)}s
                </p>
              </div>
            </div>
          )}

          {!loading && !error && !result && <HowItWorksHero />}
        </main>
      </div>

      {/* Footer with description and disclaimer */}
      <div className="val-footer">
        <p className="val-footer-intro">
          Get a free property valuation estimate based on comparable sales in the Property Price Register.
        </p>
        <div className="val-disclaimer">
          <h4>Important Notice</h4>
          <p>
            This valuation is a <strong>statistical estimate</strong> based on comparable sales in the Property Price Register.
            It should not be used as a formal property valuation for financial, legal, or tax purposes.
            Actual market value depends on property condition, specific features, market conditions, and other factors not captured in this analysis.
          </p>
          <p>
            For official valuations, consult a qualified property valuer or estate agent.
          </p>
        </div>
      </div>

      <Footer />
    </div>
  );
}
