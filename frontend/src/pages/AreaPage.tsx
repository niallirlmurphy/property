import { useEffect, useState } from "react";
import { useParams, useLoaderData, Link } from "react-router-dom";
import { fetchAreaSummary } from "../api";
import TrendsChart from "../components/TrendsChart";
import PageHeader from "../components/PageHeader";
import Footer from "../components/Footer";
import type { AreaSummary } from "../types";
import { areaFromSlug, areaSearchQuery, countyForArea, countyFromSlug, nearbyAreas } from "../areas";
import { streetsInLocalities } from "../streets";
import ValuationCta from "../components/ValuationCta";
import { usePageMeta } from "../hooks/usePageMeta";
import { latestYearMedian, shortEuro } from "../seoFigures";
import Breadcrumbs from "../components/Breadcrumbs";
import MapSearchThumb from "../components/MapSearchThumb";
import { developmentsForArea } from "../developments";
import { greenwaysForArea } from "../greenways";
import { Bike } from "lucide-react";
import CsoFigures from "../components/CsoFigures";
import CensusHomes from "../components/CensusHomes";
import { AreaFaq, AreaYearTable, areaFacts } from "../components/AreaInsights";

function formatPrice(n: number | null) {
  if (n == null) return "—";
  return "€" + Math.round(n).toLocaleString("en-IE");
}

