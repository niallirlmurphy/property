import { lazy, Suspense } from "react";
import { Link } from "react-router-dom";
import { ClientOnly } from "vite-react-ssg";
import PageHeader from "../components/PageHeader";
import Footer from "../components/Footer";
import Breadcrumbs from "../components/Breadcrumbs";
import { AreaFaq } from "../components/AreaInsights";
import { usePageMeta } from "../hooks/usePageMeta";
import route from "../data/greenways/navan-kingscourt.json";
import type { GreenwayStop } from "../components/GreenwayMap";

const GreenwayMap = lazy(() => import("../components/GreenwayMap"));

const PATH = "/greenways/navankingscourt";
const GPX = "/greenways/navan-kingscourt-greenway.gpx";
const LINE = route.line as [number, number][];
// 3-point moving average: the 90 m elevation model picks up cuttings and embankments
const RAW_PROFILE = route.profile as [number, number][];
const PROFILE: [number, number][] = RAW_PROFILE.map(([km], i) => {
  const w = RAW_PROFILE.slice(Math.max(0, i - 1), i + 2);
  return [km, Math.round(w.reduce((n, p) => n + p[1], 0) / w.length)];
});
const STOPS = route.stops as GreenwayStop[];
const LENGTH = route.lengthKm;

const SOURCES = {
  dbv: "https://www.discoverboynevalley.ie/plan-your-visit/things-to-do/boyne-valley-lakelands-greenway",
  dbvMap: "https://www.discoverboynevalley.ie/sites/default/files/inline-files/Boyne%20Valley%20to%20Lakelands%20Greenway%20Map%20Oct%2025th%202023%20English.pdf",
  meath: "https://www.meath.ie/council/news/official-opening-of-the-boyne-to-lakelands-greenway-between-nobber-and-kilmainhamwood",
  irishcycle: "https://irishcycle.com/2024/05/13/a-true-delight-opening-of-30km-boyne-valley-to-lakelands-greenway-welcomed/",
  wiki: "https://en.wikipedia.org/wiki/Boyne_Valley_to_Lakelands_Greenway",
};

// Official section distances (Discover Boyne Valley)
const SECTIONS: [string, string, number][] = [
  ["Blackwater Park, Navan", "Gibbstown Station", 3.7],
  ["Gibbstown Station", "Wilkinstown", 4.0],
  ["Wilkinstown", "Castletown (south entrance)", 4.5],
  ["Castletown (north entrance)", "Nobber Station", 4.3],
  ["Nobber Station", "Kilmainhamwood Station", 4.4],
  ["Kilmainhamwood Station", "Kingscourt", 7.1],
];

// Property search for each place in the sections table. Queries checked against /search:
// plain "Castletown" lands on Castleknock, so it uses the full name Castletown Kilpatrick.
const PLACE_SEARCH: Record<string, [string, string]> = {
  "Blackwater Park, Navan": ["Navan", "Meath"],
  "Gibbstown Station": ["Gibbstown", "Meath"],
  "Wilkinstown": ["Wilkinstown", "Meath"],
  "Castletown (south entrance)": ["Castletown Kilpatrick", "Meath"],
  "Castletown (north entrance)": ["Castletown Kilpatrick", "Meath"],
  "Nobber Station": ["Nobber", "Meath"],
  "Kilmainhamwood Station": ["Kilmainhamwood", "Meath"],
  "Kingscourt": ["Kingscourt", "Cavan"],
};

function PlaceLink({ name }: { name: string }) {
  const hit = PLACE_SEARCH[name];
  if (!hit) return <>{name}</>;
  const [q, county] = hit;
  return (
    <Link to={`/?q=${encodeURIComponent(q)}&county=${encodeURIComponent(county)}`}
      title={`Property sales in ${q}`}>{name}</Link>
  );
}

const TIMELINE: [string, string][] = [
  ["5 July 1865", "Navan and Kingscourt Railway authorised by Act of Parliament."],
  ["1 November 1872", "Line opens from Navan as far as Kilmainhamwood."],
  ["1 November 1875", "Line completed to Kingscourt."],
  ["1888", "Taken over by the Midland Great Western Railway."],
  ["1939", "Gypsum siding opens at Kingscourt; gypsum becomes the line's main traffic."],
  ["27 January 1947", "Passenger services end."],
  ["1975", "All traffic except gypsum ends."],
  ["30 October 2001", "Line closes when gypsum moves to road."],
  ["December 2021", "Meath County Council starts building the greenway."],
  ["31 October 2023", "Nobber to Kilmainhamwood section officially opened."],
  ["December 2023", "About 24 km open to the public."],
  ["12 May 2024", "Full route from Navan to Kingscourt officially opened."],
];

