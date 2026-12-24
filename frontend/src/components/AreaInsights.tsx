// Written summary, year-by-year table and FAQ for an area page, all from the baked
// yearly trends (full-market-price sales), so each town's page has text of its own
// that search engines can read (the trends chart is an SVG).
import type { TrendPoint } from "../types";
import { latestYearMedian } from "../seoFigures";

const MIN_SALES = 20;   // fewer sales than this in a year: no median quoted for it

function euro(n: number) {
  return "€" + Math.round(n).toLocaleString("en-IE");
}

function pct(a: number, b: number) {
  return Math.round(((a - b) / b) * 100);
}

function changeWords(p: number) {
  if (p === 0) return "unchanged";
  return p > 0 ? `up ${p}%` : `down ${-p}%`;
}

interface Props {
  name: string;
  radiusKm: number;
  trends: TrendPoint[];
  maxYear: number | null;     // year of the latest sale on record
  countyName?: string;
  countyTrends?: TrendPoint[];
}

export function areaFacts({ name, radiusKm, trends, maxYear, countyName, countyTrends }: Props) {
  const latest = latestYearMedian(trends, MIN_SALES);
  if (!latest) return null;
  const byYear = new Map(trends.map(t => [t.year, t]));
  const usable = (y: number) => {
    const t = byYear.get(y);
    return t && t.count >= MIN_SALES && t.median_price != null ? t : undefined;
  };
  const partial = latest.year === maxYear;
  const when = partial ? `so far in ${latest.year}` : `in ${latest.year}`;
  const prev = usable(latest.year - 1);
  const fiveAgo = usable(latest.year - 5);
  const countyYear = countyTrends?.find(t => t.year === latest.year && t.count >= 50);
  const valid = trends.filter(t => t.count >= MIN_SALES && t.median_price != null);
  const busiest = trends.reduce((a, b) => (b.count > a.count ? b : a), trends[0]);
  const lowest = valid.reduce((a, b) => (b.median_price < a.median_price ? b : a), valid[0]);
  const total = trends.reduce((s, t) => s + t.count, 0);
  const firstYear = trends[0]?.year;
  const avg = byYear.get(latest.year)?.avg_price;

  const yoy = prev ? pct(latest.median, prev.median_price) : null;
  const five = fiveAgo ? pct(latest.median, fiveAgo.median_price) : null;
  const vsCounty = countyYear ? pct(latest.median, countyYear.median_price) : null;

  const s1 = `${partial ? `So far in ${latest.year}` : `In ${latest.year}`}, ${latest.count.toLocaleString("en-IE")} homes sold at full market price within ${radiusKm} km of ${name}, at a median of ${euro(latest.median)}`
    + (prev && yoy != null ? `, ${changeWords(yoy)} on ${prev.year}'s ${euro(prev.median_price)}.` : ".");
  const s2 = countyYear && vsCounty != null && countyName
    ? (Math.abs(vsCounty) <= 2
        ? ` That's about the same as the County ${countyName} median of ${euro(countyYear.median_price)}.`
        : vsCounty >= 50
          ? ` That's ${(latest.median / countyYear.median_price).toFixed(1)} times the County ${countyName} median of ${euro(countyYear.median_price)}.`
          : ` That's ${Math.abs(vsCounty)}% ${vsCounty > 0 ? "above" : "below"} the County ${countyName} median of ${euro(countyYear.median_price)}.`)
    : "";
  const s3 = fiveAgo && five != null
    ? ` Over five years the median has ${five >= 0 ? "risen" : "fallen"} ${Math.abs(five)}%, from ${euro(fiveAgo.median_price)} in ${fiveAgo.year}.`
    : "";
  const s4 = busiest
    ? ` The busiest year on record was ${busiest.year}, with ${busiest.count.toLocaleString("en-IE")} sales`
      + (lowest && lowest.year !== latest.year ? `, and prices bottomed out in ${lowest.year} at a median of ${euro(lowest.median_price)}.` : ".")
    : "";

  const faq = [
    {
      q: `What is the average house price in ${name}?`,
      a: `The median sale price within ${radiusKm} km of ${name} was ${euro(latest.median)} ${when}, from ${latest.count.toLocaleString("en-IE")} sales`
        + (avg ? ` (the average was ${euro(avg)}).` : ".")
        + " The median is the middle price, so a few very expensive sales don't skew it.",
    },
    {
      q: `Are house prices in ${name} going up?`,
      a: (yoy != null && prev ? `The median is ${changeWords(yoy)} on ${prev.year}.` : `There aren't enough sales in ${latest.year - 1} to compare with.`)
        + (five != null && fiveAgo ? ` Over five years it has ${five >= 0 ? "risen" : "fallen"} ${Math.abs(five)}%, from ${euro(fiveAgo.median_price)} in ${fiveAgo.year}.` : "")
        + " Medians move with the mix of homes sold as well as with prices, so compare similar homes before reading much into one year.",
    },
    {
      q: `How many homes have sold in ${name}?`,
      a: `${total.toLocaleString("en-IE")} homes have sold at full market price within ${radiusKm} km of ${name} since ${firstYear}, according to the Property Price Register, including ${latest.count.toLocaleString("en-IE")} ${when}.`,
    },
  ];

  return { summary: s1 + s2 + s3 + s4, faq, total, firstYear };
}

export function AreaYearTable({ name, trends }: { name: string; trends: TrendPoint[] }) {
  const rows = [...trends].reverse().slice(0, 10);
  if (rows.length === 0) return null;
  const byYear = new Map(trends.map(t => [t.year, t]));
  return (
    <table className="sales-table">
      <caption style={{ textAlign: "left", marginBottom: "0.5rem" }}>
        {name}: full-market-price sales by year
      </caption>
      <thead>
        <tr><th>Year</th><th>Sales</th><th>Median price</th><th>Change on year</th></tr>
      </thead>
      <tbody>
        {rows.map(t => {
          const prev = byYear.get(t.year - 1);
          const ok = t.count >= MIN_SALES && prev && prev.count >= MIN_SALES;
          const p = ok ? pct(t.median_price, prev!.median_price) : null;
          return (
            <tr key={t.year}>
              <td>{t.year}</td>
              <td>{t.count.toLocaleString("en-IE")}</td>
              <td>{t.count >= MIN_SALES ? euro(t.median_price) : "too few sales"}</td>
              <td>{p == null ? "—" : `${p > 0 ? "+" : ""}${p}%`}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function AreaFaq({ faq }: { faq: { q: string; a: string }[] }) {
  const json = JSON.stringify({
    "@context": "https://schema.org",
    "@type": "FAQPage",
    mainEntity: faq.map(f => ({
      "@type": "Question",
      name: f.q,
      acceptedAnswer: { "@type": "Answer", text: f.a },
    })),
  }).replace(/</g, "\\u003c");
  return (
    <>
      {faq.map(f => (
        <div key={f.q} style={{ marginBottom: "1rem" }}>
          <h3>{f.q}</h3>
          <p>{f.a}</p>
        </div>
      ))}
      {/* As __html: React would escape quotes in a text child and break the JSON-LD. */}
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: json }} />
    </>
  );
}
