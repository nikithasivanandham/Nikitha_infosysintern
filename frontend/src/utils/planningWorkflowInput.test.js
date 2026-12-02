import assert from "node:assert/strict";
import test from "node:test";

import {
  normalizeAffectedFlights,
  normalizeAirportCode,
  normalizePlanningWorkflowInput,
} from "./planningWorkflowInput.js";

test("normalizes airport codes and accepts IATA or ICAO lengths", () => {
  assert.equal(normalizeAirportCode(" jfk "), "JFK");
  assert.equal(normalizeAirportCode("egll"), "EGLL");
});

test("normalizes, trims, and de-duplicates affected flight identifiers", () => {
  assert.deepEqual(
    normalizeAffectedFlights(" ai 101, 6e202, AI101, , ual-77 "),
    ["AI101", "6E202", "UAL-77"],
  );
});

test("rejects malformed or missing workflow inputs", () => {
  assert.throws(() => normalizeAirportCode("J-F"), /airport code/);
  assert.throws(() => normalizeAffectedFlights("AA101, bad!"), /Invalid flight/);
  assert.throws(() => normalizeAffectedFlights(" , "), /at least one/);
  assert.throws(
    () =>
      normalizePlanningWorkflowInput({
        airport: "JFK",
        planningObjective: "Assess reported disruption",
        disruption: "  ",
        affectedFlights: "AA101",
      }),
    /disruption details/,
  );
});

test("generates the planning objective internally when the visible field is omitted", () => {
  assert.deepEqual(
    normalizePlanningWorkflowInput({
      airport: " jfk ",
      disruption: "  Reported gate conflict  ",
      affectedFlights: "aa101",
    }),
    {
      airport: "JFK",
      planning_objective: "Assess and coordinate a safe response for AA101 at JFK: Reported gate conflict",
      disruption: "Reported gate conflict",
      affected_flights: ["AA101"],
    },
  );
});

test("normalizes explicit resource capacity requests without assigning resources", () => {
  const value = normalizePlanningWorkflowInput({
    airport: "jfk",
    planningObjective: "Assess available gates",
    disruption: "Reported gate conflict",
    affectedFlights: "aa101",
    resourceRequest: {
      category: "gate",
      resourceId: " g12 ",
      quantity: "2",
      startAt: "2026-07-14T09:00",
      endAt: "2026-07-14T10:00",
      requiredCompatibility: "Wide-body,  international",
    },
  });

  test("adds a validated gate conflict check to the existing workflow inputs", () => {
    const value = normalizePlanningWorkflowInput({
      airport: "jfk",
      planningObjective: "Assess gate conflict",
      disruption: "Reported gate conflict",
      affectedFlights: "aa101",
      gateRequest: {
        gateFlight: "aa101",
        gateId: " g1 ",
        gateStart: "09:00",
        gateEnd: "10:20",
      },
    });

    assert.deepEqual(value.gate_request, {
      airport_code: "JFK",
      flight_number: "AA101",
      gate_id: "G1",
      start_minute: 540,
      end_minute: 620,
    });
  });

  assert.equal(value.resource_requests.length, 1);
  assert.equal(value.resource_requests[0].resource_id, "G12");
  assert.equal(value.resource_requests[0].quantity, 2);
  assert.deepEqual(value.resource_requests[0].required_compatibility, [
    "wide-body",
    "international",
  ]);
  assert.equal(value.resource_requests[0].start_at.endsWith("Z"), true);
});

test("rejects incomplete or invalid resource capacity requests", () => {
  assert.throws(
    () => normalizePlanningWorkflowInput({
      airport: "JFK",
      planningObjective: "Assess capacity",
      disruption: "Reported gate conflict",
      affectedFlights: "AA101",
      resourceRequest: { category: "gate", resourceId: "G12" },
    }),
    /Complete the resource category/,
  );
});
