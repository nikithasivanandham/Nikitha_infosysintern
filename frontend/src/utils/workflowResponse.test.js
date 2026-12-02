import assert from "node:assert/strict";
import test from "node:test";

import {
  getWorkflowStatusLabel,
  normalizeWorkflowResponse,
  summarizeResourceEvidence,
  summarizeWorkflowProposals,
  summarizeWorkflowRules,
  scopeAffectedItems,
} from "./workflowResponse.js";

test("affected-flight scoping excludes unrelated records in single and multi-flight results", () => {
  const items = [
    { flight_number: "SG709", status: "DELAYED" },
    { flight_number: "AI101", status: "DELAYED" },
  ];
  assert.deepEqual(
    scopeAffectedItems(items, ["sg709"], (item) => [item.flight_number]),
    [items[0]],
  );
  assert.deepEqual(
    scopeAffectedItems(items, ["AI101", "SG709"], (item) => [item.flight_number]),
    items,
  );
  assert.deepEqual(
    scopeAffectedItems(items, [], (item) => [item.flight_number]),
    [],
  );
});

test("workflow status labels are readable without changing API status values", () => {
  const status = "fallback_planning_used_pending_review";
  const response = normalizeWorkflowResponse({ status });

  assert.equal(getWorkflowStatusLabel(response.status), "Fallback planning · pending review");
  assert.equal(response.status, status);
  assert.equal(getWorkflowStatusLabel(null), "Unknown");
  assert.equal(getWorkflowStatusLabel("toString"), "Tostring");
});

test("normalizes a successful workflow response", () => {
  const response = normalizeWorkflowResponse({
    workflow_id: "workflow-123",
    status: "planning_completed_pending_review",
    input_data: { airport: "DEL", affected_flights: ["AI102"] },
    planning_result: {
      status: "planning_completed_pending_review",
      proposed_steps: ["Review operational information."],
    },
    research_result: { status: "success", sources: [] },
    analysis_result: {
      status: "completed",
      assessments: [{
        flight_id: "AI102",
        delay_probability: 0.2,
        top_factors: [{ factor: "weather", impact: 0.1 }],
      }],
    },
    rule_results: [],
    gate_result: {
      available: false,
      conflicting_flights: ["AA203"],
    },
    decision_context: {
      gate_status: "conflict_recorded",
      permission_status: "not_evaluated",
    },
    decision_recommendations: [],
    decision: "HOLD",
  });

  assert.equal(response.status, "planning_completed_pending_review");
  assert.equal(response.research_result.status, "success");
  assert.equal(response.analysis_result.assessments[0].delay_probability, 0.2);
  assert.equal(response.analysis_result.assessments[0].top_factors[0].factor, "weather");
  assert.equal(response.decision, "HOLD");
  assert.equal(response.gate_result.available, false);
  assert.equal(response.decision_context.gate_status, "conflict_recorded");
  assert.deepEqual(response.decision_recommendations, []);
});

test("retains normalized Resource Agent evidence and rejects malformed collections", () => {
  const response = normalizeWorkflowResponse({
    resource_result: {
      assessment_status: "partial",
      airport_code: "DEL",
      flight_coverage: { available: 2, records_received: 2 },
      gate_assessments: [{ flight_number: "SG9613", status: "UNKNOWN" }, null],
      runway_assessments: "invalid",
      staff_assessments: [{ staff_id: "STAFF-1", status: "AVAILABLE" }],
      permission_assessments: [],
      conflicts: [{ status: "POTENTIAL", description: "Recorded evidence only." }],
      missing_information: ["Runway status is unverified."],
    },
  });

  assert.equal(response.resource_result.assessment_status, "partial");
  assert.equal(response.resource_result.gate_assessments.length, 1);
  assert.deepEqual(response.resource_result.runway_assessments, []);
  assert.equal(response.resource_result.staff_assessments[0].staff_id, "STAFF-1");
  assert.deepEqual(response.resource_result.missing_information, [
    "Runway status is unverified.",
  ]);
});

