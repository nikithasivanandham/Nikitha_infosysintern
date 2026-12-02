import assert from "node:assert/strict";
import test from "node:test";

import {
  clearResourceManagementState,
  deriveResourceFreshness,
  getResourceAssessment,
  getResourceManagementView,
  runResourceAssessmentOnce,
  saveResourceAssessment,
  saveResourceManagementView,
} from "./resourceManagementState.js";

test("resource assessments are isolated by session, airport, and data mode", () => {
  clearResourceManagementState();
  const result = { airport_code: "DEL", data_mode: "live" };
  saveResourceAssessment("session-a", "del", "live", result);

  assert.equal(getResourceAssessment("session-a", "DEL", "live").result, result);
  assert.equal(getResourceAssessment("session-a", "JFK", "live"), null);
  assert.equal(getResourceAssessment("session-b", "DEL", "live"), null);
  assert.equal(getResourceAssessment("session-a", "DEL", "synthetic"), null);
});

test("resource view and assessment state clear at logout scope", () => {
  clearResourceManagementState();
  saveResourceManagementView("session-a", { selectedAirport: "DEL" });
  saveResourceAssessment("session-a", "DEL", "live", { airport_code: "DEL" });
  saveResourceManagementView("session-b", { selectedAirport: "JFK" });

  clearResourceManagementState("session-a");
  assert.equal(getResourceManagementView("session-a"), null);
  assert.equal(getResourceAssessment("session-a", "DEL", "live"), null);
  assert.deepEqual(getResourceManagementView("session-b"), { selectedAirport: "JFK" });
});

test("resource view retains gate table filters and sorting across navigation", () => {
  clearResourceManagementState();
  const view = {
    selectedAirport: "DEL",
    result: { airport_code: "DEL" },
    gateTablePreferences: {
      search: "XY 101",
      direction: "arrival",
    },
  };

  saveResourceManagementView("session-a", view);

  assert.deepEqual(getResourceManagementView("session-a"), view);
});

test("duplicate concurrent resource assessments share one promise", async () => {
  clearResourceManagementState();
  let calls = 0;
  let resolveRequest;
  const request = () => {
    calls += 1;
    return new Promise((resolve) => {
      resolveRequest = resolve;
    });
  };

  const first = runResourceAssessmentOnce("session-a", "DEL", "live", request);
  const duplicate = runResourceAssessmentOnce("session-a", "DEL", "live", request);
  await Promise.resolve();
  assert.equal(calls, 1);
  resolveRequest({ airport_code: "DEL" });
  assert.deepEqual(await first, { airport_code: "DEL" });
  assert.deepEqual(await duplicate, { airport_code: "DEL" });
});

test("restored snapshot freshness is recalculated from provider time and TTL", () => {
  const retrievedAt = Date.parse("2026-11-27T00:00:00Z");
  const result = {
    data_freshness: {
      provider_retrieved_at: "2026-11-27T00:00:00Z",
      cache_ttl_seconds: 3600,
      snapshot_status: "FRESH_CACHED",
      stale: false,
    },
  };

  assert.equal(deriveResourceFreshness(result, retrievedAt + 1800_000).stale, false);
  const stale = deriveResourceFreshness(result, retrievedAt + 3601_000);
  assert.equal(stale.stale, true);
  assert.equal(stale.snapshot_status, "STALE_CACHED");
  assert.equal(stale.age_seconds, 3601);
  assert.equal(
    deriveResourceFreshness({
      data_freshness: {
        provider_retrieved_at: "2026-11-27T00:00:00Z",
        cache_ttl_seconds: null,
        snapshot_status: "SYNTHETIC_CACHED",
        stale: false,
      },
    }, retrievedAt + 3601_000).stale,
    false,
  );
});
