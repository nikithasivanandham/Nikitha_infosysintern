import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  CheckCircle2,
  LoaderCircle,
  Play,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from "lucide-react";

import {
  analyzeAirportOperations,
  getDecisionAnalyses,
  getDecisionAudit,
} from "../services/decisionApi";
import { reviewActionProposal } from "../services/actionProposalApi";

const cardClass = "rounded-xl border border-slate-800 bg-slate-900 p-5";
const statusClass = {
  pending: "border-amber-500/30 bg-amber-500/10 text-amber-300",
  approved: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  rejected: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  not_submitted: "border-slate-700 bg-slate-800 text-slate-300",
};

function messageFrom(error, fallback) {
  const body = error.response?.data;
  const detail = body?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => item?.msg)
      .filter((message) => typeof message === "string");
    if (messages.length > 0) return messages.join(" ");
  }
  if (detail && typeof detail === "object" && typeof detail.message === "string") {
    return detail.message;
  }
  if (typeof body?.message === "string") return body.message;
  if (error.request && !error.response) {
    return "The backend did not return a readable response. Check that the API is running and its CORS origin is allowed.";
  }
  return error.message || fallback;
}

function Stat({ label, value }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950 p-4">
      <p className="text-xs text-slate-400">{label}</p>
      <p className="mt-2 text-2xl font-bold text-white">{value ?? 0}</p>
    </div>
  );
}

