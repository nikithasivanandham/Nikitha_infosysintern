import { buildOperationalWorkflowInputs } from "./workflowOperationalContext.js";

export function normalizeAirportCode(value) {
  const airport = String(value || "").trim().toUpperCase();
  if (!/^[A-Z]{3,4}$/.test(airport)) {
    throw new Error("Enter a 3- or 4-letter IATA/ICAO airport code.");
  }
  return airport;
}

export function normalizeAffectedFlights(value) {
  if (typeof value !== "string") {
    throw new Error("Enter affected flight numbers separated by commas.");
  }

  const flights = [];
  const seen = new Set();
  for (const token of value.split(",")) {
    const flight = token.trim().toUpperCase().replace(/\s+/g, "");
    if (!flight) continue;
    if (!/^[A-Z0-9]+(?:-[A-Z0-9]+)*$/.test(flight) || flight.length > 20) {
      throw new Error(`Invalid flight identifier: ${token.trim()}`);
    }
    if (!seen.has(flight)) {
      seen.add(flight);
      flights.push(flight);
    }
  }

  if (flights.length === 0) {
    throw new Error("Enter at least one affected flight number.");
  }
  return flights;
}

export function normalizePlanningWorkflowInput({
  airport,
  planningObjective,
  disruption,
  affectedFlights,
  gateRequest,
  resourceRequest,
}) {
  const normalizedDisruption =
    typeof disruption === "string" ? disruption.trim() : "";
  if (!normalizedDisruption) {
    throw new Error("Enter the reported disruption details.");
  }

  const normalizedAirport = normalizeAirportCode(airport);
  const normalizedFlights = normalizeAffectedFlights(affectedFlights);
  const normalizedObjective =
    typeof planningObjective === "string" ? planningObjective.trim() : "";
  const internalObjective = normalizedObjective ||
    `Assess and coordinate a safe response for ${normalizedFlights.join(", ")} at ${normalizedAirport}: ${normalizedDisruption}`;

  const input = {
    airport: normalizedAirport,
    planning_objective: internalObjective.slice(0, 500),
    disruption: normalizedDisruption,
    affected_flights: normalizedFlights,
  };
  Object.assign(
    input,
    buildOperationalWorkflowInputs(gateRequest, input.airport),
  );

  const resourceValues = [
    resourceRequest?.category,
    resourceRequest?.resourceId,
    resourceRequest?.quantity,
    resourceRequest?.startAt,
    resourceRequest?.endAt,
    resourceRequest?.requiredCompatibility,
  ];
  if (resourceValues.some((value) => String(value || "").trim())) {
    const categories = new Set([
      "gate",
      "runway",
      "ground_handling_team",
      "staff",
      "baggage_handling",
      "operational_equipment",
      "other",
    ]);
    const category = String(resourceRequest.category || "").trim();
    const resourceId = String(resourceRequest.resourceId || "").trim().toUpperCase();
    const quantity = Number(resourceRequest.quantity);
    const start = new Date(resourceRequest.startAt || "");
    const end = new Date(resourceRequest.endAt || "");
    if (
      !categories.has(category) ||
      !resourceId ||
      resourceId.length > 80 ||
      !Number.isSafeInteger(quantity) ||
      quantity <= 0 ||
      !resourceRequest.startAt ||
      !resourceRequest.endAt ||
      Number.isNaN(start.valueOf()) ||
      Number.isNaN(end.valueOf()) ||
      end <= start
    ) {
      throw new Error(
        "Complete the resource category, ID, positive quantity, and valid start/end times, or clear all resource request fields.",
      );
    }

    input.resource_requests = [{
      category,
      resource_id: resourceId,
      quantity,
      start_at: start.toISOString(),
      end_at: end.toISOString(),
      required_compatibility: String(
        resourceRequest.requiredCompatibility || "",
      )
        .split(",")
        .map((item) => item.trim().toLowerCase())
        .filter(Boolean),
    }];
  }

  return input;
}