const FAQ = [
  { q: "How long is the Navan to Kingscourt Greenway?",
    a: `About 30 km, from Blackwater Park in Navan, Co. Meath, to Kingscourt, Co. Cavan. The main trail measures ${LENGTH} km on OpenStreetMap; the official sections add up to 28 km between their trailheads.` },
  { q: "Is the whole greenway open?",
    a: "Yes. The full route was officially opened on 12 May 2024, after sections opened in stages from late 2023." },
  { q: "Where does the greenway start in Navan?",
    a: "At Blackwater Park, beside the River Blackwater on the north-west side of Navan, a short walk from the town centre." },
  { q: "Where can I park and hire a bike?",
    a: "Park Beo in Wilkinstown, about 8 km from Navan, is the main hub, with parking, accessible toilets, picnic areas, bike hire (including e-bikes), a bike service area and a coffee trailer." },
  { q: "Is the Navan to Kingscourt Greenway hilly?",
    a: "No. It follows the old railway, so slopes are gentle: it climbs from about 50 m above sea level at Navan to about 80 m near Castletown, then drops back below 60 m at Kingscourt." },
  { q: "Is there a GPX file for the Navan to Kingscourt Greenway?",
    a: `Yes. This page has a free GPX download of the ${LENGTH} km main trail, with approximate elevation and the main stops as waypoints, made from OpenStreetMap data.` },
  { q: "What is the surface like?",
    a: "Roughly half asphalt and half compacted stone, according to OpenStreetMap." },
];

// ── Illustrations (plain SVG, so they are in the prerendered HTML) ─────────────

function HeroIllustration() {
  return (
    <svg viewBox="0 0 900 260" role="img" aria-labelledby="gw-hero-title" style={{ width: "100%", height: "auto", display: "block", borderRadius: 8 }}>
      <title id="gw-hero-title">Illustration: a cyclist and a walker on the old railway line, crossing a stone bridge past a disused station in rolling Meath countryside</title>
      <defs>
        <linearGradient id="gw-sky" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#dbeafe" />
          <stop offset="1" stopColor="#f0f9ff" />
        </linearGradient>
      </defs>
      <rect width="900" height="260" fill="url(#gw-sky)" />
      <circle cx="760" cy="60" r="26" fill="#fde68a" />
      {/* hills, back to front */}
      <path d="M0 150 Q120 95 250 135 T520 120 T900 125 V260 H0Z" fill="#a7d3a6" />
      <path d="M0 175 Q160 130 330 165 T640 150 T900 160 V260 H0Z" fill="#7fbf7f" />
      {/* hedgerow trees */}
      {[60, 95, 470, 505, 540, 820, 850].map((x, i) => (
        <g key={x}>
          <rect x={x - 2} y={150 + (i % 2) * 6} width="4" height="16" fill="#5b4636" />
          <circle cx={x} cy={146 + (i % 2) * 6} r={13} fill="#3f7d4a" />
        </g>
      ))}
      {/* station house and platform */}
      <g>
        <rect x="610" y="122" width="96" height="44" fill="#d6cfc4" stroke="#8a7f72" />
        <path d="M600 124 L658 98 L716 124Z" fill="#6b4f3f" />
        <rect x="628" y="136" width="14" height="18" fill="#4b5563" />
        <rect x="674" y="136" width="14" height="18" fill="#4b5563" />
        <rect x="650" y="140" width="16" height="26" fill="#7c2d12" />
        <rect x="596" y="166" width="140" height="8" fill="#a8a29e" />
        <text x="658" y="118" fontSize="9" textAnchor="middle" fill="#f5f5f4" fontFamily="sans-serif">STATION</text>
      </g>
      {/* front field and the greenway path */}
      <path d="M0 200 Q200 170 450 190 T900 185 V260 H0Z" fill="#5fa65f" />
      <path d="M0 236 C220 214 380 206 520 196 S800 176 900 174 L900 188 C800 190 640 206 520 212 S240 236 0 252Z" fill="#e7dcc6" />
      {/* stone arch bridge over a stream */}
      <g>
        <path d="M150 236 L150 206 L330 198 L330 230 Q290 230 280 220 Q240 186 200 222 Q190 234 150 236Z" fill="#9ca3af" stroke="#6b7280" />
        <path d="M200 222 Q240 190 280 220" fill="none" stroke="#4b5563" strokeWidth="2" />
        <path d="M150 206 L330 198" stroke="#6b7280" strokeWidth="3" />
        <path d="M120 260 Q230 228 300 260" fill="#60a5fa" opacity="0.8" />
      </g>
      {/* cyclist */}
      <g stroke="#1f2937" strokeWidth="2.5" fill="none" strokeLinecap="round">
        <circle cx="414" cy="208" r="11" />
        <circle cx="450" cy="204" r="11" />
        <path d="M414 208 L428 194 L446 194 L450 204 M428 194 L434 206 L414 208 M446 194 L444 188" />
        <path d="M433 192 L438 174 L448 180" stroke="#15803d" strokeWidth="5" />
        <circle cx="440" cy="168" r="5" fill="#1f2937" stroke="none" />
      </g>
      {/* walker */}
      <g stroke="#1f2937" strokeWidth="2.5" fill="none" strokeLinecap="round">
        <circle cx="545" cy="160" r="4.5" fill="#1f2937" stroke="none" />
        <path d="M545 166 L545 184 M545 184 L539 198 M545 184 L551 198 M545 171 L537 180 M545 171 L553 178" />
        <path d="M545 166 L545 182" stroke="#b45309" strokeWidth="5" />
      </g>
      {/* greenway finger post */}
      <g>
        <rect x="772" y="150" width="4" height="34" fill="#5b4636" />
        <path d="M776 152 h40 l6 6 l-6 6 h-40Z" fill="#15803d" />
        <text x="796" y="161" fontSize="7" fill="#fff" textAnchor="middle" fontFamily="sans-serif">KINGSCOURT</text>
      </g>
    </svg>
  );
}

