import assert from "node:assert/strict";
import test from "node:test";

import {
  clearAIDecisionsState,
  getAIDecisionsView,
  saveAIDecisionsView,
} from "./aiDecisionsState.js";

test("AI Decisions view is retained by authenticated session and isolated", () => {
  clearAIDecisionsState();
  const view = {
    airport: "DEL",
    workflow: { workflow_id: "workflow-1" },
  };

  saveAIDecisionsView("session-1", view);

  assert.equal(getAIDecisionsView("session-1"), view);
  assert.equal(getAIDecisionsView("session-2"), null);

  clearAIDecisionsState("session-1");
  assert.equal(getAIDecisionsView("session-1"), null);
});
