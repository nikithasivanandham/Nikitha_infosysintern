import assert from "node:assert/strict";
import test from "node:test";

import { getCachedFlightRisk } from "./flightRiskCache.js";

test("duplicate flight assessments share an in-flight request and cached result", async () => {
  let calls = 0;
  let resolveRequest;
  const identity = [
    "HYD",
    "fingerprint-a",
    "live",
    "current",
    "arrival",
    "source-a",
    "flight-a",
  ];
  const load = () => {
    calls += 1;
    return new Promise((resolve) => {
      resolveRequest = resolve;
    });
  };

  const first = getCachedFlightRisk(identity, load);
  const duplicate = getCachedFlightRisk(identity, load);
  assert.equal(first, duplicate);
  await Promise.resolve();
  resolveRequest({ risk_score: 30 });
  assert.deepEqual(await first, { risk_score: 30 });
  assert.deepEqual(await getCachedFlightRisk(identity, load), { risk_score: 30 });
  assert.equal(calls, 1);
});

test("flight assessment cache separates airports, snapshots and directions", async () => {
  const base = ["HYD", "fingerprint-a", "live", "current", "arrival", "source-a", "flight-a"];
  const variants = [
    ["DEL", ...base.slice(1)],
    ["HYD", "fingerprint-b", ...base.slice(2)],
    ["HYD", "fingerprint-a", "live", "current", "departure", "source-a", "flight-a"],
  ];
  const results = await Promise.all([
    getCachedFlightRisk(base, async () => "arrival-a"),
    ...variants.map((identity) => getCachedFlightRisk(identity, async () => identity[0] + identity[1] + identity[4])),
  ]);

  assert.equal(new Set(results).size, results.length);
});
