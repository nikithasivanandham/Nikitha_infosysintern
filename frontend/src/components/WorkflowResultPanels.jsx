import { useEffect, useState } from "react";
import {
  BrainCircuit,
  CheckCircle2,
  ClipboardCheck,
  Cloud,
  FileText,
  ShieldAlert,
} from "lucide-react";
import { Link } from "react-router-dom";
import { getActionProposals } from "../services/actionProposalApi.js";
import {
  summarizeWorkflowProposals,
  summarizeWorkflowRules,
  scopeAffectedItems,
} from "../utils/workflowResponse.js";

const cardClass = "rounded-xl border border-slate-800 bg-slate-900 p-5";
const subCardClass = "rounded-lg border border-slate-800 bg-slate-950 p-4";
const asArray = (value) => Array.isArray(value) ? value : [];
const asRecord = (value) => value && typeof value === "object" && !Array.isArray(value)
  ? value
  : {};

function display(value, fallback = "Unknown") {
  if (value === null || value === undefined || value === "") return fallback;
  return String(value);
}

function readable(value) {
  return display(value).replaceAll("_", " ").replace(/\b[a-z]/g, (letter) => letter.toUpperCase());
}

function uniqueValues(values) {
  const seen = new Set();
  return asArray(values).filter((item) => {
    const text = typeof item === "string"
      ? item.trim()
      : item && typeof item === "object"
        ? JSON.stringify(item)
        : String(item ?? "").trim();
    if (!text) return false;
    const key = text.replace(/\s+/g, " ").toLowerCase();
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function dateTime(value) {
  if (!value) return "Not recorded";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString();
}

function statusTone(value) {
  const normalized = String(value || "").toLowerCase();
  if (["available", "feasible", "approved", "success", "complete", "completed", "low"].includes(normalized)) {
    return "border-emerald-500/30 bg-emerald-500/10 text-emerald-300";
  }
  if (["conflict", "unavailable", "infeasible", "failed", "high", "rejected"].includes(normalized)) {
    return "border-rose-500/30 bg-rose-500/10 text-rose-300";
  }
  if (["medium", "pending", "partial", "partially_feasible"].includes(normalized)) {
    return "border-amber-500/30 bg-amber-500/10 text-amber-200";
  }
  return "border-slate-700 bg-slate-800/60 text-slate-300";
}

function StatusPill({ value, fallback = "Unknown" }) {
  const label = readable(display(value, fallback));
  return (
    <span className={`inline-flex rounded-full border px-2.5 py-1 text-xs font-semibold ${statusTone(value)}`}>
      {label}
    </span>
  );
}

function Section({ title, icon: Icon, children, description }) {
  return (
    <section className={cardClass}>
      <div className="mb-4 flex items-center gap-2">
        <Icon size={19} className="text-sky-400" />
        <h3 className="font-semibold text-white">{title}</h3>
      </div>
      {description && <p className="mb-4 text-xs leading-5 text-slate-400">{description}</p>}
      {children}
    </section>
  );
}

function ListPanel({ title, items, empty = "None recorded." }) {
  const values = uniqueValues(items);
  return (
    <div className={subCardClass}>
      <h4 className="text-sm font-semibold text-slate-200">{title}</h4>
      {values.length ? (
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-300">
          {values.map((item, index) => <li key={`${title}-${index}`}>{typeof item === "string" ? item : display(item.description || item.reason || item.name, "Details unavailable")}</li>)}
        </ul>
      ) : <p className="mt-2 text-sm text-slate-500">{empty}</p>}
    </div>
  );
}

function Metric({ label, value }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950 px-3 py-2">
      <dt className="text-xs text-slate-500">{label}</dt>
      <dd className="mt-1 break-words text-sm font-medium text-slate-100">{display(value, "Unknown")}</dd>
    </div>
  );
}

function ResearchResults({ workflow }) {
  const research = asRecord(workflow.research_result);
  const snapshot = asRecord(research.airport_snapshot);
  const sources = asArray(research.sources).filter((item) => item && typeof item === "object");
  const selectedFlights = asArray(workflow.input_data?.affected_flights);
  const matches = scopeAffectedItems(
    research.affected_flight_matches,
    selectedFlights,
    (item) => [item.flight_number, asRecord(item.row?.operational_data).flight_number],
  );
  const airport = display(research.airport_code || snapshot.airport_code || workflow.input_data?.airport);
  const weather = asRecord(snapshot.weather);
  const observations = asRecord(weather.observations || weather.current || weather);
  const weatherItems = Object.entries(observations)
    .filter(([, value]) => ["string", "number", "boolean"].includes(typeof value))
    .filter(([key]) => /temperature|wind|precipitation|rain|visibility|condition/i.test(key))
    .slice(0, 6);

  return (
    <Section title="Research Agent Results" icon={FileText} description="Affected-flight evidence is shown separately from the airport-wide snapshot. Reported disruption text is not treated as verified evidence.">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Metric label="Airport" value={airport} />
        <Metric label="Research status" value={readable(research.status || "not recorded")} />
        <Metric label="Data provider" value={[...new Set(sources.map((source) => source.provider).filter(Boolean))].join(", ") || research.data_mode || "Unknown"} />
        <Metric label="Snapshot freshness" value={snapshot.stale ? "Stale" : readable(snapshot.snapshot_status || "unknown")} />
      </div>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <Metric label="Provider retrieval time" value={dateTime(snapshot.provider_retrieved_at)} />
        <Metric label="Snapshot cache time" value={dateTime(snapshot.cache_timestamp)} />
      </div>

      <div className="mt-5">
        <h4 className="mb-2 text-sm font-semibold text-slate-200">Affected flight findings</h4>
        {matches.length ? (
          <div className="overflow-x-auto rounded-lg border border-slate-800">
            <table className="w-full min-w-[760px] text-left text-sm">
              <thead className="bg-slate-950 text-xs uppercase text-slate-500">
                <tr><th className="p-3">Flight</th><th className="p-3">Direction / route</th><th className="p-3">Status</th><th className="p-3">Schedule / estimate</th><th className="p-3">Reported delay</th><th className="p-3">Evidence source</th></tr>
              </thead>
              <tbody>
                {matches.map((match, index) => {
                  const operational = asRecord(match.row?.operational_data);
                  const direction = match.direction;
                  const delay = direction === "arrival" ? operational.arrival_delay_minutes : operational.departure_delay_minutes;
                  const schedule = direction === "arrival" ? operational.scheduled_arrival : operational.scheduled_departure;
                  const estimate = direction === "arrival" ? operational.estimated_arrival : operational.estimated_departure;
                  const source = sources.find((item) => item.source_id === match.row?.source_id);
                  return (
                    <tr key={`${match.flight_number || operational.flight_number || "flight"}-${index}`} className="border-t border-slate-800 text-slate-300">
                      <td className="p-3 font-semibold text-white">{display(match.flight_number || operational.flight_number)}</td>
                      <td className="p-3">{readable(direction)} · {display(operational.origin_airport)}–{display(operational.destination_airport)}</td>
                      <td className="p-3"><StatusPill value={operational.status} /></td>
                      <td className="p-3">Scheduled {dateTime(schedule)}<br />Estimated {dateTime(estimate)}</td>
                      <td className="p-3">{delay === null || delay === undefined ? "Not reported" : `${delay} min`}</td>
                      <td className="p-3">{display(source?.provider || source?.data_type, "Unattributed")}<br /><span className="text-xs text-slate-500">{dateTime(source?.retrieved_at)}</span></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : <p className="rounded-lg border border-slate-800 bg-slate-950 p-4 text-sm text-slate-400">No affected-flight matches were recorded.</p>}
      </div>

      {weatherItems.length > 0 && (
        <div className="mt-4">
          <h4 className="mb-2 flex items-center gap-2 text-sm font-semibold text-slate-200"><Cloud size={16} className="text-sky-400" />Weather evidence</h4>
          <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">{weatherItems.map(([key, value]) => <Metric key={key} label={readable(key)} value={value} />)}</dl>
        </div>
      )}

      <div className="mt-4">
        <div className={subCardClass}>
          <h4 className="text-sm font-semibold text-slate-200">Source provenance</h4>
          {sources.length ? <ul className="mt-2 space-y-2 text-sm text-slate-300">{sources.map((source, index) => <li key={source.source_id || index} className="rounded-md border border-slate-800 p-2"><span className="font-medium text-white">{display(source.provider)}</span> · {readable(source.data_type)}<br /><span className="text-xs text-slate-500">Retrieved {dateTime(source.retrieved_at)}</span></li>)}</ul> : <p className="mt-2 text-sm text-slate-500">No source records were returned.</p>}
        </div>
      </div>
    </Section>
  );
}

function PlanningResults({ workflow }) {
  const planning = asRecord(workflow.planning_result);
  if (Object.keys(planning).length === 0) {
    return <Section title="Planning Agent Results" icon={BrainCircuit}><p className="text-sm text-slate-400">No planning result was returned. Workflow status: {readable(workflow.status || "unknown")}.</p></Section>;
  }
  const status = String(planning.status || "").toLowerCase();
  const fallback = status.includes("fallback");
  const generation = planning.generation_mode || planning.model_provider || planning.provider;
  const originLabel = fallback
    ? "Deterministic fallback · not Gemini-generated"
    : String(generation || "").toLowerCase().includes("gemini")
      ? "Gemini-generated structured plan"
      : "Planning origin not recorded";
  const alternatives = asArray(planning.alternative_recommendations || planning.alternatives);

  return (
    <Section title="Planning Agent Results" icon={BrainCircuit} description="Fallback and model-generated outputs are distinguished using the persisted workflow provenance.">
      <div className="grid gap-3 sm:grid-cols-2">
        <Metric label="Planning status" value={fallback ? "Success" : readable(planning.status || "not recorded")} />
        <Metric label="Planning origin" value={originLabel} />
        <Metric label="Planning objective" value={planning.planning_objective} />
        <Metric label="Airport" value={planning.airport || workflow.input_data?.airport} />
        <Metric label="Affected flights" value={asArray(workflow.input_data?.affected_flights).join(", ") || "None recorded"} />
      </div>
      <div className="mt-3 grid gap-3 lg:grid-cols-3">
        <ListPanel title="Research requirements" items={planning.research_requirements} />
        <ListPanel title="Analysis requirements" items={planning.analysis_requirements} />
        <ListPanel title="Resource requirements" items={planning.resource_requirements} />
      </div>
      <div className="mt-3 grid gap-3 lg:grid-cols-2">
        <ListPanel title="Operational constraints" items={[...asArray(planning.resource_constraints), ...asArray(planning.relevant_evidence_gaps)]} empty="No constraints were recorded." />
        <ListPanel title="Alternative recommendations" items={alternatives} empty="No alternatives were returned." />
      </div>
      <div className="mt-5">
        <h4 className="mb-3 text-sm font-semibold text-slate-200">Proposed mitigation steps</h4>
        {asArray(planning.proposed_steps).length ? <ol className="space-y-3">{planning.proposed_steps.map((step, index) => <li key={`${index}-${step}`} className="flex gap-3 rounded-lg border border-slate-800 bg-slate-950 p-3"><span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-sky-400/10 text-sm font-semibold text-sky-300">{index + 1}</span><span className="pt-1 text-sm leading-6 text-slate-300">{String(step)}</span></li>)}</ol> : <p className="text-sm text-slate-500">No mitigation steps were returned.</p>}
      </div>
      <div className="mt-3"><ListPanel title="Human review requirements" items={planning.human_review_requirements || planning.review_requirements} empty="Human review remains required before operational action." /></div>
    </Section>
  );
}

function RuleResults({ ruleResults, affectedFlights }) {
  const flights = scopeAffectedItems(
    ruleResults,
    affectedFlights,
    (item) => [item.flight_number],
  );
  const flatRules = flights.flatMap((flight) => asArray(flight.results).map((rule) => {
    const operational = asRecord(flight.operational_inputs);
    const inputSources = asRecord(flight.input_sources);
    const weather = asRecord(flight.weather_metadata);
    const runway = asRecord(flight.runway_metadata);
    const staffChecks = asArray(operational.staff_availability_checks);
    const gateAssignments = asArray(operational.existing_gate_assignments);
    const evidence = asArray(rule.evidence).map((item) =>
      typeof item === "string" ? item : item.description || item.value || item.source,
    ).filter(Boolean);

    switch (rule.rule_id) {
      case "RULE-001":
        evidence.push(`Reported delay input: ${display(operational.delay_minutes, "Unavailable")} minutes.`);
        break;
      case "RULE-002":
        evidence.push(`Rainfall input: ${display(operational.rainfall_mm, "Unavailable")} mm.`);
        if (weather.observation_time) evidence.push(`Weather observation time: ${dateTime(weather.observation_time)}.`);
        if (weather.source) evidence.push(`Weather evidence source: ${readable(weather.source)}.`);
        break;
      case "RULE-003":
        evidence.push(`Runway availability input: ${display(operational.runway_available, "Unknown")}.`);
        evidence.push(`Runway report: ${readable(runway.status || runway.source || "not recorded")}${runway.verified === false ? " · unverified" : ""}.`);
        break;
      case "RULE-004":
        evidence.push(`Gate assignment evidence: ${operational.gate_assignment?.gate_id || "not supplied"}.`);
        evidence.push(`Existing gate assignments considered: ${gateAssignments.length}.`);
        break;
      case "RULE-007":
        evidence.push(`Staff availability records supplied: ${staffChecks.length}.`);
        break;
      case "RULE-008":
        evidence.push(`Permission request supplied: ${operational.permission_request_supplied ? "yes" : "no"}.`);
        break;
      default:
        if (rule.operational_input) evidence.push(String(rule.operational_input));
    }

    const source = inputSources.delay_minutes;
    if (rule.rule_id === "RULE-001" && source && !String(source).includes("UNAVAILABLE")) {
      evidence.push(`Delay evidence source: ${String(source).startsWith("LIVE_CIRIUM") ? "Cirium live flight evidence" : readable(source)}.`);
    }

    return {
      ...rule,
      flight_number: flight.flight_number,
      airport_code: flight.airport_code,
      supporting_evidence: evidence,
    };
  }));
  const counts = summarizeWorkflowRules(flights);
  return (
    <Section title="Rule Engine Results" icon={ShieldAlert}>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-5">{[["Triggered", counts.triggered], ["Evaluated", counts.evaluated], ["Not triggered", counts.notTriggered], ["Not evaluated", counts.notEvaluated], ["Total rules", counts.total]].map(([label, value]) => <Metric key={label} label={label} value={value} />)}</dl>
      {flatRules.length ? <div className="mt-4 grid gap-3 lg:grid-cols-2">{flatRules.map((rule, index) => {
        const evaluated = rule.evaluation_status === "EVALUATED";
        const triggered = evaluated && rule.triggered === true;
        const state = !evaluated ? "Not evaluated · no pass inferred" : triggered ? "Triggered" : "Evaluated · not triggered";
        const severity = String(rule.severity || "unknown").toLowerCase();
        const severityColor = severity === "high" ? "border-red-500/30 bg-red-500/10 text-red-300" : severity === "medium" ? "border-amber-500/30 bg-amber-500/10 text-amber-200" : severity === "low" ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300" : "border-slate-700 bg-slate-800 text-slate-300";
        return <article key={`${rule.rule_id || "rule"}-${index}`} className={subCardClass}><div className="flex flex-wrap items-start justify-between gap-2"><div><p className="text-xs text-slate-500">{display(rule.rule_id, "Rule")}{rule.flight_number ? ` · ${rule.flight_number}` : ""}</p><h4 className="mt-1 font-semibold text-white">{display(rule.rule_name, "Operational rule")}</h4></div><span className={`rounded-full border px-2.5 py-1 text-xs font-semibold ${severityColor}`}>{readable(rule.severity || "unknown")}</span></div><p className={`mt-3 text-sm ${!evaluated ? "text-slate-300" : triggered ? "text-amber-200" : "text-emerald-200"}`}>{state}</p><p className="mt-2 text-sm leading-6 text-slate-300">{display(rule.message || rule.explanation, evaluated ? "No explanation supplied." : "Rule evaluation was not completed; conditions must not be interpreted as safe.")}</p><ListPanel title="Supporting evidence" items={rule.supporting_evidence} empty="No rule-specific supporting evidence was returned." /></article>;
      })}</div> : <p className="mt-4 text-sm text-slate-400">No rule results were returned.</p>}
    </Section>
  );
}

function FinalDecision({ workflow }) {
  const decision = workflow.decision;
  const selectedFlights = asArray(workflow.input_data?.affected_flights);
  const recommendations = scopeAffectedItems(
    workflow.decision_recommendations,
    selectedFlights,
    (item) => asArray(item.affected_flights),
  );
  const rationale = recommendations.map((item) => item.explanation || item.problem_description).filter(Boolean);
  const evidenceRefs = recommendations.flatMap((item) => asArray(item.evidence_refs));
  return (
    <Section title="Final AI Decision" icon={CheckCircle2}>
      {decision || recommendations.length ? <div className="grid gap-3 sm:grid-cols-2"><Metric label="Decision status" value={typeof decision === "string" ? readable(decision) : readable(workflow.status || "recorded")} /><Metric label="Risk level" value={recommendations[0]?.severity || "Not provided"} /><div className={`${subCardClass} sm:col-span-2`}><h4 className="text-sm font-semibold text-slate-200">Recommended action</h4><p className="mt-2 text-sm text-slate-300">{recommendations.length ? recommendations.map((item) => item.proposed_action).filter(Boolean).join(" ") : typeof decision === "string" ? decision : "No action was returned."}</p><ListPanel title="Decision rationale" items={rationale} empty="No rationale was returned." /><ListPanel title="Supporting constraints" items={recommendations.flatMap((item) => [...asArray(item.assumptions), ...asArray(item.missing_information), ...asArray(item.safety_constraints)])} empty="No additional constraints were returned." />{evidenceRefs.length > 0 && <details className="mt-3 rounded-lg border border-slate-800 bg-slate-900 p-3"><summary className="cursor-pointer text-xs font-semibold text-slate-400">Technical evidence references</summary><ul className="mt-2 list-disc pl-5 text-xs text-slate-400">{evidenceRefs.map((reference, index) => <li key={`${reference}-${index}`}>{reference}</li>)}</ul></details>}<p className="mt-2 text-xs text-amber-200">Advisory only. Human review is required; no operational action is executed automatically.</p></div></div> : <p className="rounded-lg border border-slate-800 bg-slate-950 p-4 text-sm text-slate-400">No final decision was returned. Actual workflow status: {readable(workflow.status || "unknown")}. The interface will not invent a recommendation.</p>}
    </Section>
  );
}

function ProposalSummary({ workflow }) {
  const [proposals, setProposals] = useState([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadedWorkflowId, setLoadedWorkflowId] = useState(null);
  useEffect(() => {
    let active = true;
    setProposals([]);
    setError("");
    if (!workflow.workflow_id) {
      setLoading(false);
      setLoadedWorkflowId(null);
      return () => { active = false; };
    }
    setLoading(true);
    getActionProposals(workflow.workflow_id)
      .then((items) => {
        if (active) {
          setProposals(asArray(items));
          setError("");
        }
      })
      .catch(() => {
        if (active) setError("Proposal summary could not be loaded for this account.");
      })
      .finally(() => {
        if (active) {
          setLoadedWorkflowId(workflow.workflow_id);
          setLoading(false);
        }
      });
    return () => { active = false; };
  }, [workflow.workflow_id]);

  const proposalCounts = summarizeWorkflowProposals(proposals, workflow.workflow_id);
  const counts = { generated: proposalCounts.total, ...proposalCounts };
  const summaryUnavailable = Boolean(error);
  const summaryLoading = loading || loadedWorkflowId !== workflow.workflow_id;
  const countValue = (value) => summaryLoading ? "Loading" : summaryUnavailable ? "Unavailable" : value;
  return (
    <Section title="Action Proposal Summary" icon={ClipboardCheck} description="Proposal status is retrieved for this workflow only. Generation, validation, approval and rejection remain in the existing proposal workflow.">
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">{[["Generated", counts.generated], ["Validated", counts.validated], ["Pending", counts.pending], ["Approved", counts.approved], ["Rejected", counts.rejected], ["Not Started", counts.notStarted]].map(([label, value]) => <Metric key={label} label={label} value={countValue(value)} />)}</dl>
      {error && <p role="status" className="mt-3 text-sm text-amber-200">{error}</p>}
      <Link to={`/action-proposals?workflow_id=${encodeURIComponent(workflow.workflow_id || "")}`} className="mt-4 inline-flex items-center gap-2 rounded-lg border border-sky-500/30 bg-sky-500/10 px-4 py-2 text-sm font-semibold text-sky-200 hover:bg-sky-500/20">View Action Proposals</Link>
    </Section>
  );
}

export default function WorkflowResultPanels({ workflow }) {
  return (
    <div className="space-y-4">
      <ResearchResults workflow={workflow} />
      <PlanningResults workflow={workflow} />
      <RuleResults
        ruleResults={workflow.rule_results}
        affectedFlights={workflow.input_data?.affected_flights}
      />
      <FinalDecision workflow={workflow} />
      <ProposalSummary workflow={workflow} />
    </div>
  );
}