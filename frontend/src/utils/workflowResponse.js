function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function records(value) {
  return Array.isArray(value) ? value.filter(isRecord) : [];
}

function strings(value) {
  return Array.isArray(value)
    ? value.filter((item) => typeof item === "string")
    : [];
}

function statusCounts(items, getStatus) {
  const counts = {};
  for (const item of items) {
    const status = getStatus(item);
    counts[status] = (counts[status] || 0) + 1;
  }
  return counts;
}

export function summarizeResourceEvidence(resourceResult, affectedFlights = []) {
  const rows = (key) =>
    Array.isArray(resourceResult?.[key])
      ? resourceResult[key].filter(isRecord)
      : [];
  const gates = rows("gate_assessments");
  const permissions = rows("permission_assessments");
  const runways = rows("runway_assessments");
  const staff = rows("staff_assessments");
  const flightKeys = new Set(
    affectedFlights.map((flight) =>
      String(flight || "").toUpperCase().replace(/[^A-Z0-9]/g, ""),
    ),
  );
  const gateStatus = (item) => {
    return String(item.status || "unknown").toLowerCase();
  };
  const scopeCounts = (flightKey) => {
    const scoped = (items) =>
      flightKey === null
        ? items
        : items.filter(
            (item) =>
              String(item.flight_number || "")
                .toUpperCase()
                .replace(/[^A-Z0-9]/g, "") === flightKey,
          );
    return {
      gate: statusCounts(scoped(gates), gateStatus),
      gate_assignment: statusCounts(
        scoped(gates),
        (item) => (item.assigned_gate ? "reported" : "missing"),
      ),
      runway:
        flightKey === null
          ? statusCounts(runways, (item) =>
              String(item.status || "unknown").toLowerCase(),
            )
          : {},
      staff:
        flightKey === null
          ? statusCounts(staff, (item) =>
              String(item.status || "unknown").toLowerCase(),
            )
          : {},
      permission: statusCounts(
        scoped(permissions),
        (item) => String(item.status || "unavailable").toLowerCase(),
      ),
    };
  };
  const conflicts = rows("conflicts");
  const relatedConflicts = conflicts.filter((item) =>
    Array.isArray(item.affected_flights) &&
    item.affected_flights.some((flight) =>
      flightKeys.has(String(flight || "").toUpperCase().replace(/[^A-Z0-9]/g, "")),
    ),
  ).length;

  return {
    airport_wide: scopeCounts(null),
    affected_flights: Object.fromEntries(
      affectedFlights.map((flight) => [
        String(flight).toUpperCase(),
        scopeCounts(String(flight).toUpperCase().replace(/[^A-Z0-9]/g, "")),
      ]),
    ),
    related_conflicts: relatedConflicts,
    airport_wide_conflicts: conflicts.length,
  };
}

export function getWorkflowStatusLabel(value) {
  if (typeof value !== "string" || !value.trim()) {
    return "Unknown";
  }

  const status = value.trim().toLowerCase();
  const knownLabels = {
    fallback_planning_used_pending_review:
      "Fallback planning · pending review",
    planning_completed_pending_review: "Planning completed · pending review",
    planning_degraded_research_pending_review:
      "Planning degraded · research pending review",
  };

  if (Object.prototype.hasOwnProperty.call(knownLabels, status)) {
    return knownLabels[status];
  }

  return status
    .replace(/_/g, " ")
    .replace(/\b[a-z]/g, (letter) => letter.toUpperCase());
}