function DecisionCard({ analysis, reviewer, comments, setComments, reviewingId, onReview }) {
  const findings = new Map(analysis.findings.map((item) => [item.finding_id, item]));
  const diagnostics = analysis.diagnostics || {};
  const ageSeconds = diagnostics.snapshot_age_seconds;
  const rejectedRows = diagnostics.rejected_rows_by_reason || {};
  const dataIssues = diagnostics.rule_data_issues || {};
  const reasonRows = Object.entries(rejectedRows).filter(([, count]) => count > 0);
  const issueRows = Object.entries(dataIssues).filter(([, count]) => count > 0);
  const outcomeLabels = {
    FINDINGS: "Findings identified",
    NO_FINDINGS: "Valid analysis · no findings",
    INSUFFICIENT_EVIDENCE: "Insufficient evidence",
    PROVIDER_UNAVAILABLE: "Provider unavailable",
  };
  return (
    <article className="space-y-4 rounded-xl border border-slate-800 bg-slate-950 p-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="font-semibold text-white">{analysis.airport} · {analysis.status}</h3>
          <p className="mt-1 break-all font-mono text-xs text-slate-500">{analysis.workflow_id}</p>
          <p className="mt-1 text-xs text-slate-400">
            {analysis.evaluated_at} · {analysis.cache_status} cache · {analysis.data_mode} data · {analysis.analysis_mode || "current"} analysis
          </p>
        </div>
        <span className="rounded-full border border-cyan-500/30 bg-cyan-500/10 px-3 py-1 text-xs text-cyan-200">
          {analysis.recommendations.length} recommendation(s)
        </span>
      </header>

      <div className="rounded-lg border border-slate-800 bg-slate-900 p-3 text-xs text-slate-300">
        <p className="font-semibold text-white">
          {outcomeLabels[diagnostics.outcome] || "Analysis diagnostics"}
        </p>
        <p className="mt-1 text-slate-400">
          Snapshot: {diagnostics.snapshot_source || "unknown"}
          {Number.isFinite(ageSeconds) && ` · ${Math.floor(ageSeconds / 60)}m ${Math.floor(ageSeconds % 60)}s old`}
          {` · provider ${diagnostics.provider_status || "unknown"}`}
          {` · model ${analysis.model_status || "unknown"}`}
        </p>
        <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
          <span>Arrivals: {diagnostics.arrivals_analyzed ?? 0}/{diagnostics.arrivals_received ?? 0}</span>
          <span>Departures: {diagnostics.departures_analyzed ?? 0}/{diagnostics.departures_received ?? 0}</span>
          <span>Gate records: {diagnostics.gate_records_analyzed ?? 0}</span>
          <span>Rules: {diagnostics.rules_evaluated ?? analysis.rules_evaluated ?? 0}</span>
          <span>Findings: {diagnostics.findings_count ?? analysis.findings.length}</span>
          <span>Recommendations: {diagnostics.recommendations_count ?? analysis.recommendations.length}</span>
          <span>Invalid rows: {diagnostics.invalid_rows ?? 0}</span>
          <span>Bounded out: {diagnostics.bounded_out_rows ?? 0}</span>
          <span>Stale rows: {diagnostics.stale_rows ?? 0}</span>
        </div>
        {(reasonRows.length > 0 || issueRows.length > 0) && (
          <details className="mt-2 border-t border-slate-800 pt-2">
            <summary className="cursor-pointer text-slate-300">Row validation details</summary>
            <div className="mt-2 grid gap-2 sm:grid-cols-2">
              {reasonRows.length > 0 && (
                <div>
                  <p className="font-semibold text-slate-200">Rows rejected</p>
                  <ul className="mt-1 list-disc pl-5 text-rose-200">
                    {reasonRows.map(([reason, count]) => (
                      <li key={reason}>{reason.replaceAll("_", " ")}: {count}</li>
                    ))}
                  </ul>
                </div>
              )}
              {issueRows.length > 0 && (
                <div>
                  <p className="font-semibold text-slate-200">Rule data issues (row retained)</p>
                  <ul className="mt-1 list-disc pl-5 text-amber-200">
                    {issueRows.map(([reason, count]) => (
                      <li key={reason}>{reason.replaceAll("_", " ")}: {count}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </details>
        )}
        {(diagnostics.insufficient_evidence_reasons || []).length > 0 && (
          <ul className="mt-2 list-disc space-y-1 pl-5 text-amber-200">
            {diagnostics.insufficient_evidence_reasons.map((item, index) => (
              <li key={`${index}-${item}`}>{item}</li>
            ))}
          </ul>
        )}
      </div>

      {analysis.analysis_mode && analysis.analysis_mode !== "current" && (
        <p role="status" className="rounded-lg border border-amber-500/30 bg-amber-950/40 p-3 text-xs text-amber-200">
          {analysis.analysis_mode === "retrospective"
            ? "Retrospective analysis: stale evidence is shown for history only and cannot support current operational recommendations."
            : "Mixed-time analysis: review each evidence timestamp; stale evidence cannot support current operational recommendations."}
          {analysis.provider_retrieved_at && ` Provider snapshot retrieved ${analysis.provider_retrieved_at}.`}
        </p>
      )}

      {analysis.errors.map((item, index) => (
        <p key={`${item.code}-${index}`} className="rounded-lg bg-amber-950/60 p-3 text-xs text-amber-200">
          {item.code}: {item.message}
        </p>
      ))}
      {analysis.missing_information.length > 0 && (
        <details className="rounded-lg border border-amber-500/20 p-3">
          <summary className="cursor-pointer text-sm text-amber-200">
            Missing or limited information ({analysis.missing_information.length})
          </summary>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-slate-300">
            {analysis.missing_information.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}
          </ul>
        </details>
      )}

      <div className="space-y-3">
        {analysis.recommendations.length === 0 && (
          <p className="rounded-lg bg-slate-900 p-4 text-sm text-slate-300">
            {diagnostics.outcome === "NO_FINDINGS"
              ? "Fresh operational records were analyzed; no configured rule met its finding threshold."
              : diagnostics.outcome === "PROVIDER_UNAVAILABLE"
                ? "No provider snapshot was available. No findings or recommendations were fabricated."
                : diagnostics.outcome === "INSUFFICIENT_EVIDENCE"
                  ? "The available evidence was insufficient for current operational findings or recommendations."
                  : "No evidence-supported recommendations were produced. The analysis is retained for review."}
          </p>
        )}
        {analysis.recommendations.map((recommendation) => {
          const finding = findings.get(recommendation.finding_id);
          const status = recommendation.approval_status || "not_submitted";
          const canReview = reviewer
            && recommendation.validation_status === "validated"
            && status === "pending";
          return (
            <section key={recommendation.decision_id} className="space-y-3 rounded-lg border border-slate-800 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h4 className="font-semibold text-white">{recommendation.decision_title}</h4>
                  <p className="mt-1 text-xs text-slate-400">
                    {recommendation.operational_category.replaceAll("_", " ")} · {recommendation.severity.toUpperCase()} severity
                    {recommendation.affected_flights.length > 0 && ` · ${recommendation.affected_flights.join(", ")}`}
                  </p>
                </div>
                <span className={`rounded-full border px-3 py-1 text-xs ${statusClass[status] || statusClass.not_submitted}`}>
                  {status.replaceAll("_", " ").toUpperCase()}
                </span>
              </div>

              {recommendation.proposal_reused && (
                <p role="status" className="rounded-lg border border-cyan-500/30 bg-cyan-950/40 p-2 text-xs text-cyan-200">
                  Reused an existing proposal
                  {recommendation.reused_from_analysis_id && ` from analysis ${recommendation.reused_from_analysis_id}`}.
                </p>
              )}
              <p className="text-sm leading-6 text-slate-300">{recommendation.problem_description}</p>
              <div className="rounded-lg bg-slate-900 p-3">
                <p className="text-xs font-semibold uppercase tracking-wide text-cyan-300">Proposed advisory action</p>
                <p className="mt-1 text-sm text-slate-200">{recommendation.proposed_action}</p>
              </div>
              <div className="grid gap-3 md:grid-cols-2">
                <div>
                  <p className="text-xs font-semibold text-slate-300">Alternatives</p>
                  <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-slate-400">
                    {recommendation.alternatives.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}
                  </ul>
                </div>
                <div>
                  <p className="text-xs font-semibold text-slate-300">Expected benefit</p>
                  <p className="mt-1 text-xs text-slate-400">{recommendation.expected_benefit}</p>
                  <p className="mt-2 text-xs font-semibold text-slate-300">Potential consequences</p>
                  <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-slate-400">
                    {recommendation.potential_consequences.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}
                  </ul>
                </div>
              </div>

              <details className="rounded-lg border border-slate-800 p-3">
                <summary className="cursor-pointer text-sm text-cyan-200">Evidence, rules, constraints, and uncertainty</summary>
                <div className="mt-3 space-y-3 text-xs text-slate-300">
                  {finding && (
                    <div className="rounded bg-slate-900 p-3">
                      <p className="font-semibold">{finding.rule_id} · v{finding.rule_version}</p>
                      <p className="mt-1">{finding.explanation}</p>
                    </div>
                  )}
                  {(finding?.evidence || []).map((evidence) => (
                    <div key={evidence.evidence_id} className="rounded bg-slate-900 p-3">
                      <p className="font-semibold">{evidence.provider} · {evidence.stale ? "STALE" : "Freshness available"}</p>
                      <p className="mt-1 break-all text-slate-400">
                        Retrieved {evidence.retrieved_at || "unknown"} · observed {evidence.observed_at || "unknown"} · {evidence.cached ? "cached" : "not cached"}
                      </p>
                      <pre className="mt-2 overflow-auto whitespace-pre-wrap break-words text-[11px] text-slate-400">
                        {JSON.stringify(evidence.facts, null, 2)}
                      </pre>
                      {evidence.limitations.map((item, index) => <p key={`${index}-${item}`} className="mt-1 text-amber-200">{item}</p>)}
                    </div>
                  ))}
                  <p><strong>Explanation:</strong> {recommendation.explanation}</p>
                  <p><strong>Confidence:</strong> {recommendation.confidence.toUpperCase()} — {recommendation.confidence_basis}</p>
                  {recommendation.assumptions.length > 0 && <p><strong>Assumptions:</strong> {recommendation.assumptions.join("; ")}</p>}
                  {recommendation.missing_information.length > 0 && <p><strong>Missing:</strong> {recommendation.missing_information.join("; ")}</p>}
                  <p><strong>Evidence references:</strong> {recommendation.evidence_refs.join(", ") || "None"}</p>
                  <p className="text-amber-200">{recommendation.safety_constraints.join(" ")}</p>
                </div>
              </details>

              {canReview && (
                <div className="border-t border-slate-800 pt-3">
                  <label className="block text-xs text-slate-400" htmlFor={`decision-comment-${recommendation.decision_id}`}>
                    Human review comment
                    <textarea
                      id={`decision-comment-${recommendation.decision_id}`}
                      value={comments[recommendation.decision_id] || ""}
                      onChange={(event) => setComments((previous) => ({
                        ...previous,
                        [recommendation.decision_id]: event.target.value,
                      }))}
                      rows={2}
                      maxLength={500}
                      className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 p-2 text-white"
                    />
                  </label>
                  <div className="mt-2 flex gap-2">
                    <button type="button" onClick={() => onReview(recommendation, "approved")} disabled={reviewingId === recommendation.decision_id} className="flex items-center gap-2 rounded-lg bg-emerald-700 px-3 py-2 text-sm disabled:opacity-50">
                      <CheckCircle2 size={16} /> Approve advisory
                    </button>
                    <button type="button" onClick={() => onReview(recommendation, "rejected")} disabled={reviewingId === recommendation.decision_id} className="flex items-center gap-2 rounded-lg bg-rose-800 px-3 py-2 text-sm disabled:opacity-50">
                      <XCircle size={16} /> Reject
                    </button>
                  </div>
                </div>
              )}
              {!reviewer && status === "pending" && (
                <p className="text-xs text-amber-200">Read-only: only an authorized administrator can review this proposal.</p>
              )}
              {recommendation.review_comment && (
                <p className="text-xs text-slate-400">Reviewer note: {recommendation.review_comment}</p>
              )}
            </section>
          );
        })}
      </div>
    </article>
  );
}

export default function DecisionAgentPanel({ userRole }) {
  const [airport, setAirport] = useState("DEL");
  const [analyses, setAnalyses] = useState([]);
  const [overview, setOverview] = useState(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [comments, setComments] = useState({});
  const [reviewingId, setReviewingId] = useState(null);
  const [auditAnalysisId, setAuditAnalysisId] = useState(null);
  const [audit, setAudit] = useState([]);
  const [auditError, setAuditError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const response = await getDecisionAnalyses();
      setAnalyses(response.analyses);
      setOverview(response.overview);
    } catch (requestError) {
      setError(messageFrom(requestError, "Unable to load Decision Agent analyses."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function analyze(event) {
    event.preventDefault();
    setError("");
    setRunning(true);
    try {
      const response = await analyzeAirportOperations(airport);
      setAirport(response.airport);
      await load();
    } catch (requestError) {
      setError(messageFrom(requestError, "Airport operations analysis failed."));
    } finally {
      setRunning(false);
    }
  }

  async function review(recommendation, decision) {
    const comment = comments[recommendation.decision_id] || "";
    if (comment.trim().length < 3) {
      setError("Add a review comment of at least 3 characters.");
      return;
    }
    setError("");
    setReviewingId(recommendation.decision_id);
    try {
      await reviewActionProposal(
        recommendation.decision_id,
        decision,
        comment,
        recommendation.version
      );
      setComments((previous) => ({ ...previous, [recommendation.decision_id]: "" }));
      await load();
    } catch (requestError) {
      setError(messageFrom(requestError, "Decision review failed."));
    } finally {
      setReviewingId(null);
    }
  }

  async function showAudit(analysisId) {
    setAuditError("");
    setAuditAnalysisId(analysisId);
    try {
      setAudit(await getDecisionAudit(analysisId));
    } catch (requestError) {
      setAuditError(messageFrom(requestError, "Unable to load the audit trail."));
      setAudit([]);
    }
  }

  function renderAnalysis(analysis) {
    return (
      <div key={analysis.workflow_id} className="space-y-3">
        <DecisionCard
          analysis={analysis}
          reviewer={userRole === "admin"}
          comments={comments}
          setComments={setComments}
          reviewingId={reviewingId}
          onReview={review}
        />
        <button type="button" onClick={() => showAudit(analysis.workflow_id)} className="flex items-center gap-2 text-xs text-cyan-300 hover:text-cyan-200">
          <ShieldCheck size={15} /> View audit history
        </button>
        {auditAnalysisId === analysis.workflow_id && (
          <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
            {auditError && <p role="alert" className="text-sm text-rose-300">{auditError}</p>}
            {audit.length === 0 && !auditError && <p className="text-xs text-slate-400">No audit records returned.</p>}
            {audit.map((item, index) => (
              <p key={`${item.resource_id}-${index}`} className="border-b border-slate-800 py-2 text-xs text-slate-300">
                {item.created_at} · {item.action} · {item.user_id} · {item.resource_type}
              </p>
            ))}
          </div>
        )}
      </div>
    );
  }

  return (
    <section className="space-y-5">
      <div className={cardClass}>
        <div className="flex items-start gap-3">
          <div className="rounded-lg bg-cyan-400/10 p-2 text-cyan-300"><Activity size={20} /></div>
          <div>
            <h3 className="font-semibold text-white">Airport Operations Decision Agent</h3>
            <p className="mt-1 text-sm text-slate-400">
              Analyze the cached Cirium airport board, optional current weather, and application-local records. OpenSky is not requested.
            </p>
          </div>
        </div>
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <Stat label="Decisions" value={overview?.total_decisions} />
          <Stat label="Pending review" value={overview?.pending_review} />
          <Stat label="High-severity findings" value={overview?.high_severity_findings} />
          <Stat label="Approved" value={overview?.approved_decisions} />
          <Stat label="Rejected" value={overview?.rejected_decisions} />
        </div>
        <p className="mt-3 text-xs text-slate-500">Last analysis: {overview?.last_analysis_at || "No analysis yet"}</p>
        <form onSubmit={analyze} className="mt-4 flex flex-wrap items-end gap-3">
          <label className="min-w-[220px] flex-1 text-xs text-slate-400">
            Airport (IATA / ICAO)
            <input
              value={airport}
              onChange={(event) => setAirport(event.target.value.toUpperCase())}
              maxLength={4}
              pattern="[A-Za-z]{3,4}"
              required
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
              placeholder="DEL, HYD, VGA, VTZ"
            />
          </label>
          <button type="submit" disabled={running} className="flex items-center gap-2 rounded-lg bg-cyan-600 px-4 py-2 font-semibold text-white disabled:opacity-50">
            {running ? <LoaderCircle size={17} className="animate-spin" /> : <Play size={17} />}
            {running ? "Analyzing operations…" : "Analyze operations"}
          </button>
          <button type="button" onClick={load} disabled={loading} className="flex items-center gap-2 rounded-lg border border-slate-700 px-4 py-2 text-sm text-slate-300 disabled:opacity-50">
            <RefreshCw size={16} className={loading ? "animate-spin" : ""} /> Refresh
          </button>
        </form>
        <p className="mt-3 text-xs text-amber-200">
          {`AI-generated operational decision support. Human review required. Not an ATC clearance or operational authorization.`}
        </p>
        {error && <p role="alert" className="mt-3 rounded-lg bg-rose-950 p-3 text-sm text-rose-200">{error}</p>}
      </div>

      {loading ? (
        <div className="flex items-center justify-center gap-2 py-8 text-slate-400"><LoaderCircle className="animate-spin" /> Loading decisions…</div>
      ) : analyses.length === 0 ? (
        <div className={cardClass}><p className="text-sm text-slate-400">No saved Decision Agent analyses.</p></div>
      ) : (
        <div className="space-y-4">
          <div className="space-y-3">
            <h2 className="text-lg font-semibold text-white">Latest analysis</h2>
            {renderAnalysis(analyses[0])}
          </div>
          {analyses.length > 1 && (
            <details className="rounded-xl border border-slate-800 bg-slate-900 p-4">
              <summary className="cursor-pointer font-semibold text-slate-200">
                Historical analyses ({analyses.length - 1})
              </summary>
              <div className="mt-4 space-y-4">
                {analyses.slice(1).map(renderAnalysis)}
              </div>
            </details>
          )}
        </div>
      )}
    </section>
  );
}
