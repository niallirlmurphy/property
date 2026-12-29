import type { CensusHomes as CensusData, CensusShare } from "../types";

// Census 2022 age of homes and heating fuel for an area / Eircode / county page, against
// Ireland as a whole. Data is baked at build time by the route loaders (data/census.json).

interface Props {
  census: CensusData;
  place: string;        // e.g. "Navan", "D02", "County Cork"
  scope: string;        // which homes, e.g. "within 3 km of Navan"
}

const top = (xs: CensusShare[]) => xs.reduce((a, b) => (b.pct > a.pct ? b : a));
const pct = (v: number) => `${Math.round(v)}%`;
const lower = (s: string) => s.charAt(0).toLowerCase() + s.slice(1);

function ShareTable({ caption, rows, national, place }: {
  caption: string; rows: CensusShare[]; national: CensusShare[]; place: string;
}) {
  return (
    <div style={{ overflowX: "auto" }}>
      <table className="sales-table">
        <caption style={{ textAlign: "left", fontWeight: 600, padding: "0.4rem 0" }}>{caption}</caption>
        <thead>
          <tr><th></th><th>{place}</th><th>Ireland</th></tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={r.label}>
              <td>{r.label}</td>
              <td>{pct(r.pct)}</td>
              <td>{pct(national[i]?.pct ?? 0)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function CensusHomes({ census, place, scope }: Props) {
  const { place: here, national } = census;
  const era = top(here.built);
  const fuel = top(here.heat);
  const newer = here.built.slice(-2).reduce((n, r) => n + r.pct, 0);      // 2001 or later
  const newerIe = national.built.slice(-2).reduce((n, r) => n + r.pct, 0);
  const fuelIe = national.heat.find(r => r.label === fuel.label)?.pct ?? 0;

  return (
    <section className="content-section">
      <h2>Age of Homes and Heating in {place}</h2>
      <p>
        The most common build period for homes {scope} is <strong>{lower(era.label)}</strong> ({pct(era.pct)}).{" "}
        {pct(newer)} were built in 2001 or later, against {pct(newerIe)} across Ireland.{" "}
        {fuel.label === "Other or none"
          ? "Most homes have another form of heating or none."
          : <>The main heating fuel is <strong>{lower(fuel.label)}</strong> ({pct(fuel.pct)} of homes; {pct(fuelIe)} nationally).</>}
      </p>
      <ShareTable caption="Year built" rows={here.built} national={national.built} place={place} />
      <ShareTable caption="Central heating fuel" rows={here.heat} national={national.heat} place={place} />
      <p className="table-note">
        Census 2022, {here.homes.toLocaleString("en-IE")} occupied homes in {here.small_areas.toLocaleString("en-IE")} Census
        small areas {scope}; homes that didn't state a year or fuel are left out. Source:{" "}
        <a href={census.source_url} target="_blank" rel="noopener noreferrer">Central Statistics Office</a>,
        Census 2022 Small Area Population Statistics; small area boundaries: Tailte Éireann. Licensed under CC BY 4.0.
      </p>
    </section>
  );
}
