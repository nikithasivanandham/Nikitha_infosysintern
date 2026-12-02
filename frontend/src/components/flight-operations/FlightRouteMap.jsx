import React, { useEffect, useMemo, useState } from "react";
import "leaflet/dist/leaflet.css";
import {
  CircleMarker,
  MapContainer,
  Popup,
  Polyline,
  TileLayer,
  useMap,
} from "react-leaflet";

const value = (item) => item == null || item === "" ? "Unavailable" : String(item);

const formatUtc = (item) => {
  if (!item) return "Unavailable";
  const date = new Date(item);
  return Number.isNaN(date.getTime())
    ? value(item)
    : `${date.toLocaleString("en-GB", { timeZone: "UTC" })} UTC`;
};

const interpolateGreatCircle = (origin, destination, steps = 48) => {
  const radians = (degrees) => degrees * Math.PI / 180;
  const degrees = (radiansValue) => radiansValue * 180 / Math.PI;
  const lat1 = radians(origin.latitude);
  const lon1 = radians(origin.longitude);
  const lat2 = radians(destination.latitude);
  const lon2 = radians(destination.longitude);
  const start = [Math.cos(lat1) * Math.cos(lon1), Math.cos(lat1) * Math.sin(lon1), Math.sin(lat1)];
  const end = [Math.cos(lat2) * Math.cos(lon2), Math.cos(lat2) * Math.sin(lon2), Math.sin(lat2)];
  const angle = Math.acos(Math.max(-1, Math.min(1, start[0] * end[0] + start[1] * end[1] + start[2] * end[2])));
  const sine = Math.sin(angle);

  if (Math.abs(sine) < 1e-8) return [];

  const points = [];
  for (let index = 0; index <= steps; index += 1) {
    const fraction = index / steps;
    const firstWeight = Math.sin((1 - fraction) * angle) / sine;
    const secondWeight = Math.sin(fraction * angle) / sine;
    const x = firstWeight * start[0] + secondWeight * end[0];
    const y = firstWeight * start[1] + secondWeight * end[1];
    const z = firstWeight * start[2] + secondWeight * end[2];
    points.push([
      degrees(Math.atan2(z, Math.hypot(x, y))),
      degrees(Math.atan2(y, x)),
    ]);
  }
  return points;
};

const splitAtDateLine = (points) => {
  if (points.length < 2) return [];
  const segments = [[points[0]]];
  for (let index = 1; index < points.length; index += 1) {
    const previous = points[index - 1];
    const current = points[index];
    if (Math.abs(current[1] - previous[1]) > 180) {
      const direction = previous[1] > 0 ? 1 : -1;
      const wrappedLongitude = current[1] + direction * 360;
      const edgeLongitude = direction * 180;
      const fraction = (edgeLongitude - previous[1]) / (wrappedLongitude - previous[1]);
      const edgeLatitude = previous[0] + (current[0] - previous[0]) * fraction;
      segments[segments.length - 1].push([edgeLatitude, edgeLongitude]);
      segments.push([[edgeLatitude, -edgeLongitude], current]);
    } else {
      segments[segments.length - 1].push(current);
    }
  }
  return segments.filter((segment) => segment.length > 1);
};

function FitRoute({ origin, destination, crossesDateLine }) {
  const map = useMap();
  useEffect(() => {
    if (crossesDateLine) {
      const points = interpolateGreatCircle(origin, destination, 2);
      const midpoint = points[1] || [origin.latitude, origin.longitude];
      const lat1 = origin.latitude * Math.PI / 180;
      const lat2 = destination.latitude * Math.PI / 180;
      const deltaLat = lat2 - lat1;
      const deltaLon = (destination.longitude - origin.longitude) * Math.PI / 180;
      const angle = 2 * Math.asin(Math.sqrt(
        Math.sin(deltaLat / 2) ** 2 +
        Math.cos(lat1) * Math.cos(lat2) * Math.sin(deltaLon / 2) ** 2,
      ));
      const zoom = Math.max(2, Math.min(7, Math.floor(8 - Math.log2(Math.max(1, angle * 180 / Math.PI)))));
      map.setView(midpoint, zoom);
      return;
    }
    map.fitBounds(
      [[origin.latitude, origin.longitude], [destination.latitude, destination.longitude]],
      { padding: [36, 36], maxZoom: 7 },
    );
  }, [map, origin, destination, crossesDateLine]);
  return null;
}