export default function AreaPage() {
  const { slug } = useParams<{ slug: string }>();
  const config = areaFromSlug(slug ?? "");
  const parentCountySlug = countyForArea(config?.slug ?? "");
  const parentCountyName = parentCountySlug ? countyFromSlug(parentCountySlug) : undefined;
  const baked = (useLoaderData() as AreaSummary | null) ?? undefined;
  const [fetched, setFetched] = useState<AreaSummary | null>(null);
  const data = baked ?? fetched;
  const [loading, setLoading] = useState(!baked);
  const [error, setError] = useState<string | null>(null);
  const [showTrends, setShowTrends] = useState(true);

  useEffect(() => {
    if (!config || baked) return;   // baked data is already rendered; no fetch needed
    setLoading(true);
    fetchAreaSummary(config.slug, areaSearchQuery(config), config.radius_km)
      .then(setFetched)
      .catch(e => setError(e.message))
      .finally(() => setLoading(false));
  }, [slug]);

  if (!config) return (
    <>
      <PageHeader title="Area not found" />
      <div className="content-page"><h1>Area not found</h1></div>
    </>
  );

  const crumbs = [
    { name: "Area Guides", url: "/areaguides" },
    ...(parentCountySlug && parentCountyName
      ? [{ name: `County ${parentCountyName}`, url: `/county/${parentCountySlug}` }]
      : []),
    { name: config.name, url: `/area/${config.slug}` },
  ];

  // SEO meta: the latest full-enough year's median from the baked trends.
  const recentYear = latestYearMedian(data?.trends);
  const meta = usePageMeta(
    recentYear
      ? `${config.name} House Prices ${recentYear.year}: ${shortEuro(recentYear.median)} Median`
      : `${config.name} House Prices & Sold Prices`,
    (recentYear
      ? `Median ${shortEuro(recentYear.median)} from ${recentYear.count.toLocaleString("en-IE")} sales in ${recentYear.year}. `
      : "")
      + `Every sale in ${config.name}, ${config.description}, on a map, with recent sold prices and trends from the Property Price Register. Free.`,
    crumbs,
  );

  const latestTrend = data?.trends[data.trends.length - 1];
  const areaStreets = streetsInLocalities([config.name, ...config.match], config.county);
  const nearby = data?.nearby ?? nearbyAreas(config).map(a => ({ slug: a.slug, name: a.name, km: null as number | null }));
  const facts = data
    ? areaFacts({
        name: config.name, radiusKm: config.radius_km, trends: data.trends, maxYear: data.max_year,
        countyName: parentCountyName, countyTrends: data.county_trends,
      })
    : null;

  return (
    <>
      {meta}
      <PageHeader title={`Property Prices in ${config.name}`} titleAsHeading={false} />
      <div className="content-page">
      <Breadcrumbs items={crumbs} />
      <h1>Property Prices in {config.name}</h1>

      {config.image && (
        <img
          className="area-hero"
          src={config.image}
          alt={config.imageAlt ?? config.name}
          width={2000}
          height={1500}
          loading="lazy"
          style={config.imageMaxHeight ? { maxHeight: config.imageMaxHeight } : undefined}
        />
      )}

      <p className="content-intro">
        {config.name} is {config.description}. This page shows residential property
        sale prices from Ireland's Property Price Register, updated regularly.
      </p>

      {config.info && (
        <p className="area-info">{config.info}</p>
      )}

      {loading && <div className="content-loading">Loading data…</div>}
      {error && <div className="error-msg">{error}</div>}

      {data && (
        <>
          <div className="stats-grid">
            <div className="stat-card">
              <span>Median price ({latestTrend?.year ?? "latest"})</span>
              <strong>{formatPrice(latestTrend?.median_price ?? null)}</strong>
            </div>
            <div className="stat-card">
              <span>Average price ({latestTrend?.year ?? "latest"})</span>
              <strong>{formatPrice(latestTrend?.avg_price ?? null)}</strong>
            </div>
            <div className="stat-card">
              <span>Sales since {facts?.firstYear ?? data.min_year}</span>
              <strong>{(facts?.total ?? data.trends.reduce((n, t) => n + t.count, 0)).toLocaleString("en-IE")}</strong>
            </div>
            <div className="stat-card">
              <span>Data from</span>
              <strong>{data.min_year} – {data.max_year}</strong>
            </div>
          </div>

          {facts && <p className="content-intro">{facts.summary}</p>}

          {data.trends.length > 0 && (
            <section className="content-section">
              <h2>Price Trends in {config.name}</h2>
              <p>Median and average sale prices by year within {config.radius_km} km of {config.name}.</p>
              <div style={{ position: "relative", minHeight: 240 }}>
                <TrendsChart data={data.trends} onClose={() => setShowTrends(false)} inline />
              </div>
              <AreaYearTable name={config.name} trends={data.trends} />
            </section>
          )}

          {greenwaysForArea(config.slug).length > 0 && <ValuationCta place={config.name} />}

          {data.cso && <CsoFigures cso={data.cso} place={config.name} areaNote />}

          {data.census && <CensusHomes census={data.census} place={config.name} scope={`within ${config.radius_km} km of ${config.name}`} />}

          {config.image2 && (
            <img
              className="area-hero"
              src={config.image2}
              alt={config.imageAlt2 ?? config.name}
              width={2000}
              height={1500}
              loading="lazy"
            />
          )}

          {data.recent.length > 0 && (
            <section className="content-section">
              <h2>Recent Sales in {config.name}</h2>
              <table className="sales-table">
                <thead>
                  <tr><th>Address</th><th>Date</th><th>Price</th></tr>
                </thead>
                <tbody>
                  {data.recent.map(p => (
                    <tr key={p.id}>
                      <td>{p.address}</td>
                      <td>{p.sale_date.slice(0, 10)}</td>
                      <td>{formatPrice(p.price)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}

          {developmentsForArea(config.slug).length > 0 && (
            <section className="content-section">
              <h2>Developments near {config.name}</h2>
              <ul>
                {developmentsForArea(config.slug).map(d => (
                  <li key={d.slug}>
                    <Link to={`/development/${d.slug}`}>{d.name}, {d.area}</Link>: sold prices, schools and transport
                  </li>
                ))}
              </ul>
            </section>
          )}

          {greenwaysForArea(config.slug).length > 0 ? (
            greenwaysForArea(config.slug).map(g => (
              <aside key={g.path} className="greenway-cta" aria-label={g.name}>
                <div className="greenway-cta-icon" aria-hidden="true"><Bike size={28} /></div>
                <div className="greenway-cta-text">
                  <h2>{g.name}</h2>
                  <p>{g.blurb}.</p>
                </div>
                <Link to={g.path} className="greenway-cta-button" data-track="greenway_cta">Explore the greenway →</Link>
              </aside>
            ))
          ) : (
            <ValuationCta place={config.name} />
          )}

          {areaStreets.length > 0 && (
            <section className="content-section">
              <h2>Streets in {config.name}</h2>
              <div className="postcode-link-grid">
                {areaStreets.map(s => (
                  <Link key={s.slug} to={`/street/${s.slug}`} className="postcode-link">{s.name}</Link>
                ))}
              </div>
            </section>
          )}

          {nearby.length > 0 && (
            <section className="content-section">
              <h2>Nearby Areas</h2>
              <div className="postcode-link-grid">
                {nearby.map(a => (
                  <Link key={a.slug} to={`/area/${a.slug}`} className="postcode-link">
                    {a.name}{a.km != null && ` (${Math.round(a.km)} km)`}
                  </Link>
                ))}
              </div>
            </section>
          )}

          {facts && (
            <section className="content-section">
              <h2>{config.name} House Prices: Questions</h2>
              <AreaFaq faq={facts.faq} />
            </section>
          )}

          <section className="content-section">
            <h2>Search {config.name} Properties</h2>
            <p>
              Use the <Link to={`/?q=${encodeURIComponent(areaSearchQuery(config))}&radius_km=${config.radius_km}`}>interactive map</Link> to
              filter by price range, year, and radius.
            </p>
            <MapSearchThumb
              to={`/?q=${encodeURIComponent(areaSearchQuery(config))}&radius_km=${config.radius_km}`}
              label={`Search ${config.name} on the map`}
            />
            <p>
              {parentCountySlug && parentCountyName && (
                <>
                  {config.name} is in{" "}
                  <Link to={`/county/${parentCountySlug}`}>County {parentCountyName}</Link>. {" "}
                </>
              )}
              Browse <Link to="/areaguides">all area guides</Link>.
            </p>
          </section>
        </>
      )}
      <Footer />
    </div>
    </>
  );
}
