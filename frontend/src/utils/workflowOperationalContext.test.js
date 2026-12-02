import assert from "node:assert/strict";
import test from "node:test";

import {
  buildOperationalWorkflowInputs,
  getAirportRunwayOptions,
} from "./workflowOperationalContext.js";

test("builds only supplied structured resource checks", () => {
  assert.deepEqual(
    buildOperationalWorkflowInputs(
      {
        gateFlight: "AA101",
        gateId: "g12",
        gateStart: "09:15",
        gateEnd: "10:00",
        runwayCode: "09L",
        staffIds: ["STAFF-1"],
        staffDate: "2026-07-14",
        staffStart: "09:00",
        staffEnd: "10:00",
        permissionRequestId: "request-1",
      },
      "JFK",
    ),
    {
      gate_request: {
        airport_code: "JFK",
        flight_number: "AA101",
        gate_id: "G12",
        start_minute: 555,
        end_minute: 600,
      },
      runway_code: "09L",
      staff_availability_checks: [{
        staff_id: "STAFF-1",
        requested_date: "2026-07-14",
        start_time: "09:00",
        end_time: "10:00",
      }],
      permission_request_id: "request-1",
    },
  );
});

test("preserves the basic workflow request when advanced context is empty", () => {
  assert.deepEqual(
    buildOperationalWorkflowInputs({ staffIds: [] }, "DEL"),
    {},
  );
});

test("rejects incomplete or unsupported gate checks rather than dropping fields", () => {
  assert.throws(
    () => buildOperationalWorkflowInputs({ gateId: "G12" }, "DEL"),
    /Complete the gate flight/,
  );
  assert.throws(
    () => buildOperationalWorkflowInputs({
      gateFlight: "AA101",
      gateId: "G12",
      gateStart: "23:00",
      gateEnd: "01:00",
    }, "DEL"),
    /same day/,
  );
  assert.throws(
    () => buildOperationalWorkflowInputs({
      gateFlight: "AA101",
      gateId: "G12",
      gateStart: "09:00",
      gateEnd: "10:00",
    }, "KJFK"),
    /three-letter airport/,
  );
});

test("rejects staff checks without existing staff and complete time context", () => {
  assert.throws(
    () => buildOperationalWorkflowInputs({
      staffIds: ["STAFF-1"],
      staffDate: "2026-07-14",
      staffStart: "09:00",
    }, "JFK"),
    /Select staff and provide a date/,
  );
});

test("runway options require actual object records with a code", () => {
  assert.deepEqual(
    getAirportRunwayOptions({
      runways: [
        { code: "09L", status: "UNKNOWN" },
        { status: "AVAILABLE" },
        null,
        "09R",
      ],
    }),
    [{ code: "09L", status: "UNKNOWN" }],
  );
});
