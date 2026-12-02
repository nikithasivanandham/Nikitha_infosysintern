export function getReportedValue(value) {
  const text = String(value ?? "").trim();
  return text && text.toLowerCase() !== "unknown" ? text : "";
}

export function formatGateFlightNumber(gate) {
  const flightNumber = getReportedValue(gate?.flight_number);
  if (!flightNumber) return "";

  const airlineCode = getReportedValue(gate?.airline_code);
  return airlineCode
    && !flightNumber.toUpperCase().startsWith(airlineCode.toUpperCase())
    ? `${airlineCode} ${flightNumber}`
    : flightNumber;
}

export function formatFlightOperationalStatus(value) {
  const status = getReportedValue(value);
  if (!status) return "Not reported";
  return status
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

export function formatGateTime(value, airportTimezone) {
  const timestamp = getReportedValue(value);
  if (!timestamp) return "Not reported";
  if (!airportTimezone) return `${timestamp} (local timezone unavailable)`;

  const parsed = Date.parse(timestamp);
  return Number.isFinite(parsed)
    ? new Date(parsed).toLocaleString("en-GB", { timeZone: airportTimezone })
    : timestamp;
}

export function getFlightStatusLabel(gate) {
  return Object.prototype.hasOwnProperty.call(gate || {}, "flight_status")
    ? formatFlightOperationalStatus(gate.flight_status)
    : "Reassess to load";
}

export function getScheduledMovementTime(gate) {
  if (Object.prototype.hasOwnProperty.call(gate || {}, "scheduled_movement_timestamp")) {
    return { available: true, value: gate.scheduled_movement_timestamp };
  }
  if (gate?.movement_time_type === "scheduled" && gate.movement_timestamp) {
    return { available: true, value: gate.movement_timestamp };
  }
  return { available: false, value: null };
}

export function filterGateAssessments(gates, preferences = {}) {
  const query = String(preferences.search || "").trim().toLowerCase();
  const direction = String(preferences.direction || "all").toLowerCase();

  return (Array.isArray(gates) ? gates : []).filter((gate) => {
    if (
      direction !== "all"
      && String(gate?.direction || "").toLowerCase() !== direction
    ) return false;

    if (!query) return true;
    const gateId = getReportedValue(gate?.assigned_gate);
    return `${gateId} ${formatGateFlightNumber(gate)}`
      .toLowerCase()
      .includes(query);
  });
}