const STRIP_W = 900, STRIP_L = 40, STRIP_R = 860;
const xKm = (km: number) => STRIP_L + (km / LENGTH) * (STRIP_R - STRIP_L);

function RouteStrip() {
  return (
    <figure className="greenway-figure">
      <svg viewBox={`0 0 ${STRIP_W} 152`} role="img" aria-labelledby="gw-strip-title" style={{ width: "100%", height: "auto" }}>
        <title id="gw-strip-title">Route diagram of the greenway from Navan to Kingscourt, with the distance in km to each village and old station</title>
        <rect x="0" y="0" width={STRIP_W} height="152" fill="#f8fafc" rx="8" />
        <text x="12" y="142" fontSize="11" fill="#94a3b8" fontFamily="sans-serif">Co. Meath</text>
        <text x={STRIP_W - 12} y="142" fontSize="11" fill="#94a3b8" textAnchor="end" fontFamily="sans-serif">Co. Cavan</text>
        <line x1={STRIP_L} y1="78" x2={STRIP_R} y2="78" stroke="#15803d" strokeWidth="8" strokeLinecap="round" />
        {/* sleepers, a nod to the old railway */}
        {Array.from({ length: 82 }, (_, i) => STRIP_L + 6 + i * 10).map(x => (
          <line key={x} x1={x} y1="72" x2={x} y2="84" stroke="#bbf7d0" strokeWidth="2" />
        ))}
        {STOPS.map((s, i) => {
          const x = xKm(s.km);
          const up = i % 2 === 0;
          const big = s.kind === "trailhead" || s.kind === "hub";
          return (
            <g key={s.name} fontFamily="sans-serif">
              <circle cx={x} cy="78" r={big ? 9 : 7} fill={s.kind === "hub" ? "#b45309" : "#fff"} stroke="#14532d" strokeWidth="3" />
              <text x={x} y={up ? 54 : 110} fontSize="12" fontWeight="600" fill="#0f172a" textAnchor="middle">
                {s.name.replace(" (Blackwater Park)", "").replace(" (Park Beo)", "")}
              </text>
              <text x={x} y={up ? 40 : 124} fontSize="11" fill="#64748b" textAnchor="middle">
                {s.km === 0 ? "start" : `${s.km} km`}{s.kind === "hub" ? " · Park Beo hub" : ""}
              </text>
            </g>
          );
        })}
      </svg>
      <figcaption className="table-note">
        Distances measured along the main trail from Blackwater Park, Navan (OpenStreetMap). Orange marks the Park Beo hub at Wilkinstown.
      </figcaption>
    </figure>
  );
}

