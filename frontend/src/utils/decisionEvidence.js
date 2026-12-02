export function getPredictionExplanationCaption(method) {
  if (method === "shap") {
    return "Classifier SHAP contributions explain the classifier raw score, not the calibrated probability or delay-minute regressor.";
  }
  if (method === "lightgbm_pred_contrib") {
    return "Classifier LightGBM contributions explain the classifier raw score, not the calibrated probability or delay-minute regressor.";
  }
  return "Classifier contributions; the explanation method is unavailable.";
}

export function getPredictionExplanationLabel(method) {
  if (method === "shap") return "SHAP explanation factors";
  if (method === "lightgbm_pred_contrib") {
    return "LightGBM feature contributions (not SHAP)";
  }
  return "Feature contributions (explanation method unavailable)";
}

export function getRealWorldEligibilityLabel(value) {
  if (value === true) return "Yes";
  if (value === false) return "No";
  return "Unknown";
}

export function getRuleEvaluationDisplay(rule) {
  const evaluated = rule?.evaluation_status === "EVALUATED";
  const notEvaluated = rule?.evaluation_status === "NOT_EVALUATED";
  const triggered = evaluated && rule?.triggered === true;

  return {
    evaluated,
    triggered,
    severity: evaluated
      ? String(rule?.severity || "UNKNOWN").toUpperCase()
      : "UNKNOWN",
    label: !evaluated
      ? notEvaluated
        ? "Not evaluated"
        : "Unknown"
      : triggered
        ? "Rule triggered"
        : "Rule not triggered",
  };
}

export function getRuleEvaluationSummary(rules) {
  const summary = {
    triggered: 0,
    evaluatedNotTriggered: 0,
    notEvaluated: 0,
    unknownEvaluation: 0,
    unknownSeverity: 0,
  };

  if (!Array.isArray(rules)) {
    return summary;
  }

  for (const rule of rules) {
    if (!rule || typeof rule !== "object" || Array.isArray(rule)) {
      continue;
    }

    const display = getRuleEvaluationDisplay(rule);
    if (display.severity === "UNKNOWN") {
      summary.unknownSeverity += 1;
    }

    if (rule.evaluation_status === "EVALUATED") {
      if (rule.triggered === true) {
        summary.triggered += 1;
      } else {
        summary.evaluatedNotTriggered += 1;
      }
    } else if (rule.evaluation_status === "NOT_EVALUATED") {
      summary.notEvaluated += 1;
    } else {
      summary.unknownEvaluation += 1;
    }
  }

  return summary;
}

export function getRunwayMetadataReason(ruleId, metadata) {
  if (
    ruleId !== "RULE-003" ||
    !metadata ||
    typeof metadata !== "object" ||
    Array.isArray(metadata) ||
    typeof metadata.reason !== "string" ||
    !metadata.reason.trim()
  ) {
    return null;
  }

  return metadata.reason;
}
