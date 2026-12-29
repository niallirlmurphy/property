import { MapContainer, TileLayer, Polyline, CircleMarker, Tooltip } from "react-leaflet";

// Route map for a greenway page: the trail line plus its stops. Client-only (Leaflet needs
// the DOM); the page lazy-loads it inside <ClientOnly>.
export interface GreenwayStop { name: string; km: number; kind: string; note: string; lat: number; lon: number }

export default function GreenwayMap({ line, stops }: { line: [number, number][]; stops: GreenwayStop[] }) {
  const lats = line.map(p => p[0]);
  const lons = line.map(p => p[1]);
  const bounds: [[number, number], [number, number]] = [
    [Math.min(...lats), Math.min(...lons)],
    [Math.max(...lats), Math.max(...lons)],
  ];
  return (
    <MapContainer bounds={bounds} boundsOptions={{ padding: [24, 24] }} minZoom={8} maxZoom={18}
      style={{ height: "100%", width: "100%" }} scrollWheelZoom={false}>
      <TileLayer
        attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
      />
      <Polyline positions={line} pathOptions={{ color: "#fff", weight: 8, opacity: 0.9 }} />
      <Polyline positions={line} pathOptions={{ color: "#15803d", weight: 5 }} />
      {stops.map(s => (
        <CircleMarker key={s.name} center={[s.lat, s.lon]} radius={s.kind === "trailhead" || s.kind === "hub" ? 8 : 6}
          pathOptions={{ color: "#fff", weight: 2, fillColor: s.kind === "hub" ? "#b45309" : "#14532d", fillOpacity: 1 }}>
          <Tooltip direction="right" offset={[8, 0]} permanent={s.kind === "trailhead" || s.kind === "hub"}>
            <strong>{s.name}</strong> · km {s.km}
          </Tooltip>
        </CircleMarker>
      ))}
    </MapContainer>
  );
}
