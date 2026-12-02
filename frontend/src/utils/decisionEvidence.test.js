import assert from "node:assert/strict";
import test from "node:test";

import {
  getPredictionExplanationCaption,
  getPredictionExplanationLabel,
  getRealWorldEligibilityLabel,
  getRuleEvaluationDisplay,
  getRuleEvaluationSummary,
  getRunwayMetadataReason,
} from "./decisionEvidence.js";

test("prediction attribution labels reflect the explanation method", () => {
  assert.match(getPredictionExplanationCaption("shap"), /SHAP/);
  assert.match(getPredictionExplanationCaption("lightgbm_pred_contrib"), /LightGBM/);
  assert.match(getPredictionExplanationCaption("unavailable"), /method is unavailable/);
  assert.equal(getPredictionExplanationLabel("shap"), "SHAP explanation factors");
  assert.match(getPredictionExplanationLabel("lightgbm_pred_contrib"), /not SHAP/);
  assert.match(getPredictionExplanationLabel("unavailable"), /unavailable/);
});

test("memory eligibility does not treat unknown metadata as eligible", () => {
  assert.equal(getRealWorldEligibilityLabel(true), "Yes");
  assert.equal(getRealWorldEligibilityLabel(false), "No");
  assert.equal(getRealWorldEligibilityLabel(null), "Unknown");
  assert.equal(getRealWorldEligibilityLabel(undefined), "Unknown");
});

test("rule evaluation display distinguishes all evaluation outcomes", () => {
  assert.deepEqual(
    getRuleEvaluationDisplay({
      evaluation_status: "EVALUATED",
      triggered: true,
      severity: "HIGH",
    }),
    {
      evaluated: true,
      triggered: true,
      severity: "HIGH",
      label: "Rule triggered",
    },
  );
  assert.deepEqual(
    getRuleEvaluationDisplay({
      evaluation_status: "EVALUATED",
      triggered: false,
      severity: "LOW",
    }),
    {
      evaluated: true,
      triggered: false,
      severity: "LOW",
      label: "Rule not triggered",
    },
  );
  assert.deepEqual(
    getRuleEvaluationDisplay({
      evaluation_status: "NOT_EVALUATED",
      triggered: false,
      severity: "UNKNOWN",
    }),
    {
      evaluated: false,
      triggered: false,
      severity: "UNKNOWN",
      label: "Not evaluated",
    },
  );
  assert.equal(
    getRuleEvaluationDisplay({
      evaluation_status: "NOT_EVALUATED",
      triggered: true,
    }).triggered,
    false,
  );
  assert.equal(
    getRuleEvaluationDisplay({ triggered: false }).label,
    "Unknown",
  );
});

test("rule summary separates unknown severity from unknown evaluation state", () => {
  assert.deepEqual(
    getRuleEvaluationSummary([
      {
        evaluation_status: "NOT_EVALUATED",
        severity: "UNKNOWN",
      },
      {
        evaluation_status: "EVALUATED",
        triggered: false,
        severity: "UNKNOWN",
      },
      {
        evaluation_status: "EVALUATED",
        triggered: true,
        severity: "HIGH",
      },
      {
        evaluation_status: "PENDING",
        severity: "LOW",
      },
      null,
    ]),
    {
      triggered: 1,
      evaluatedNotTriggered: 1,
      notEvaluated: 1,
      unknownEvaluation: 1,
      unknownSeverity: 3,
    },
  );
});

test("runway metadata reason is only shown on the runway result", () => {
  const metadata = { reason: "No runway specified." };

  assert.equal(getRunwayMetadataReason("RULE-003", metadata), metadata.reason);
  assert.equal(getRunwayMetadataReason("RULE-004", metadata), null);
  assert.equal(getRunwayMetadataReason("RULE-007", metadata), null);
  assert.equal(getRunwayMetadataReason("RULE-008", metadata), null);
  assert.equal(getRunwayMetadataReason("RULE-003", []), null);
});