export default function FlightRouteMap({
  flight,
  direction,
  airports,
  providerTimestamp,
  loading = false,
  error = "",
}) {
  const [tileError, setTileError] = useState(false);
  const operational = flight?.operational_data || {};
  const originCode = String(operational.origin_airport || "").trim().toUpperCase();
  const destinationCode = String(operational.destination_airport || "").trim().toUpperCase();
  const origin = airports?.[originCode];
  const destination = airports?.[destinationCode];
  const routePoints = useMemo(() => (
    origin && destination ? interpolateGreatCircle(origin, destination) : []
  ), [origin, destination]);
  const routeSegments = useMemo(() => splitAtDateLine(routePoints), [routePoints]);
  const crossesDateLine = Boolean(
    origin && destination && Math.abs(destination.longitude - origin.longitude) > 180,
  );
  const selectedTime = direction === "arrival" ? "arrival" : "departure";
  const airportsReady = Boolean(origin && destination && routeSegments.length);

  return (
    <section className="space-y-3 rounded-xl border border-slate-700 bg-slate-950/60 p-3" aria-live="polite">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="font-semibold text-white">
            {direction === "arrival" ? "Arrival" : "Departure"} Airport-to-Airport Route
          </h3>
          <p className="text-xs text-slate-400">
            {value(operational.flight_number)} · {value(operational.origin_airport)} → {value(operational.destination_airport)}
          </p>
        </div>
        <span className="rounded-full border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-semibold text-cyan-300">
          Cirium flight data
        </span>
      </div>

      {loading && <p role="status" className="text-xs text-slate-400">Resolving airport coordinates…</p>}
      {error && <p role="alert" className="text-xs text-amber-300">{error}</p>}

      {airportsReady ? (
        <MapContainer
          key={`${flight.flight_id}-${originCode}-${destinationCode}`}
          center={[(origin.latitude + destination.latitude) / 2, (origin.longitude + destination.longitude) / 2]}
          zoom={4}
          scrollWheelZoom
          className="h-[360px] w-full rounded-lg"
          style={{ background: "#0f172a" }}
        >
          <TileLayer
            attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
            url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
            eventHandlers={{ tileerror: () => setTileError(true) }}
          />
          <FitRoute origin={origin} destination={destination} crossesDateLine={crossesDateLine} />
          {routeSegments.map((segment, index) => (
            <Polyline
              key={`${flight.flight_id}-route-${index}`}
              positions={segment}
              pathOptions={{ color: "#22d3ee", weight: 3, opacity: 0.9, dashArray: "8 6" }}
            />
          ))}
          {[["origin", originCode, origin], ["destination", destinationCode, destination]].map(([role, code, airport]) => (
            <CircleMarker
              key={`${flight.flight_id}-${role}`}
              center={[airport.latitude, airport.longitude]}
              radius={role === "origin" ? 7 : 9}
              pathOptions={{
                color: role === "origin" ? "#a78bfa" : "#34d399",
                fillColor: role === "origin" ? "#7c3aed" : "#059669",
                fillOpacity: 1,
              }}
            >
              <Popup>
                <strong>{role === "origin" ? "Origin" : "Destination"}: {code}</strong>
                <br />
                {airport.name}
              </Popup>
            </CircleMarker>
          ))}
        </MapContainer>
      ) : (
        <div className="flex h-40 items-center justify-center rounded-lg border border-slate-800 bg-slate-950 p-4 text-center text-sm text-slate-400">
          {error || (loading
            ? "Resolving route endpoints…"
            : "Airport coordinates are unavailable for this route. No route has been drawn.")}
        </div>
      )}

      {tileError && <p role="status" className="text-xs text-amber-300">Map tiles are unavailable; route coordinates and flight details remain available.</p>}

      <div className="grid gap-2 text-xs text-slate-300 sm:grid-cols-2 lg:grid-cols-4">
        <div>Airline: <strong>{value(operational.airline)}</strong></div>
        <div>Status: <strong>{value(operational.status)}</strong></div>
        <div>Scheduled: <strong>{formatUtc(operational[`scheduled_${selectedTime}`])}</strong></div>
        <div>Estimated: <strong>{formatUtc(operational[`estimated_${selectedTime}`])}</strong></div>
        <div>Actual: <strong>{formatUtc(operational[`actual_${selectedTime}`])}</strong></div>
        <div>Gate: <strong>{value(operational[`${selectedTime}_gate`])}</strong></div>
        <div>Terminal: <strong>{value(operational[`${selectedTime}_terminal`])}</strong></div>
        <div>Provider: <strong>Cirium</strong>{providerTimestamp ? ` · ${formatUtc(providerTimestamp)}` : ""}</div>
      </div>
      <p className="text-[11px] leading-relaxed text-slate-400">
        Route visualization based on airport coordinates. Actual aircraft trajectory and live position are unavailable.
        The line is a mathematical airport-to-airport route, not a flown airway or ATC track.
      </p>
      <p className="text-[11px] text-slate-500">
        OpenSky aircraft tracking unavailable. Displaying Cirium flight routes using airport coordinates.
      </p>
    </section>
  );
}
