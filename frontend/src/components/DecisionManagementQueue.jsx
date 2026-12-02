import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock3,
  LoaderCircle,
  Play,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from "lucide-react";

import {
  analyzeAirportOperations,
  getDecisionAnalysis,
  getDecisionAudit,
  getDecisionQueue,
} from "../services/decisionApi";
import { buildDecisionQueueParams } from "../services/decisionQueueParams";
import { reviewActionProposal } from "../services/actionProposalApi";
import { getPredictionExplanationCaption } from "../utils/decisionEvidence";

const panelClass = "rounded-2xl border border-slate-800 bg-slate-900 p-5";
const statusClass = {
  PENDING: "border-amber-500/30 bg-amber-500/10 text-amber-200",
  NEEDS_REVALIDATION: "border-orange-500/30 bg-orange-500/10 text-orange-200",
  APPROVED: "border-emerald-500/30 bg-emerald-500/10 text-emerald-200",
  REJECTED: "border-rose-500/30 bg-rose-500/10 text-rose-200",
  MIXED: "border-violet-500/30 bg-violet-500/10 text-violet-200",
  NOT_SUBMITTED: "border-slate-600 bg-slate-800 text-slate-300",
};
const severityClass = {
  critical: "border-rose-500/40 bg-rose-500/10 text-rose-200",
  high: "border-orange-500/40 bg-orange-500/10 text-orange-200",
  medium: "border-amber-500/40 bg-amber-500/10 text-amber-200",
  low: "border-sky-500/40 bg-sky-500/10 text-sky-200",
};

function messageFrom(error, fallback) {
  const detail = error.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && typeof detail.message === "string") {
    return detail.message;
  }
  if (error.request && !error.response) {
    return "The decision service did not respond. Check that the backend is running.";
  }
  return error.message || fallback;
}

function formatTime(value) {
  if (!value) return "Time unavailable";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

function DecisionContextDetails({ context, predictions = [] }) {
  if (!context && predictions.length === 0) return null;
  const memories = Array.isArray(context?.historical_memories)
    ? context.historical_memories
    : [];

  return (
    <details className="mt-3 rounded-lg border border-slate-800 bg-slate-900 p-3">
      <summary className="cursor-pointer text-xs font-semibold text-cyan-200">
        Analysis, memory, and operational context
      </summary>
      {context && (
        <div className="mt-3 grid gap-2 text-xs text-slate-300 sm:grid-cols-2">
          <p>Research: {context.research_status || "unknown"}</p>
          <p>Analysis: {context.analysis_status || "unknown"} · {context.analysis_data_mode || "unknown"} input</p>
          <p>Training provenance: unconfirmed</p>
          <p>Flight-input provenance: {context.research_sources?.[0]?.provider || "unconfirmed"}</p>
          <p>Planning: {context.planning_status || "unknown"}</p>
          <p>Gate status: {context.gate_status || "unknown"}</p>
          <p>Runway status: {context.runway_status || "unknown"}</p>
          <p>Staff availability: {context.staff_availability_status || "unknown"}</p>
          <p>Short-term memory: {context.short_term_memory_status || "unknown"}</p>
          <p>Verified history: {context.historical_memory_status || "unknown"}</p>
          {context.rule_ids?.length > 0 && (
            <p className="sm:col-span-2">Applicable rules: {context.rule_ids.join(", ")}</p>
          )}
          {context.research_sources?.length > 0 && (
            <p className="sm:col-span-2">
              Research sources: {context.research_sources.map((source) => (
                `${source.provider || "unknown"} (${source.data_type || "unknown"}, retrieved ${formatTime(source.retrieved_at)})`
              )).join("; ")}
            </p>
          )}
        </div>
      )}
      {predictions.map((prediction) => (
        <article key={`${prediction.flight_id}-${prediction.prediction_timestamp}`} className="mt-3 rounded-lg border border-cyan-500/20 bg-slate-950 p-3">
          <p className="text-sm font-semibold text-slate-100">
            {prediction.flight_id} {prediction.route ? `· ${prediction.route}` : ""}
          </p>
          <p className="mt-1 text-xs text-slate-300">
            Delay probability {(prediction.delay_probability * 100).toFixed(1)}% · expected {prediction.expected_delay_minutes} min · {prediction.risk_level} risk
          </p>
          <p className="mt-1 text-[11px] text-slate-500">
            {prediction.explanation_method || "Explanation unavailable"} · {prediction.input_data_mode || "unknown"} input · {prediction.source_provenance || "unconfirmed"} provenance · {formatTime(prediction.prediction_timestamp)}
          </p>
          {context?.analysis_limitations && (
            <p className="mt-2 text-xs text-amber-200">{context.analysis_limitations}</p>
          )}
          {prediction.top_factors?.length > 0 && (
            <div className="mt-2">
              <p className="text-[11px] text-slate-500">
                {getPredictionExplanationCaption(prediction.explanation_method)}
              </p>
              <ul className="mt-1 space-y-1 text-xs text-slate-300">
                {prediction.top_factors.map((factor, index) => (
                  <li key={`${factor.factor || factor.feature || factor.name || "factor"}-${index}`}>
                    {factor.factor || factor.feature || factor.name || "Feature"}: {factor.effect || "impact unavailable"} ({factor.impact ?? "n/a"})
                  </li>
                ))}
              </ul>
            </div>
          )}
          {prediction.warnings?.map((warning, index) => (
            <p key={`${index}-${warning}`} className="mt-2 text-xs text-amber-200">{warning}</p>
          ))}
        </article>
      ))}
      {memories.length > 0 ? (
        <div className="mt-3 space-y-2">
          <p className="text-xs font-semibold text-slate-200">Verified historical references · advisory only</p>
          {memories.map((memory) => (
            <p key={memory.memory_id} className="text-xs text-slate-300">
              {memory.memory_type}: {memory.summary} · verified {formatTime(memory.verified_at)}
            </p>
          ))}
        </div>
      ) : context?.historical_memory_status === "not_found" ? (
        <p className="mt-3 text-xs text-slate-500">No relevant verified historical memories were found.</p>
      ) : null}
      {context?.missing_information?.length > 0 && (
        <ul className="mt-3 list-disc space-y-1 pl-5 text-xs text-amber-200">
          {context.missing_information.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}
        </ul>
      )}
      <p className="mt-3 text-[11px] text-amber-200">
        Historical memory is advisory and does not override current verified evidence, safety rules, or human review.
      </p>
    </details>
  );
}

function Stat({ label, value, note }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-4">
      <p className="text-xs font-medium text-slate-400">{label}</p>
      <p className="mt-2 text-2xl font-bold tabular-nums text-white">{value ?? 0}</p>
      {note && <p className="mt-1 text-[11px] text-slate-500">{note}</p>}
    </div>
  );
}

