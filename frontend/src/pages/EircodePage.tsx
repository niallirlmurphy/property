import { useEffect, useState } from "react";
import { useParams, useLoaderData, Link, Navigate } from "react-router-dom";
import { fetchEircode, fetchTrends } from "../api";
import TrendsChart from "../components/TrendsChart";
import PageHeader from "../components/PageHeader";
import Footer from "../components/Footer";
import type { EircodeResponse, TrendPoint, EircodePageData } from "../types";
import { DUBLIN_EIRCODE_AREAS, areasForRoutingKey, countySlug } from "../areas";
import ValuationCta from "../components/ValuationCta";
import { usePageMeta } from "../hooks/usePageMeta";
import { shortEuro } from "../seoFigures";
import Breadcrumbs from "../components/Breadcrumbs";
import CsoFigures from "../components/CsoFigures";
import CensusHomes from "../components/CensusHomes";

function formatPrice(n: number | null) {
  if (n == null) return "—";
  return "€" + Math.round(n).toLocaleString("en-IE");
}

export default function EircodePage() {
  const { code } = useParams<{ code: string }>();
  const upperCode = code?.toUpperCase() ?? "";
  const friendlyName = DUBLIN_EIRCODE_AREAS[upperCode] ?? upperCode;
  const postcodeAreas = areasForRoutingKey(upperCode);

  const baked = (useLoaderData() as EircodePageData | null) ?? undefined;
  const [fetchedData, setFetchedData] = useState<EircodeResponse | null>(null);
  const [fetchedTrends, setFetchedTrends] = useState<TrendPoint[]>([]);
  const data = baked?.eircode ?? fetchedData;
  const trends = baked?.trends ?? fetchedTrends;
  const [loading, setLoading] = useState(!baked);

  // SEO meta: the CSO 12-month median (shown in the CSO box below) and our sale count.
  const csoKey = baked?.cso?.routing_keys?.find(k => k.key === upperCode);
  const placeName = friendlyName !== upperCode ? friendlyName : csoKey?.name ?? `${upperCode} Eircode area`;
  const median12m = csoKey?.median_12m != null && (csoKey.volume_12m ?? 0) >= 20 ? csoKey.median_12m : null;
  const saleCount = data?.stats.total_count;
  const meta = usePageMeta(
    median12m != null
      ? `${placeName} (${upperCode}) House Prices: ${shortEuro(median12m)} Median`
      : `${placeName} (${upperCode}) House Prices & Sold Prices`,
    [
      median12m != null ? `Median ${shortEuro(median12m)} over the 12 months to ${baked!.cso!.latest_month} (CSO).` : null,
      saleCount ? `See all ${saleCount.toLocaleString("en-IE")} sales in ${placeName} since 2010 on a map, with recent sold prices and trends from the Property Price Register. Free.`
                : `See every sale in ${placeName} on a map, with recent sold prices and trends from the Property Price Register. Free.`,
    ].filter(Boolean).join(" "),
    [
      { name: "Area Guides", url: "/areaguides" },
      { name: "Dublin", url: "/county/dublin" },
      { name: friendlyName, url: `/eircode/${upperCode}` },
    ]
  );
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!upperCode || baked) return;   // baked data already rendered; no fetch
    setLoading(true);
    fetchEircode(upperCode, { limit: 10 })
      .then(eircodeData => {
        setFetchedData(eircodeData);
        const county = eircodeData.results[0]?.county;
        if (county) return fetchTrends(undefined, 5, county).then(setFetchedTrends);
      })
      .catch(e => setError(e.message))
      .finally(() => setLoading(false));
  }, [upperCode]);

  // Lowercase codes (e.g. /eircode/h91) have no Vercel redirect outside Dublin;
  // send them to the uppercase URL so the canonical is always uppercase.
  if (code && code !== upperCode) return <Navigate to={`/eircode/${upperCode}`} replace />;

  return (
    <>
      {meta}
      <PageHeader title={`Property Prices — ${friendlyName}`} titleAsHeading={false} />
      <div className="content-page">
      <Breadcrumbs
        items={[
          { name: "Area Guides", url: "/areaguides" },
          { name: "Dublin", url: "/county/dublin" },
          { name: friendlyName, url: `/eircode/${upperCode}` },
        ]}
      />
      <h1>Property Prices — {friendlyName}</h1>
      <p className="content-intro">
        All residential property sales recorded under Eircode routing key <strong>{upperCode}</strong> in{" "}
        <Link to="/property-price-register" style={{ color: "#10302b", textDecoration: "underline" }}>
          Ireland's Property Price Register
        </Link>, from 2010 to present.
      </p>

      {loading && <div className="content-loading">Loading data…</div>}
      {error && <div className="error-msg">{error}</div>}

      {data && (
        <>
          <div className="stats-grid">
            <div className="stat-card">
              <span>Median price</span>
              <strong>{formatPrice(data.stats.median_price)}</strong>
            </div>
            <div className="stat-card">
              <span>Average price</span>
              <strong>{formatPrice(data.stats.avg_price)}</strong>
            </div>
            <div className="stat-card">
              <span>Total sales</span>
              <strong>{data.stats.total_count.toLocaleString()}</strong>
            </div>
            <div className="stat-card">
              <span>Period</span>
              <strong>
                {data.stats.earliest_sale?.slice(0, 4)} – {data.stats.latest_sale?.slice(0, 4)}
              </strong>
            </div>
          </div>

          {trends.length > 0 && (
            <section className="content-section">
              <h2>
                Price Trends —{" "}
                {data.results[0]?.county ? (
                  <Link to={`/county/${countySlug(data.results[0].county)}`}>
                    {data.results[0].county}
                  </Link>
                ) : (
                  upperCode
                )}
              </h2>
              <p>County-level median and average sale prices by year.</p>
              <div style={{ position: "relative", minHeight: 240 }}>
                <TrendsChart data={trends} onClose={() => {}} inline />
              </div>
            </section>
          )}

          {baked?.cso && <CsoFigures cso={baked.cso} place={friendlyName} />}
          {baked?.census && <CensusHomes census={baked.census} place={friendlyName} scope={`in the ${upperCode} Eircode area`} />}

          {data.results.length > 0 && (
            <section className="content-section">
              <h2>Recent Sales — {upperCode}</h2>
              <table className="sales-table">
                <thead>
                  <tr><th>Address</th><th>Date</th><th>Price</th></tr>
                </thead>
                <tbody>
                  {data.results.map(p => (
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

          <ValuationCta place={friendlyName} />

          {postcodeAreas.length > 0 && (
            <section className="content-section">
              <h2>Areas in {friendlyName}</h2>
              <div className="postcode-link-grid">
                {postcodeAreas.map(a => (
                  <Link key={a.slug} to={`/area/${a.slug}`} className="postcode-link">{a.name}</Link>
                ))}
              </div>
            </section>
          )}

          <section className="content-section">
            <h2>Search by Eircode</h2>
            <p>
              Use the <Link to="/">interactive map</Link> to search by full Eircode,
              filter by price range, and view properties on a map.
            </p>
            <p>Other Dublin postcodes:</p>
            <div className="postcode-link-grid">
              {Object.entries(DUBLIN_EIRCODE_AREAS)
                .filter(([code]) => code !== upperCode)
                .map(([code, label]) => (
                  <Link key={code} to={`/eircode/${code}`} className="postcode-link">
                    <span className="postcode-badge">{code}</span> {label}
                  </Link>
                ))}
            </div>
            <p>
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