export function normalizeWorkflowResponse(value) {
  if (!isRecord(value)) {
    throw new TypeError("Workflow response must be an object.");
  }

  const inputData = isRecord(value.input_data) ? value.input_data : {};
  const analysisResult = isRecord(value.analysis_result)
    ? value.analysis_result
    : null;
  const decisionContext = isRecord(value.decision_context)
    ? {
        ...value.decision_context,
        missing_information: strings(value.decision_context.missing_information),
        airport_wide_evidence_gaps: strings(
          value.decision_context.airport_wide_evidence_gaps,
        ),
        finding_counts: isRecord(value.decision_context.finding_counts)
          ? value.decision_context.finding_counts
          : {},
        operational_resources: isRecord(
          value.decision_context.operational_resources,
        )
          ? value.decision_context.operational_resources
          : {},
      }
    : null;
  const ruleResults = records(value.rule_results).map((flightResult) => ({
    ...flightResult,
    results: records(flightResult.results),
  }));

  return {
    ...value,
    input_data: inputData,
    research_result: isRecord(value.research_result)
      ? value.research_result
      : null,
    planning_result: isRecord(value.planning_result)
      ? value.planning_result
      : null,
    gate_result: isRecord(value.gate_result) ? value.gate_result : null,
    resource_result: isRecord(value.resource_result)
      ? {
          ...value.resource_result,
          gate_assessments: records(value.resource_result.gate_assessments),
          runway_assessments: records(value.resource_result.runway_assessments),
          staff_assessments: records(value.resource_result.staff_assessments),
          permission_assessments: records(value.resource_result.permission_assessments),
          conflicts: records(value.resource_result.conflicts),
          shortages: records(value.resource_result.shortages),
          missing_information: strings(value.resource_result.missing_information),
          resource_summary: isRecord(value.resource_result.resource_summary)
            ? value.resource_result.resource_summary
            : summarizeResourceEvidence(
                value.resource_result,
                Array.isArray(inputData.affected_flights)
                  ? inputData.affected_flights
                  : [],
              ),
        }
      : null,
    decision_context: decisionContext,
    decision_recommendations: records(value.decision_recommendations),
    analysis_result: analysisResult
      ? {
          ...analysisResult,
          assessments: records(analysisResult.assessments).map(
            (assessment) => ({
              ...assessment,
              warnings: strings(assessment.warnings),
              top_factors: records(assessment.top_factors),
            }),
          ),
          notes: strings(analysisResult.notes),
          operational_context: isRecord(analysisResult.operational_context)
            ? analysisResult.operational_context
            : null,
        }
      : null,
    rule_results: ruleResults,
    decision: typeof value.decision === "string" ? value.decision : null,
  };
}

export function summarizeWorkflowProposals(value, workflowId) {
  const proposals = records(value).filter(
    (proposal) => proposal.workflow_id === workflowId,
  );
  const count = (predicate) => proposals.filter(predicate).length;

  return {
    total: proposals.length,
    validated: count((item) => item.validation_status === "validated"),
    pending: count((item) => item.approval_status === "pending"),
    approved: count((item) => item.approval_status === "approved"),
    rejected: count((item) => item.approval_status === "rejected"),
    notStarted: count((item) => item.execution_status === "not_started"),
  };
}

export function summarizeWorkflowRules(value) {
  const rules = records(value).flatMap((flight) => records(flight.results));
  const evaluated = rules.filter(
    (rule) => rule.evaluation_status === "EVALUATED",
  );
  const triggered = evaluated.filter((rule) => rule.triggered === true).length;
  const notTriggered = evaluated.filter((rule) => rule.triggered === false).length;

  return {
    triggered,
    evaluated: evaluated.length,
    notTriggered,
    notEvaluated: rules.length - evaluated.length,
    total: rules.length,
  };
}

export function scopeAffectedItems(items, affectedFlights, getFlightNumbers) {
  const selected = new Set(
    (Array.isArray(affectedFlights) ? affectedFlights : [])
      .map((flight) =>
        String(flight || "").toUpperCase().replace(/[^A-Z0-9]/g, ""),
      )
      .filter(Boolean),
  );
  if (selected.size === 0) return [];
  return records(items).filter((item) => {
    const values = getFlightNumbers(item);
    if (!Array.isArray(values) || values.length === 0) return false;
    return values.some((flight) =>
      selected.has(String(flight || "").toUpperCase().replace(/[^A-Z0-9]/g, "")),
    );
  });
}