function ProposalReview({ proposal, userRole, comments, setComments, reviewingId, onReview }) {
  const recommendation = proposal.recommendation;
  const pending = proposal.approval_status === "pending";
  const canReview = userRole === "admin"
    && pending
    && !proposal.stale
    && proposal.validation_status === "validated";
  const status = String(proposal.approval_status || "not_submitted").toUpperCase();

  return (
    <article className="rounded-xl border border-slate-800 bg-slate-950 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h5 className="font-semibold text-slate-100">{recommendation.decision_title}</h5>
          <p className="mt-1 break-all font-mono text-[11px] text-slate-500">
            Proposal {proposal.proposal_id}
          </p>
          <p className="mt-1 text-xs text-slate-400">
            {recommendation.operational_category?.replaceAll("_", " ")}
            {recommendation.affected_flights?.length > 0
              ? ` · ${recommendation.affected_flights.join(", ")}`
              : ""}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <span className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold ${statusClass[status] || statusClass.NOT_SUBMITTED}`}>
            {status.replaceAll("_", " ")}
          </span>
          {proposal.stale && (
            <span className="rounded-full border border-orange-500/30 bg-orange-500/10 px-2.5 py-1 text-[11px] font-semibold text-orange-200">
              NEEDS REVALIDATION
            </span>
          )}
        </div>
      </div>

      <p className="mt-3 text-sm leading-6 text-slate-300">{recommendation.proposed_action}</p>
      {proposal.review_comment && (
        <p className="mt-2 text-xs text-slate-400">
          Reviewer note: {proposal.review_comment}
        </p>
      )}
      <DecisionContextDetails
        context={recommendation.decision_context}
        predictions={recommendation.model_predictions || []}
      />
      {proposal.stale && pending && (
        <p role="status" className="mt-3 rounded-lg border border-orange-500/20 bg-orange-950/30 p-3 text-xs text-orange-200">
          The cited evidence has passed its freshness policy. This pending proposal remains in history and requires a fresh analysis before review.
        </p>
      )}
      {pending && proposal.validation_status !== "validated" && (
        <p className="mt-3 text-xs text-slate-400">
          This proposal is not eligible for review because it has not passed validation.
        </p>
      )}
      {canReview && (
        <div className="mt-4 border-t border-slate-800 pt-3">
          <label className="block text-xs text-slate-400" htmlFor={`review-${proposal.proposal_id}`}>
            Human review comment
            <textarea
              id={`review-${proposal.proposal_id}`}
              value={comments[proposal.proposal_id] || ""}
              onChange={(event) => setComments((previous) => ({
                ...previous,
                [proposal.proposal_id]: event.target.value,
              }))}
              rows={2}
              maxLength={500}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 p-2 text-sm text-white"
            />
          </label>
          <div className="mt-2 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => onReview(proposal, "approved")}
              disabled={reviewingId === proposal.proposal_id}
              className="inline-flex items-center gap-2 rounded-lg bg-emerald-700 px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
            >
              <CheckCircle2 size={16} /> Approve advisory
            </button>
            <button
              type="button"
              onClick={() => onReview(proposal, "rejected")}
              disabled={reviewingId === proposal.proposal_id}
              className="inline-flex items-center gap-2 rounded-lg bg-rose-800 px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
            >
              <XCircle size={16} /> Reject
            </button>
          </div>
        </div>
      )}
      {!canReview && pending && !proposal.stale && userRole !== "admin" && (
        <p className="mt-3 text-xs text-amber-200">
          Read-only: only an authorized administrator can review this proposal.
        </p>
      )}
    </article>
  );
}

function DecisionCase({
  item,
  userRole,
  comments,
  setComments,
  reviewingId,
  onReview,
  onAudit,
  audit,
  auditError,
  inspectingAudit,
}) {
  const status = item.review_state || "NOT_SUBMITTED";
  return (
    <details className="group rounded-2xl border border-slate-800 bg-slate-900/80">
      <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-4 p-4 marker:hidden">
        <div className="flex min-w-0 flex-1 items-start gap-3">
          <span className={`mt-0.5 rounded-full border px-2.5 py-1 text-[10px] font-bold uppercase ${severityClass[item.severity] || severityClass.low}`}>
            {item.severity}
          </span>
          <div className="min-w-0">
            <h4 className="font-semibold text-white">{item.title}</h4>
            <p className="mt-1 line-clamp-2 text-sm text-slate-400">{item.summary}</p>
            <p className="mt-2 text-xs text-slate-500">
              {item.airport} · {item.issue_type?.replaceAll("_", " ")} · {item.rule_id || "Advisory"}
              {item.affected_flights.length > 0 ? ` · ${item.affected_flights.join(", ")}` : ""}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <span className={`rounded-full border px-2.5 py-1 text-[10px] font-semibold ${statusClass[status] || statusClass.NOT_SUBMITTED}`}>
            {status.replaceAll("_", " ")}
          </span>
          <span className="text-xs text-slate-400">
            {item.proposal_count} proposal{item.proposal_count === 1 ? "" : "s"}
          </span>
        </div>
      </summary>
      <div className="space-y-4 border-t border-slate-800 p-4">
        <div className="grid gap-3 md:grid-cols-2">
          <section className="rounded-xl bg-slate-950 p-3">
            <h5 className="text-xs font-semibold uppercase tracking-wide text-cyan-200">Advisory actions</h5>
            <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-300">
              {item.proposed_actions.map((action) => <li key={action}>{action}</li>)}
            </ul>
          </section>
          <section className="rounded-xl bg-slate-950 p-3">
            <h5 className="text-xs font-semibold uppercase tracking-wide text-slate-300">Alternatives</h5>
            {item.alternatives.length > 0 ? (
              <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-300">
                {item.alternatives.map((alternative) => <li key={alternative}>{alternative}</li>)}
              </ul>
            ) : <p className="mt-2 text-sm text-slate-500">No alternatives recorded.</p>}
          </section>
        </div>
        <section className="rounded-xl border border-slate-800 p-3">
          <h5 className="text-xs font-semibold uppercase tracking-wide text-slate-300">
            Evidence ({item.evidence.length})
          </h5>
          {item.explanation && <p className="mt-2 text-sm text-slate-300">{item.explanation}</p>}
          <div className="mt-3 space-y-2">
            {item.evidence.map((evidence, index) => (
              <details key={`${evidence.evidence_id}-${index}`} className="rounded-lg bg-slate-950 p-3">
                <summary className="cursor-pointer text-xs text-slate-300">
                  {evidence.provider} · {evidence.stale ? "stale at analysis" : "recorded evidence"}
                  {" · "}retrieved {formatTime(evidence.retrieved_at)}
                  {evidence.observed_at ? ` · observed ${formatTime(evidence.observed_at)}` : ""}
                </summary>
                <pre className="mt-2 overflow-auto whitespace-pre-wrap break-words text-[11px] text-slate-400">
                  {JSON.stringify(evidence.facts || {}, null, 2)}
                </pre>
                {(evidence.limitations || []).map((limitation) => (
                  <p key={limitation} className="mt-2 text-xs text-amber-200">{limitation}</p>
                ))}
              </details>
            ))}
          </div>
        </section>
        <section className="space-y-3">
          <h5 className="text-xs font-semibold uppercase tracking-wide text-slate-300">
            Individual proposals and review records
          </h5>
          {item.proposals.map((proposal) => (
            <ProposalReview
              key={proposal.proposal_id}
              proposal={proposal}
              userRole={userRole}
              comments={comments}
              setComments={setComments}
              reviewingId={reviewingId}
              onReview={onReview}
            />
          ))}
          {item.recommendations.length > 0 && (
            <details className="rounded-lg border border-slate-800 p-3">
              <summary className="cursor-pointer text-xs text-slate-300">
                Original findings ({item.recommendations.length}) · {item.analysis_count} analysis run(s)
              </summary>
              <div className="mt-3 space-y-2">
                {item.recommendations.map((entry, index) => (
                  <article key={`${entry.analysis_id}-${entry.finding.finding_id}-${index}`} className="rounded-lg bg-slate-950 p-3">
                    <p className="text-[11px] text-slate-500">
                      {formatTime(entry.analysis_at)} · {entry.finding.rule_id} · finding {entry.finding.finding_id}
                    </p>
                    <p className="mt-1 text-sm font-medium text-slate-200">{entry.recommendation.decision_title}</p>
                    <p className="mt-1 text-xs text-slate-400">{entry.finding.explanation}</p>
                    <p className="mt-1 text-xs text-cyan-200">{entry.recommendation.proposed_action}</p>
                  </article>
                ))}
              </div>
            </details>
          )}
        </section>
        <div className="border-t border-slate-800 pt-3">
          <button
            type="button"
            onClick={() => onAudit(item.analysis_ids[0])}
            className="inline-flex items-center gap-2 text-xs text-cyan-300 hover:text-cyan-100"
          >
            <ShieldCheck size={15} /> View audit history
          </button>
          {inspectingAudit && (
            <div className="mt-3 rounded-lg bg-slate-950 p-3">
              {auditError && <p role="alert" className="text-xs text-rose-300">{auditError}</p>}
              {!auditError && audit.length === 0 && <p className="text-xs text-slate-400">No audit records returned.</p>}
              {audit.map((entry, index) => (
                <p key={`${entry.resource_id}-${index}`} className="border-b border-slate-800 py-2 text-xs text-slate-300">
                  {formatTime(entry.created_at)} · {entry.action} · {entry.user_id}
                </p>
              ))}
            </div>
          )}
        </div>
      </div>
    </details>
  );
}

function Pager({ page, pageSize, total, onPage }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  return (
    <div className="flex items-center justify-between gap-3 border-t border-slate-800 pt-4">
      <p className="text-xs text-slate-500">
        {total === 0 ? "No cases" : `${(page - 1) * pageSize + 1}–${Math.min(page * pageSize, total)} of ${total}`}
      </p>
      <div className="flex gap-2">
        <button type="button" onClick={() => onPage(Math.max(1, page - 1))} disabled={page <= 1} className="rounded-lg border border-slate-700 p-2 text-slate-300 disabled:opacity-40">
          <ChevronLeft size={16} />
        </button>
        <span className="self-center text-xs text-slate-400">Page {page} / {pages}</span>
        <button type="button" onClick={() => onPage(Math.min(pages, page + 1))} disabled={page >= pages} className="rounded-lg border border-slate-700 p-2 text-slate-300 disabled:opacity-40">
          <ChevronRight size={16} />
        </button>
      </div>
    </div>
  );
}

export default function DecisionManagementQueue({ userRole }) {
  const [airport, setAirport] = useState("");
  const [airportSelection, setAirportSelection] = useState("");
  const [filters, setFilters] = useState({
    airport: "",
    severity: "",
    status: "",
    flight_number: "",
    issue_type: "",
    analysis_date: "",
    sort_by: "severity",
  });
  const [queue, setQueue] = useState(null);
  const [history, setHistory] = useState(null);
  const [page, setPage] = useState(1);
  const [historyPage, setHistoryPage] = useState(1);
  const [runPage, setRunPage] = useState(1);
  const [loading, setLoading] = useState(false);
  const [running, setRunning] = useState(false);
  const runningRef = useRef(false);
  const [assessmentElapsedMs, setAssessmentElapsedMs] = useState(null);
  const [error, setError] = useState("");
  const [comments, setComments] = useState({});
  const [reviewingId, setReviewingId] = useState(null);
  const [audit, setAudit] = useState([]);
  const [auditTarget, setAuditTarget] = useState(null);
  const [auditError, setAuditError] = useState("");
  const [historyExpanded, setHistoryExpanded] = useState(false);
  const [selectedRun, setSelectedRun] = useState(null);
  const [runError, setRunError] = useState("");

  const queueOptions = useMemo(() => buildDecisionQueueParams({
    page,
    historyPage: runPage,
    filters,
  }), [filters, page, runPage]);
  const historyOptions = useMemo(() => ({
    ...queueOptions,
    view: "history",
    page: historyPage,
  }), [historyPage, queueOptions]);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [activeResponse, historyResponse] = await Promise.all([
        getDecisionQueue({ ...queueOptions, view: "active" }),
        getDecisionQueue(historyOptions),
      ]);
      setQueue(activeResponse);
      setHistory(historyResponse);
    } catch (requestError) {
      setError(messageFrom(requestError, "Unable to load the decision queue."));
    } finally {
      setLoading(false);
    }
  }, [historyOptions, queueOptions]);

  useEffect(() => {
    const timer = window.setTimeout(load, 250);
    return () => window.clearTimeout(timer);
  }, [load]);

  function updateFilter(name, value) {
    setFilters((previous) => ({ ...previous, [name]: value }));
    setPage(1);
    setHistoryPage(1);
  }

  async function analyze(event) {
    event.preventDefault();
    if (runningRef.current) return;
    const airportCode = airport.trim().toUpperCase();
    if (!/^[A-Z]{3}$/.test(airportCode)) {
      setError("Select a supported airport or enter a valid three-letter IATA code.");
      return;
    }
    runningRef.current = true;
    setRunning(true);
    setAssessmentElapsedMs(null);
    setError("");
    const startedAt = performance.now();
    try {
      const response = await analyzeAirportOperations(airportCode);
      setAssessmentElapsedMs(Math.round(performance.now() - startedAt));
      const assessedAirport = String(response.airport || airportCode).trim().toUpperCase();
      setAirport(assessedAirport);
      setAirportSelection(["DEL", "HYD", "BOM", "MAA", "BLR"].includes(assessedAirport)
        ? assessedAirport
        : "OTHER");
      setPage(1);
      await load();
    } catch (requestError) {
      setError(messageFrom(requestError, "Airport operations analysis failed."));
    } finally {
      runningRef.current = false;
      setRunning(false);
    }
  }

  async function review(proposal, decision) {
    const comment = comments[proposal.proposal_id] || "";
    if (comment.trim().length < 3) {
      setError("Add a review comment of at least 3 characters.");
      return;
    }
    setReviewingId(proposal.proposal_id);
    setError("");
    try {
      await reviewActionProposal(
        proposal.proposal_id,
        decision,
        comment,
        proposal.version,
      );
      setComments((previous) => ({ ...previous, [proposal.proposal_id]: "" }));
      await load();
    } catch (requestError) {
      setError(messageFrom(requestError, "Decision review failed."));
    } finally {
      setReviewingId(null);
    }
  }

  async function showAudit(analysisId) {
    setAuditTarget(analysisId);
    setAuditError("");
    try {
      setAudit(await getDecisionAudit(analysisId));
    } catch (requestError) {
      setAuditError(messageFrom(requestError, "Unable to load the audit trail."));
      setAudit([]);
    }
  }

  async function inspectRun(runId) {
    setSelectedRun(null);
    setRunError("");
    try {
      setSelectedRun(await getDecisionAnalysis(runId));
    } catch (requestError) {
      setRunError(messageFrom(requestError, "Unable to load the saved analysis."));
    }
  }

  const cases = queue?.cases?.items || [];
  const historyCases = history?.cases?.items || [];
  const counters = queue?.counters;
  const latest = queue?.latest_analysis;
  const airportAnalysis = latest?.airport_analysis_summary;

  return (
    <section className="space-y-5">
      <header className={panelClass}>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-3">
            <div className="rounded-xl bg-cyan-400/10 p-3 text-cyan-300"><Activity size={23} /></div>
            <div>
              <h2 className="text-xl font-bold text-white">Decision Management Queue</h2>
              <p className="mt-1 max-w-3xl text-sm text-slate-400">
                Review current, evidence-backed recommendations. Historical findings remain available without crowding the active queue.
              </p>
            </div>
          </div>
          <form onSubmit={analyze} className="flex flex-wrap items-end gap-2">
            <label className="text-xs text-slate-400">
              Airport
              <select
                value={airportSelection}
                onChange={(event) => {
                  const selected = event.target.value;
                  setAirportSelection(selected);
                  setAirport(selected === "OTHER" ? "" : selected);
                  setSelectedRun(null);
                  setRunError("");
                  setError("");
                }}
                className="mt-1 block min-w-44 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
                aria-label="Airport for analysis"
              >
                <option value="">Select an airport</option>
                <option value="DEL">DEL — Delhi</option>
                <option value="HYD">HYD — Hyderabad</option>
                <option value="BOM">BOM — Mumbai</option>
                <option value="MAA">MAA — Chennai</option>
                <option value="BLR">BLR — Bengaluru</option>
                <option value="OTHER">Other supported airport</option>
              </select>
            </label>
            {airportSelection === "OTHER" && (
              <label className="text-xs text-slate-400">
                IATA code
                <input
                  value={airport}
                  onChange={(event) => setAirport(event.target.value.toUpperCase())}
                  maxLength={3}
                  pattern="[A-Za-z]{3}"
                  required
                  className="mt-1 block w-28 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
                  aria-label="Other airport code"
                />
              </label>
            )}
            <button type="submit" disabled={running || !/^[A-Z]{3}$/.test(airport)} className="inline-flex items-center gap-2 rounded-lg bg-cyan-600 px-4 py-2 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50">
              {running ? <LoaderCircle size={16} className="animate-spin" /> : <Play size={16} />}
              {running ? "Assessing…" : "Assess"}
            </button>
            <button type="button" onClick={load} disabled={loading} className="rounded-lg border border-slate-700 p-2 text-slate-300 disabled:opacity-50" aria-label="Refresh decision queue">
              <RefreshCw size={17} className={loading ? "animate-spin" : ""} />
            </button>
          </form>
        </div>

        <p className="mt-3 rounded-lg border border-slate-800 bg-slate-950 p-3 text-sm text-slate-400">
          Select an airport and click Assess to begin the operational assessment.
        </p>
        {running && (
          <p role="status" className="mt-3 text-xs text-cyan-200">
            Assessing airport operations… elapsed time is shown when the request completes.
          </p>
        )}
        {!running && assessmentElapsedMs !== null && (
          <p role="status" className="mt-3 text-xs text-slate-400">
            Last assessment completed in {(assessmentElapsedMs / 1000).toFixed(2)} seconds.
          </p>
        )}

        <div className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-6">
          <Stat label="Findings · latest analysis" value={counters?.findings_in_latest_analysis} note="Latest run only" />
          <Stat label="Unique active review cases" value={counters?.unique_active_review_cases} note="Grouped, current evidence" />
          <Stat label="Pending action proposals" value={counters?.pending_action_proposals} note="Fresh proposals, not cases" />
          <Stat label="Approved proposals" value={counters?.approved_proposals} note="Saved review records" />
          <Stat label="Rejected proposals" value={counters?.rejected_proposals} note="Saved review records" />
          <Stat label="Historical proposals" value={counters?.historical_proposals} note="Resolved or needing revalidation" />
        </div>
        {latest ? (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-cyan-500/20 bg-cyan-950/20 p-4">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wide text-cyan-200">Saved latest analysis · {latest.airport}</p>
              <p className="mt-1 text-sm text-slate-200">
                {latest.status.replaceAll("_", " ")} · {latest.analysis_mode} · {latest.data_mode || "unknown"} data · {latest.findings_count} findings · {latest.recommendations_count} recommendations
              </p>
              <p className="mt-1 text-xs text-slate-400">This persisted result is separate from the current airport selection; selecting an airport does not run an assessment.</p>
              {airportAnalysis && (
                <p className="mt-2 text-xs text-slate-300">
                  Flights received {airportAnalysis.total_flight_instances_received ?? "n/a"} · assessed {airportAnalysis.flights_assessed ?? "n/a"} · predictions {airportAnalysis.successful_predictions ?? "n/a"} · unsupported {airportAnalysis.unsupported_flights ?? "n/a"} · missing features {airportAnalysis.missing_feature_flights ?? "n/a"} · failed {airportAnalysis.failed_predictions ?? "n/a"} · not eligible {airportAnalysis.not_eligible_flights ?? 0} · risk H/M/L {airportAnalysis.high_risk_flights ?? 0}/{airportAnalysis.medium_risk_flights ?? 0}/{airportAnalysis.low_risk_flights ?? 0}
                </p>
              )}
            </div>
            <p className="text-xs text-slate-400">{formatTime(latest.evaluated_at || latest.created_at)}</p>
          </div>
        ) : (
          <p className="mt-4 rounded-xl border border-slate-800 bg-slate-950 p-4 text-sm text-slate-400">
            No saved Decision Agent analysis is available yet.
          </p>
        )}
        <p className="mt-3 text-xs text-amber-200">
          AI decision support only. Approval and rejection remain human actions; no operational action is executed automatically.
        </p>
        {error && <p role="alert" className="mt-3 rounded-lg bg-rose-950 p-3 text-sm text-rose-200">{error}</p>}
      </header>

      <section className={panelClass}>
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h3 className="text-lg font-semibold text-white">Active review queue</h3>
            <p className="mt-1 text-xs text-slate-500">Cases are grouped by airport, flight instance, issue, and stable evidence identity.</p>
          </div>
          <label className="text-xs text-slate-400">
            Sort by
            <select value={filters.sort_by} onChange={(event) => updateFilter("sort_by", event.target.value)} className="mt-1 block rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white">
              <option value="severity">Severity</option>
              <option value="freshness">Freshness</option>
              <option value="analysis">Most recent analysis</option>
            </select>
          </label>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <label className="text-xs text-slate-400">Airport
            <input value={filters.airport} onChange={(event) => updateFilter("airport", event.target.value.toUpperCase())} placeholder="All airports" maxLength={4} className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white" />
          </label>
          <label className="text-xs text-slate-400">Severity
            <select value={filters.severity} onChange={(event) => updateFilter("severity", event.target.value)} className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white">
              <option value="">All severities</option>
              <option value="critical,high">Critical / high</option>
              <option value="critical">Critical</option>
              <option value="high">High</option>
              <option value="medium">Medium</option>
              <option value="low">Low / informational</option>
            </select>
          </label>
          <label className="text-xs text-slate-400">Review status
            <select value={filters.status} onChange={(event) => updateFilter("status", event.target.value)} className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white">
              <option value="">All active statuses</option>
              <option value="PENDING">Pending</option>
              <option value="NEEDS_REVALIDATION">Needs revalidation</option>
              <option value="APPROVED">Approved</option>
              <option value="REJECTED">Rejected</option>
              <option value="MIXED">Mixed</option>
              <option value="NOT_SUBMITTED">Not submitted</option>
            </select>
          </label>
          <label className="text-xs text-slate-400">Flight number
            <input value={filters.flight_number} onChange={(event) => updateFilter("flight_number", event.target.value.toUpperCase())} placeholder="e.g. AI101" className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white" />
          </label>
          <label className="text-xs text-slate-400">Issue type
            <input value={filters.issue_type} onChange={(event) => updateFilter("issue_type", event.target.value)} placeholder="e.g. flight delay" className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white" />
          </label>
          <label className="text-xs text-slate-400">Analysis date
            <input type="date" value={filters.analysis_date} onChange={(event) => updateFilter("analysis_date", event.target.value)} className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white" />
          </label>
          <div className="flex items-end">
            <button type="button" onClick={() => { setFilters({ airport: "", severity: "", status: "", flight_number: "", issue_type: "", analysis_date: "", sort_by: "severity" }); setPage(1); setHistoryPage(1); }} className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-300 hover:bg-slate-800">
              Clear filters
            </button>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap gap-2">
          <button type="button" onClick={() => updateFilter("severity", "")} className={`rounded-full border px-3 py-1.5 text-xs ${filters.severity === "" ? "border-cyan-400/40 bg-cyan-400/10 text-cyan-100" : "border-slate-700 text-slate-300"}`}>
            All active · {counters?.unique_active_review_cases ?? 0}
          </button>
          <button type="button" onClick={() => updateFilter("severity", "critical,high")} className={`rounded-full border px-3 py-1.5 text-xs ${filters.severity === "critical,high" ? "border-orange-400/40 bg-orange-400/10 text-orange-100" : "border-slate-700 text-slate-300"}`}>
            Critical / high · {counters?.critical_high_review_cases ?? 0}
          </button>
          <button type="button" onClick={() => updateFilter("severity", "low")} className={`rounded-full border px-3 py-1.5 text-xs ${filters.severity === "low" ? "border-sky-400/40 bg-sky-400/10 text-sky-100" : "border-slate-700 text-slate-300"}`}>
            Informational advisories · {counters?.informational_advisories ?? 0}
          </button>
        </div>

        <div className="mt-5 space-y-3">
          {loading && !queue ? (
            <div className="flex items-center gap-2 py-8 text-sm text-slate-400"><LoaderCircle className="animate-spin" size={18} /> Loading review cases…</div>
          ) : cases.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-700 p-8 text-center">
              <CheckCircle2 className="mx-auto text-emerald-400" size={26} />
              <p className="mt-2 text-sm font-medium text-slate-200">No active cases match these filters</p>
              <p className="mt-1 text-xs text-slate-500">Stale and resolved proposals remain in the history section.</p>
            </div>
          ) : cases.map((item) => (
            <DecisionCase
              key={item.case_id}
              item={item}
              userRole={userRole}
              comments={comments}
              setComments={setComments}
              reviewingId={reviewingId}
              onReview={review}
              onAudit={showAudit}
              audit={audit}
              auditError={auditError}
              inspectingAudit={auditTarget === item.analysis_ids[0]}
            />
          ))}
        </div>
        {queue && <div className="mt-4"><Pager page={queue.cases.page} pageSize={queue.cases.page_size} total={queue.cases.total} onPage={setPage} /></div>}
      </section>

      <details
        className={panelClass}
        onToggle={(event) => setHistoryExpanded(event.currentTarget.open)}
      >
        <summary className="flex cursor-pointer list-none items-center gap-2 font-semibold text-slate-200 marker:hidden">
          <Clock3 size={18} className="text-slate-400" />
          Resolved and revalidation history
          <span className="text-xs font-normal text-slate-500">({history?.cases?.total ?? 0} cases)</span>
        </summary>
        {historyExpanded && (
          <div className="mt-4 space-y-3">
            {historyCases.length === 0 ? (
              <p className="rounded-lg bg-slate-950 p-4 text-sm text-slate-400">No historical cases match these filters.</p>
            ) : historyCases.map((item) => (
              <DecisionCase
                key={item.case_id}
                item={item}
                userRole={userRole}
                comments={comments}
                setComments={setComments}
                reviewingId={reviewingId}
                onReview={review}
                onAudit={showAudit}
                audit={audit}
                auditError={auditError}
                inspectingAudit={auditTarget === item.analysis_ids[0]}
              />
            ))}
            {history && <Pager page={history.cases.page} pageSize={history.cases.page_size} total={history.cases.total} onPage={setHistoryPage} />}
          </div>
        )}
      </details>

      <details className={panelClass}>
        <summary className="flex cursor-pointer list-none items-center gap-2 font-semibold text-slate-200 marker:hidden">
          <Activity size={18} className="text-slate-400" />
          Previous analysis runs
          <span className="text-xs font-normal text-slate-500">({history?.history_runs?.total ?? 0} runs)</span>
        </summary>
        <div className="mt-4 space-y-3">
          {(history?.history_runs?.items || []).map((run) => (
            <article key={run.workflow_id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950 p-4">
              <div>
                <p className="font-medium text-slate-200">{run.airport} · {run.status.replaceAll("_", " ")}</p>
                <p className="mt-1 text-xs text-slate-400">
                  {formatTime(run.evaluated_at || run.created_at)} · {run.findings_count} findings · {run.recommendations_count} recommendations · {run.analysis_mode}
                </p>
              </div>
              <button type="button" onClick={() => inspectRun(run.workflow_id)} className="rounded-lg border border-slate-700 px-3 py-2 text-xs text-cyan-200 hover:bg-slate-900">
                Inspect summary
              </button>
            </article>
          ))}
          {history && (
            <Pager
              page={history.history_runs.page}
              pageSize={history.history_runs.page_size}
              total={history.history_runs.total}
              onPage={setRunPage}
            />
          )}
          {runError && <p role="alert" className="text-sm text-rose-300">{runError}</p>}
          {selectedRun && (
            <div className="rounded-xl border border-cyan-500/20 bg-cyan-950/20 p-4">
              <p className="font-semibold text-cyan-100">
                {selectedRun.airport} · {selectedRun.status} · {selectedRun.analysis_mode}
              </p>
              <p className="mt-1 text-xs text-slate-300">
                {selectedRun.findings.length} findings · {selectedRun.recommendations.length} recommendations · {selectedRun.rules_evaluated} rules evaluated
              </p>
              <p className="mt-2 break-all font-mono text-[11px] text-slate-500">{selectedRun.workflow_id}</p>
              <DecisionContextDetails
                context={selectedRun.decision_context}
                predictions={(selectedRun.recommendations || []).flatMap(
                  (item) => item.model_predictions || []
                )}
              />
            </div>
          )}
        </div>
      </details>

    </section>
  );
}
