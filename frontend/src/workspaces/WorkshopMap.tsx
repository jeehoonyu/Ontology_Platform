import { CircleMarker, GeoJSON, MapContainer, Popup, TileLayer, Tooltip, useMap, useMapEvents } from "react-leaflet";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Map as LeafletMap } from "leaflet";
import { feature } from "topojson-client";
import type { Topology } from "topojson-specification";
import atlas from "world-atlas/countries-50m.json";
import "leaflet/dist/leaflet.css";
import type { MapResult } from "../api/dataMediaApi";

const world = atlas as unknown as Topology;
const countries = feature(world, world.objects.countries);
type Point = [number, number];

function Frame({ points }: { points: MapResult["points"] }) {
  const map = useMap();
  useEffect(() => {
    const observer = new ResizeObserver(() => map.invalidateSize());
    observer.observe(map.getContainer());
    if (points.length) map.fitBounds(points.map(p => [p.lat,p.lng] as Point), { padding: [22,22], maxZoom: 9, animate: false });
    return () => observer.disconnect();
  }, [map, points]);
  return null;
}

export default function WorkshopMap({ result, matched, limited, search, filter }: {
  result: MapResult; matched: number; limited: boolean; filter: (area: number[]) => void; search: (area?: number[]) => void;
}) {
  const map = useRef<LeafletMap>(null);
  const [street, setStreet] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const [term, setTerm] = useState("");
  const { points, mapped, inside } = result;
  const visible = points.filter(p => p.label.toLowerCase().includes(term.toLowerCase()));
  function area(apply: (area: number[]) => void) {
    const box = map.current?.getBounds();
    if (box) apply([box.getSouth(),box.getWest(),box.getNorth(),box.getEast()]);
  }
  return <>
    <small>{mapped} mapped · {matched - mapped} skipped{limited && " · " + inside + " in area"}</small>
    {!mapped ? <p>No valid coordinates. Check latitude and longitude fields.</p> : <>
      <div className="ws-row ws-map-tools">
        <button onClick={() => area(search)}>Search this area</button>
        <button onClick={() => area(filter)}>Filter dashboard to map</button>
        <button onClick={() => limited ? search() : map.current?.fitBounds(points.map(p => [p.lat,p.lng] as Point), { padding: [22,22], maxZoom: 9 })}>Fit all</button>
        <button aria-pressed={street} onClick={() => { setUnavailable(false); setStreet(!street); }}>Street layer</button>
      </div>
      <small>Street layer requests visible tiles from OpenStreetMap.</small>
      {unavailable && <p role="status">Street tiles unavailable. Showing offline boundaries.</p>}
      {inside > 400 && <p>Showing {points.length} geographic cells. Nearby markers combine at low zoom. Zoom in and search this area for individual locations.</p>}
      {!inside && <p>No locations here. Use Fit all to reset.</p>}
      <MapContainer ref={map} className="ws-map" center={[0,0]} zoom={1} maxZoom={19} scrollWheelZoom={false}>
        {street ? <TileLayer url="https://tile.openstreetmap.org/{z}/{x}/{y}.png" maxZoom={19}
          attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
          eventHandlers={{ tileerror: () => { setStreet(false); setUnavailable(true); } }} /> :
          <GeoJSON data={countries} interactive={false} style={{ color: "#96b3bf", fillColor: "#f6f5ec", fillOpacity: 1, weight: 1 }} attribution="Natural Earth" />}
        <Markers points={visible} />
        <Frame points={points} />
      </MapContainer>
      <details><summary>Locations · {visible.length}</summary>
        <input type="search" aria-label="Find displayed locations" placeholder="Find displayed locations" value={term} onChange={e => setTerm(e.target.value)} />
        <div className="ws-locations">{visible.map((p,i) => <button key={i} onClick={() => map.current?.setView([p.lat,p.lng], p.count > 1 ? 7 : 12)}>
          {p.label} {p.count > 1 && "× " + p.count} · {p.lat.toFixed(4)}, {p.lng.toFixed(4)}
        </button>)}</div>
      </details>
    </>}
  </>;
}

// The server grid bounds the result size. At phone widths several cells
// can still project onto the same tap target. Merge only at this zoom.
function Markers({ points }: { points: MapResult["points"] }) {
  const initialMap = useMap();
  const [zoom, setZoom] = useState(initialMap.getZoom());
  const map = useMapEvents({ zoomend: e => setZoom(e.target.getZoom()) });
  const displayed = useMemo(() => {
    const groups: MapResult["points"] = [];
    for (const point of points) {
      const pos = map.project([point.lat, point.lng], zoom);
      const near = groups.find(g => map.project([g.lat, g.lng], zoom).distanceTo(pos) <
        (g.count > 1 || point.count > 1 ? 49 : 16));
      if (near && zoom < 19) {
        near.count += point.count;
        near.label = "Cluster";
      } else groups.push({ ...point });
    }
    return groups;
  }, [map, points, zoom]);
  return <>
        {displayed.map(({lat,lng,count,label},i) => <CircleMarker key={[lat,lng,i].join(":")} center={[lat,lng]}
          radius={count > 1 ? Math.min(24, 13 + Math.log2(count)) : 7}
          pathOptions={{ color: "#fff", weight: 2, fillColor: count > 1 ? "#a34c23" : "#006d90", fillOpacity: 0.9 }}>
          {count > 1 && <Tooltip permanent direction="center" className="ws-cluster-count">{count.toLocaleString()}</Tooltip>}
          <Popup>{label} · {lat.toFixed(5)}, {lng.toFixed(5)}
            {count > 1 && <button onClick={() => map.setView([lat,lng], Math.min(19, map.getZoom()+3))}>Zoom to {count} records</button>}
          </Popup>
        </CircleMarker>)}
  </>;
}