test("resource summaries distinguish affected-flight counts from airport-wide evidence", () => {
  const resourceResult = {
    gate_assessments: [
      { flight_number: "SG9613", status: "UNKNOWN", assigned_gate: null },
      { flight_number: "AI1001", status: "UNKNOWN", assigned_gate: "A1" },
      { flight_number: "AI1002", status: "NOT_EVALUATED", assigned_gate: null },
      ...Array.from({ length: 453 }, (_, index) => ({
        flight_number: `AI${index + 2000}`,
        status: "UNKNOWN",
        assigned_gate: null,
      })),
    ],
    permission_assessments: [
      { flight_number: "SG9613", status: "missing" },
      { flight_number: "AI1001", status: "unavailable" },
    ],
    runway_assessments: [{ status: "UNKNOWN" }, { status: "STALE" }],
    staff_assessments: [{ status: "NOT_EVALUATED" }],
    conflicts: [
      { affected_flights: ["SG9613", "AI1001"], status: "CONFIRMED" },
      { affected_flights: ["AI2002"], status: "CONFIRMED" },
    ],
  };
  const summary = summarizeResourceEvidence(resourceResult, ["SG9613"]);

  assert.equal(summary.airport_wide.gate.unknown, 455);
  assert.equal(summary.airport_wide.gate_assignment.missing, 455);
  assert.equal(summary.airport_wide.gate.unknown, 455);
  assert.equal(summary.airport_wide.gate.not_evaluated, 1);
  assert.equal(summary.airport_wide.permission.missing, 1);
  assert.equal(summary.airport_wide.permission.unavailable, 1);
  assert.deepEqual(summary.affected_flights.SG9613.gate, { unknown: 1 });
  assert.deepEqual(summary.affected_flights.SG9613.gate_assignment, { missing: 1 });
  assert.deepEqual(summary.affected_flights.SG9613.permission, { missing: 1 });
  assert.equal(summary.related_conflicts, 1);
  assert.equal(summary.airport_wide_conflicts, 2);
});

test("resource snapshot identity and stale provenance survive workflow normalization", () => {
  const response = normalizeWorkflowResponse({
    input_data: { airport: "DEL", affected_flights: ["SG9613"] },
    resource_result: {
      snapshot_fingerprint: "f".repeat(64),
      data_freshness: {
        snapshot_status: "STALE_CACHED",
        stale: true,
        provider_retrieved_at: "2026-11-26T09:00:00+00:00",
      },
      gate_assessments: [{ flight_number: "SG9613", status: "UNKNOWN" }],
      permission_assessments: [],
    },
  });

  assert.equal(response.resource_result.snapshot_fingerprint, "f".repeat(64));
  assert.equal(response.resource_result.data_freshness.snapshot_status, "STALE_CACHED");
  assert.equal(response.resource_result.data_freshness.stale, true);
  assert.deepEqual(
    response.resource_result.resource_summary.affected_flights.SG9613.gate,
    { unknown: 1 },
  );
});

test("normalizes deterministic fallback planning and partial research responses", () => {
  const response = normalizeWorkflowResponse({
    workflow_id: "workflow-123",
    status: "planning_degraded_research_pending_review",
    input_data: { airport: "DEL", affected_flights: ["AI102"] },
    decision: null,
    planning_result: {
      status: "fallback_planning_used_pending_review",
      proposed_steps: ["Collect verified operational information."],
    },
    research_result: { status: "partial_success", sources: [] },
    analysis_result: {
      status: "disabled",
      assessments: [],
      notes: ["Analysis Agent is disabled."],
    },
    rule_results: [{
      flight_number: "AI102",
      triggered_rules: 0,
      results: [{
        rule_id: "RULE-001",
        triggered: false,
        severity: "UNKNOWN",
        evaluation_status: "NOT_EVALUATED",
      }],
    }],
  });

  assert.equal(response.planning_result.status, "fallback_planning_used_pending_review");
  assert.equal(response.research_result.status, "partial_success");
  assert.equal(response.rule_results[0].results[0].evaluation_status, "NOT_EVALUATED");
  assert.equal(response.decision, null);
  assert.equal(response.gate_result, null);
  assert.equal(response.decision_context, null);
  assert.deepEqual(response.decision_recommendations, []);
});

test("failed analysis and missing predictions or explanation factors remain renderable", () => {
  const response = normalizeWorkflowResponse({
    analysis_result: {
      status: "failed",
      assessments: [{
        flight_id: "AI102",
        status: "failed",
        delay_probability: null,
        expected_delay_minutes: null,
      }],
    },
  });

  assert.equal(response.analysis_result.status, "failed");
  assert.equal(response.analysis_result.assessments[0].delay_probability, null);
  assert.deepEqual(response.analysis_result.assessments[0].top_factors, []);
  assert.deepEqual(response.analysis_result.assessments[0].warnings, []);
});