function ElevationProfile() {
  const W = 900, H = 240, L = 48, R = 850, T = 20, B = 200;
  const minM = 30, maxM = 90;
  const x = (km: number) => L + (km / LENGTH) * (R - L);
  const y = (m: number) => B - ((m - minM) / (maxM - minM)) * (B - T);
  const pts = PROFILE.map(([km, m]) => `${x(km).toFixed(1)},${y(m).toFixed(1)}`).join(" ");
  const high = PROFILE.reduce((a, b) => (b[1] > a[1] ? b : a));
  return (
    <figure className="greenway-figure">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-labelledby="gw-elev-title" style={{ width: "100%", height: "auto" }}>
        <title id="gw-elev-title">{`Elevation profile: about 50 m at Navan, rising to about ${high[1]} m near km ${high[0]}, and about ${PROFILE[PROFILE.length - 1][1]} m at Kingscourt`}</title>
        <defs>
          <linearGradient id="gw-elev" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="#16a34a" stopOpacity="0.55" />
            <stop offset="1" stopColor="#16a34a" stopOpacity="0.08" />
          </linearGradient>
        </defs>
        {[40, 60, 80].map(m => (
          <g key={m} fontFamily="sans-serif">
            <line x1={L} x2={R} y1={y(m)} y2={y(m)} stroke="#e2e8f0" />
            <text x={L - 8} y={y(m) + 4} fontSize="11" fill="#64748b" textAnchor="end">{m} m</text>
          </g>
        ))}
        {STOPS.map(s => (
          <g key={s.name} fontFamily="sans-serif">
            <line x1={x(s.km)} x2={x(s.km)} y1={T} y2={B} stroke="#cbd5e1" strokeDasharray="3 3" />
            <text x={x(s.km)} y={B + 16} fontSize="10.5" fill="#334155" textAnchor="middle">
              {s.name.split(" (")[0]}
            </text>
            <text x={x(s.km)} y={B + 30} fontSize="10" fill="#94a3b8" textAnchor="middle">{s.km} km</text>
          </g>
        ))}
        <polygon points={`${x(0)},${B} ${pts} ${x(PROFILE[PROFILE.length - 1][0])},${B}`} fill="url(#gw-elev)" />
        <polyline points={pts} fill="none" stroke="#15803d" strokeWidth="2.5" />
        <circle cx={x(high[0])} cy={y(high[1])} r="4" fill="#15803d" />
        <text x={x(high[0])} y={y(high[1]) - 10} fontSize="11" fill="#14532d" textAnchor="middle" fontFamily="sans-serif">
          {`high point ≈ ${high[1]} m`}
        </text>
      </svg>
      <figcaption className="table-note">
        Approximate ground height every 500 m along the trail (lightly smoothed), from the Copernicus 90 m elevation model (via Open-Meteo). The
        vertical scale is exaggerated: the steepest stretch is a gentle railway gradient.
      </figcaption>
    </figure>
  );
}

// ── Page ───────────────────────────────────────────────────────────────────────

