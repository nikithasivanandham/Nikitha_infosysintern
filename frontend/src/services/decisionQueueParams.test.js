import assert from "node:assert/strict";
import test from "node:test";

import {
  buildDecisionQueueParams,
  DECISION_HISTORY_PAGE_SIZE,
  DECISION_QUEUE_PAGE_SIZE,
} from "./decisionQueueParams.js";

test("queue requests carry active filters and bounded pagination", () => {
  const params = buildDecisionQueueParams({
    page: 2,
    historyPage: 3,
    filters: {
      airport: "DEL",
      severity: "critical,high",
      status: "",
      flight_number: "AI101",
      issue_type: "flight_delay",
      analysis_date: "2026-11-21",
      sort_by: "freshness",
    },
  });

  assert.deepEqual(params, {
    view: "active",
    page: 2,
    page_size: 15,
    history_page: 3,
    history_page_size: 10,
    airport: "DEL",
    severity: "critical,high",
    flight_number: "AI101",
    issue_type: "flight_delay",
    analysis_date: "2026-11-21",
    sort_by: "freshness",
  });
  assert.equal(DECISION_QUEUE_PAGE_SIZE, 15);
  assert.equal(DECISION_HISTORY_PAGE_SIZE, 10);
});

test("history requests are separate from active cases and omit blank filters", () => {
  const params = buildDecisionQueueParams({
    view: "history",
    page: 4,
    filters: { airport: "", severity: "", status: "APPROVED" },
  });

  assert.equal(params.view, "history");
  assert.equal(params.page, 4);
  assert.equal(params.status, "APPROVED");
  assert.equal("airport" in params, false);
  assert.equal("severity" in params, false);
});
