import assert from "node:assert/strict";
import test from "node:test";

import {
  filterGateAssessments,
  formatFlightOperationalStatus,
  formatGateFlightNumber,
  formatGateTime,
  getFlightStatusLabel,
  getReportedValue,
  getScheduledMovementTime,
} from "./resourceManagementGates.js";

const gates = [
  {
    flight_instance_id: "internal-a",
    flight_number: "101",
    airline_code: "XY",
    direction: "arrival",
    assigned_gate: "A10",
  },
  {
    flight_instance_id: "internal-b",
    flight_number: "XY202",
    direction: "departure",
    assigned_gate: "UNKNOWN",
  },
  {
    flight_instance_id: "internal-c",
    flight_number: "303",
    airline_code: "XY",
    direction: "arrival",
    assigned_gate: "A2",
  },
];

test("formats reported flight numbers and operational statuses without internal IDs", () => {
  assert.equal(formatGateFlightNumber(gates[0]), "XY 101");
  assert.equal(formatGateFlightNumber(gates[1]), "XY202");
  assert.equal(formatGateFlightNumber({ flight_instance_id: "internal-only" }), "");
  assert.equal(formatFlightOperationalStatus("in_air"), "In Air");
  assert.equal(formatFlightOperationalStatus("cancelled"), "Cancelled");
  assert.equal(formatFlightOperationalStatus("unknown"), "Not reported");
  assert.match(formatGateTime("2026-11-27T09:10:00Z", "Asia/Kolkata"), /14:40/);
  assert.equal(
    formatGateTime("2026-11-27T09:10:00Z", null),
    "2026-11-27T09:10:00Z (local timezone unavailable)",
  );
  assert.equal(getFlightStatusLabel({}), "Reassess to load");
  assert.equal(getFlightStatusLabel({ flight_status: "unknown" }), "Not reported");
  assert.deepEqual(getScheduledMovementTime({}), { available: false, value: null });
  assert.deepEqual(
    getScheduledMovementTime({ scheduled_movement_timestamp: null }),
    { available: true, value: null },
  );
  assert.deepEqual(
    getScheduledMovementTime({
      movement_time_type: "scheduled",
      movement_timestamp: "2026-11-27T09:10:00Z",
    }),
    { available: true, value: "2026-11-27T09:10:00Z" },
  );
  assert.equal(getReportedValue("UNKNOWN"), "");
});

test("filters gate assessments locally by gate, flight number, and direction", () => {
  assert.deepEqual(
    filterGateAssessments(gates, { search: "xy 101" }).map((gate) => gate.flight_instance_id),
    ["internal-a"],
  );
  assert.deepEqual(
    filterGateAssessments(gates, { search: "A2" }).map((gate) => gate.flight_instance_id),
    ["internal-c"],
  );
  assert.deepEqual(
    filterGateAssessments(gates, { direction: "arrival" }).map((gate) => gate.flight_instance_id),
    ["internal-a", "internal-c"],
  );
  assert.deepEqual(
    filterGateAssessments(gates, { direction: "departure" }).map((gate) => gate.flight_instance_id),
    ["internal-b"],
  );
  assert.deepEqual(
    filterGateAssessments(gates).map((gate) => gate.flight_instance_id),
    ["internal-a", "internal-b", "internal-c"],
  );
});
