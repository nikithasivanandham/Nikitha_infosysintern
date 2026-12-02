function textOr(value, fallback) {
  return typeof value === "string" && value.trim() ? value : fallback;
}

export function getGateRequestLabel(gateRequest) {
  return `${textOr(gateRequest?.flight_number, "Flight unknown")} · ${textOr(gateRequest?.gate_id, "Gate unknown")}`;
}