test("missing ML predictions and SHAP factors remain explicit unavailable values", () => {
  const response = normalizeWorkflowResponse({
    analysis_result: {
      status: "completed",
      assessments: [{ flight_id: "AI102", status: "failed" }],
    },
  });
  const assessment = response.analysis_result.assessments[0];

  assert.equal(assessment.delay_probability, undefined);
  assert.equal(assessment.expected_delay_minutes, undefined);
  assert.deepEqual(assessment.top_factors, []);
});

test("unavailable analysis with no predictions uses safe empty collections", () => {
  const response = normalizeWorkflowResponse({
    analysis_result: {
      status: "unavailable",
      assessments: [],
      notes: ["The Analysis Agent could not produce predictions."],
    },
  });

  assert.equal(response.analysis_result.status, "unavailable");
  assert.deepEqual(response.analysis_result.assessments, []);
  assert.deepEqual(
    response.analysis_result.notes,
    ["The Analysis Agent could not produce predictions."],
  );
});

test("null final decisions stay null for the unavailable-decision view", () => {
  const response = normalizeWorkflowResponse({
    decision: null,
  });

  assert.equal(response.decision, null);
});

test("missing optional fields and malformed collections normalize to safe shapes", () => {
  const response = normalizeWorkflowResponse({
    input_data: null,
    planning_result: [],
    analysis_result: {
      assessments: { unexpected: true },
      notes: null,
    },
    rule_results: { unexpected: true },
  });

  assert.deepEqual(response.input_data, {});
  assert.equal(response.planning_result, null);
  assert.deepEqual(response.analysis_result.assessments, []);
  assert.deepEqual(response.analysis_result.notes, []);
  assert.deepEqual(response.rule_results, []);
  assert.equal(response.research_result, null);
  assert.equal(response.decision, null);
});

test("empty action proposals produce a zero-count summary", () => {
  assert.deepEqual(summarizeWorkflowProposals([], "workflow-123"), {
    total: 0,
    validated: 0,
    pending: 0,
    approved: 0,
    rejected: 0,
    notStarted: 0,
  });
});

test("proposal summary counts only the requested workflow and preserves lifecycle states", () => {
  const proposals = [
    {
      workflow_id: "workflow-123",
      validation_status: "validated",
      approval_status: "pending",
      execution_status: "not_started",
    },
    {
      workflow_id: "workflow-123",
      validation_status: "failed",
      approval_status: "rejected",
      execution_status: "not_started",
    },
    {
      workflow_id: "workflow-other",
      validation_status: "validated",
      approval_status: "approved",
      execution_status: "not_started",
    },
  ];

  assert.deepEqual(summarizeWorkflowProposals(proposals, "workflow-123"), {
    total: 2,
    validated: 1,
    pending: 1,
    approved: 0,
    rejected: 1,
    notStarted: 2,
  });
});

test("rule summary never counts unevaluated rules as passed", () => {
  assert.deepEqual(summarizeWorkflowRules([
    {
      results: [
        { evaluation_status: "EVALUATED", triggered: true },
        { evaluation_status: "EVALUATED", triggered: false },
        { evaluation_status: "NOT_EVALUATED", triggered: false },
        { evaluation_status: null, triggered: false },
      ],
    },
    null,
  ]), {
    triggered: 1,
    evaluated: 2,
    notTriggered: 1,
    notEvaluated: 2,
    total: 4,
  });
});

test("rule summary safely handles absent and malformed rule results", () => {
  assert.deepEqual(summarizeWorkflowRules(null), {
    triggered: 0,
    evaluated: 0,
    notTriggered: 0,
    notEvaluated: 0,
    total: 0,
  });
  assert.deepEqual(summarizeWorkflowRules([{ results: "invalid" }]), {
    triggered: 0,
    evaluated: 0,
    notTriggered: 0,
    notEvaluated: 0,
    total: 0,
  });
});

test("retrieved workflow responses retain their existing response fields", () => {
  const response = normalizeWorkflowResponse({
    id: 85,
    workflow_id: "workflow-123",
    created_at: "2026-11-25T12:35:58Z",
    updated_at: "2026-11-25T12:36:05Z",
    input_data: { airport: "DEL" },
  });

  assert.equal(response.id, 85);
  assert.equal(response.workflow_id, "workflow-123");
  assert.equal(response.created_at, "2026-11-25T12:35:58Z");
  assert.deepEqual(response.input_data, { airport: "DEL" });
});

test("rejects a non-object workflow response instead of rendering a fake success", () => {
  assert.throws(
    () => normalizeWorkflowResponse(null),
    { name: "TypeError", message: "Workflow response must be an object." },
  );
});
