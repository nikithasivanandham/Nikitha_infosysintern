import assert from "node:assert/strict";
import test from "node:test";

import { getGateRequestLabel } from "./decisionPresentation.js";

test("null gate requests render explicit unavailable flight and gate values", () => {
  assert.equal(getGateRequestLabel(null), "Flight unknown · Gate unknown");
});