export default function GreenwayNavanKingscourtPage() {
  const crumbs = [
    { name: "County Meath", url: "/county/meath" },
    { name: "Navan", url: "/area/navan" },
    { name: "Navan to Kingscourt Greenway", url: PATH },
  ];
  const meta = usePageMeta(
    "Navan to Kingscourt Greenway: Route Map, Stops and History",
    "The Boyne Valley to Lakelands Greenway: 30 km of old railway from Navan to Kingscourt, now fully open. Route map, distances, elevation, Park Beo hub, cafés and history.",
    crumbs,
    undefined,
    PATH,
  );
  const mapFallback = <div className="development-map-fallback" aria-hidden="true" />;

  return (
    <>
      {meta}
      <PageHeader title="Navan to Kingscourt Greenway" titleAsHeading={false} />
      <div className="article-shell">
      <header className="article-header">
        <div className="article-header-inner">
          <Breadcrumbs items={crumbs} />
          <div className="article-tags"><span>Greenway guide</span><span>County Meath</span><span>County Cavan</span></div>
          <h1>Navan to Kingscourt Greenway</h1>
          <div className="article-meta">
            <span>HomeIQ</span><span>•</span><span>Updated December 2026</span><span>•</span><span>8 min read</span>
          </div>
        </div>
      </header>
      <article className="article-body">
        <p className="article-lead">
          The <strong>Boyne Valley to Lakelands Greenway</strong> runs for about 30 km from Navan, Co. Meath, to
          Kingscourt, Co. Cavan, along the old Navan and Kingscourt railway. Built by Meath County Council, it was
          completed and officially opened on 12 May 2024. It is traffic-free and almost flat, and passes the villages
          of Gibbstown, Wilkinstown, Castletown, Nobber and Kilmainhamwood.
        </p>

        <HeroIllustration />

        <div className="stats-grid" style={{ marginTop: 16 }}>
          <div className="stat-card"><span>Length</span><strong>≈ 30 km</strong></div>
          <div className="stat-card"><span>Surface</span><strong>Asphalt &amp; stone</strong></div>
          <div className="stat-card"><span>Highest point</span><strong>≈ 80 m</strong></div>
          <div className="stat-card"><span>Fully open</span><strong>May 2024</strong></div>
          {[
            { label: "Start: Blackwater Park, Navan", stop: STOPS[0] },
            { label: "End: Kingscourt", stop: STOPS[STOPS.length - 1] },
          ].map(({ label, stop }) => (
            <div key={label} className="stat-card greenway-coords">
              <span>{label}</span>
              <strong>{stop.lat.toFixed(5)}, {stop.lon.toFixed(5)}</strong>
              <a href={`https://www.openstreetmap.org/?mlat=${stop.lat}&mlon=${stop.lon}#map=16/${stop.lat}/${stop.lon}`}
                target="_blank" rel="noopener noreferrer">View on map</a>
            </div>
          ))}
        </div>

        <section>
          <h2>Route Map</h2>
          <p>
            The green line is the trail as mapped on OpenStreetMap. Click a marker for the distance from Navan.
          </p>
          <div className="development-map greenway-map">
            <ClientOnly fallback={mapFallback}>
              {() => (
                <Suspense fallback={mapFallback}>
                  <GreenwayMap line={LINE} stops={STOPS} />
                </Suspense>
              )}
            </ClientOnly>
          </div>
          <p className="greenway-gpx">
            <a href={GPX} download className="greenway-cta-button">Download GPX route ↓</a>
            <span>
              {LENGTH} km track with approximate elevation and the 7 stops as waypoints. Opens in Komoot, Strava,
              Garmin Connect, OS Maps and most cycling apps.
            </span>
          </p>
          <RouteStrip />
          <p className="table-note">
            Meath County Council publishes an official{" "}
            <a href={SOURCES.dbvMap} target="_blank" rel="noopener noreferrer">greenway map (PDF)</a> with car parks and
            access points.
          </p>
        </section>

        <section>
          <h2>Sections and Distances</h2>
          <div style={{ overflowX: "auto" }}>
            <table className="sales-table">
              <thead><tr><th>From</th><th>To</th><th>Distance</th></tr></thead>
              <tbody>
                {SECTIONS.map(([a, b, km]) => (
                  <tr key={a}><td><PlaceLink name={a} /></td><td><PlaceLink name={b} /></td><td>{km} km</td></tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="table-note">
            Official section distances from <a href={SOURCES.dbv} target="_blank" rel="noopener noreferrer">Discover
            Boyne Valley</a>. They add up to 28 km; the rest is the link through Castletown and the paths into
            Navan and Kingscourt. Place names link to property sales in that area.
          </p>
        </section>

        <section>
          <h2>Elevation</h2>
          <p>
            Because it follows a railway, the greenway never climbs steeply. It rises gently from Navan to its
            highest stretch near Castletown, then falls away towards Nobber and Kingscourt.
          </p>
          <ElevationProfile />
        </section>

        <section>
          <h2>Along the Way</h2>
          <h3>Navan and Blackwater Park (km 0)</h3>
          <p>
            The greenway starts in Blackwater Park, near where the Boyne and the Blackwater meet. Kilberry, with its
            ruined medieval church and the Rathcoon ringfort, is a short detour off the first few kilometres.
          </p>
          <h3>Gibbstown (km 3.7)</h3>
          <p>
            The old Gibbstown station sits near Baile Ghib, one of County Meath's two Gaeltacht areas.
          </p>
          <h3>Wilkinstown and Park Beo (km 8)</h3>
          <p>
            Park Beo is the greenway's main hub: 3.5 acres with parking, accessible toilets, baby changing, a gazebo,
            picnic areas, bike hire (including e-bikes), a bike service area and a coffee trailer. Nearby Knightstown
            Bog is the site of a 1798 battle in which the United Irishmen were defeated.
          </p>
          <h3>Castletown (km 13)</h3>
          <p>
            Castletown Kilpatrick is near the highest part of the route. The official sections split at the
            village, with south and north entrances on either side, and there is a short walking trail.
          </p>
          <h3>Nobber (km 18)</h3>
          <p>
            Nobber has a Norman motte and crannógs on Moynagh Lough, a café by the greenway, and the short Slí na
            hOibre loop walk.
          </p>
          <h3>Kilmainhamwood (km 23)</h3>
          <p>
            The historic Kilmainhamwood station has a café beside it. From here the trail crosses into County Cavan.
          </p>
          <h3>Kingscourt (km 29.5)</h3>
          <p>
            The greenway ends in Kingscourt, whose Irish name Dún an Rí ("fort of the king") is shared with the
            nearby forest park.
          </p>
          <p className="table-note">
            Cafés and bike hire are run privately; check opening times before you set off.
          </p>
        </section>

        <section>
          <h2>History: From Railway to Greenway</h2>
          <div style={{ overflowX: "auto" }}>
            <table className="sales-table">
              <thead><tr><th>Date</th><th>Event</th></tr></thead>
              <tbody>
                {TIMELINE.map(([d, e]) => <tr key={d}><td style={{ whiteSpace: "nowrap" }}>{d}</td><td>{e}</td></tr>)}
              </tbody>
            </table>
          </div>
          <p>
            Opening the full route in 2024, Minister Thomas Byrne called it "a true delight". The greenway was part-funded
            by the Department of Rural and Community Development, which gave €2 million.
          </p>
        </section>

        <section>
          <h2>Homes Near the Greenway</h2>
          <p>
            See sold prices in <Link to="/area/navan">Navan</Link>, or browse{" "}
            <Link to="/county/meath">County Meath</Link> and <Link to="/county/cavan">County Cavan</Link>. You can also
            search the map around{" "}
            <Link to={`/?q=${encodeURIComponent("Nobber, Meath")}&radius_km=3`}>Nobber</Link>,{" "}
            <Link to={`/?q=${encodeURIComponent("Wilkinstown, Meath")}&radius_km=3`}>Wilkinstown</Link> or{" "}
            <Link to={`/?q=${encodeURIComponent("Kingscourt, Cavan")}&radius_km=3`}>Kingscourt</Link>.
          </p>
        </section>

        <section>
          <h2>Navan to Kingscourt Greenway: Questions</h2>
          <AreaFaq faq={FAQ} />
        </section>

        <section>
          <h2>Sources</h2>
          <ul>
            <li><a href={SOURCES.dbv} target="_blank" rel="noopener noreferrer">Discover Boyne Valley</a>: sections, Park Beo facilities, cafés</li>
            <li><a href={SOURCES.meath} target="_blank" rel="noopener noreferrer">Meath County Council</a>: Nobber to Kilmainhamwood opening</li>
            <li><a href={SOURCES.irishcycle} target="_blank" rel="noopener noreferrer">IrishCycle.com</a>: full opening, 12 May 2024</li>
            <li><a href={SOURCES.wiki} target="_blank" rel="noopener noreferrer">Wikipedia</a>: railway history</li>
          </ul>
          <p className="table-note">
            Route line: &copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors,
            ODbL. Elevation: Copernicus DEM GLO-90 (&copy; DLR e.V. 2010–2014 and &copy; Airbus Defence and Space GmbH
            2014–2018, provided under COPERNICUS by the European Union and ESA), via Open-Meteo. GPX file: derived from OpenStreetMap, available under the ODbL. Illustrations: HomeIQ.
          </p>
        </section>
      </article>
      </div>
      <Footer />
    </>
  );
}
