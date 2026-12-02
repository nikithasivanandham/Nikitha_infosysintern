import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  BrainCircuit,
  ClipboardCheck,
  Database,
  Plane,
  Search,
  Users,
} from "lucide-react";
import { getDecisionAgentRuns } from "../services/decisionApi";

const agents = [
  {
    name: "Research Agent",
    description: "Collects flight and weather information.",
    status: "Implemented",
    icon: Search,
  },
  {
    name: "Analysis Agent",
    description: "Evaluates operational risks and disruptions.",
    status: "Implemented",
    icon: Activity,
  },
  {
    name: "Resource Agent",
    description: "Checks gate, runway, and staff availability.",
    status: "Implemented",
    icon: Users,
  },
  {
    name: "Planning Agent",
    description: "Generates operational plans using Gemini.",
    status: "Implemented",
    icon: BrainCircuit,
  },
  {
    name: "Decision Agent",
    description: "Ranks evidence-backed recommendations for human review.",
    status: "Implemented",
    icon: ClipboardCheck,
  },
];

const runStatusStyles = {
  COMPLETED: "text-emerald-300",
  DEGRADED: "text-amber-300",
  INSUFFICIENT_EVIDENCE: "text-amber-300",
  FAILED: "text-rose-300",
  RUNNING: "text-cyan-300",
};

const implementedAgents = agents.filter((agent) => agent.status === "Implemented").length;

export default function AgentMonitoring() {
  const [runs, setRuns] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadRuns = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setRuns(await getDecisionAgentRuns());
    } catch (requestError) {
      const detail = requestError.response?.data?.detail;
      setError(typeof detail === "string" ? detail : detail?.message || "Unable to load Decision Agent runs.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadRuns();
  }, [loadRuns]);

  return (
    <div className="space-y-6">
      <div>
        <p className="text-sm font-medium text-sky-400">
          AI Operations
        </p>

        <h1 className="mt-2 text-3xl font-bold text-white">
          AI Agent Monitoring
        </h1>

        <p className="mt-2 text-sm text-slate-400">
          Monitor AI agent development, workflows, and operational
          decision support.
        </p>
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <Database className="mb-3 text-sky-400" size={24} />
          <p className="text-sm text-slate-400">Configured Agents</p>
          <h2 className="mt-2 text-3xl font-bold">5</h2>
          <p className="mt-1 text-xs text-slate-500">
            Five-agent architecture
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <BrainCircuit className="mb-3 text-green-400" size={24} />
          <p className="text-sm text-slate-400">Implemented Agents</p>
          <h2 className="mt-2 text-3xl font-bold">{implementedAgents}</h2>
          <p className="mt-1 text-xs text-slate-500">
            Research, Analysis, Resource, Planning, and Decision Agents
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <Plane className="mb-3 text-amber-400" size={24} />
          <p className="text-sm text-slate-400">Flight and Staff Availability</p>
          <h2 className="mt-2 text-xl font-bold">Integrated</h2>
          <p className="mt-1 text-xs text-slate-500">
            Shared backend tool
          </p>
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900 p-6">
        <div className="mb-5">
          <h2 className="text-xl font-semibold">
            Agent Workflow
          </h2>

          <p className="mt-1 text-sm text-slate-400">
            Implemented agents and currently recorded Decision Agent runs.
          </p>
        </div>

        <div className="space-y-3">
          {agents.map((agent) => {
            const Icon = agent.icon;

            return (
              <div
                key={agent.name}
                className="flex items-center justify-between gap-4 rounded-lg border border-slate-800 bg-slate-950 p-4"
              >
                <div className="flex items-center gap-4">
                  <div className="rounded-lg bg-sky-500/10 p-3">
                    <Icon className="text-sky-400" size={22} />
                  </div>

                  <div>
                    <h3 className="font-semibold text-white">
                      {agent.name}
                    </h3>

                    <p className="mt-1 text-sm text-slate-400">
                      {agent.description}
                    </p>
                  </div>
                </div>

                <span
                  className={`rounded-full px-3 py-1 text-xs font-semibold ${
                    agent.status === "Implemented"
                      ? "bg-green-500/10 text-green-400"
                      : "bg-amber-500/10 text-amber-400"
                  }`}
                >
                  {agent.status}
                </span>
              </div>
            );
          })}
        </div>
      </div>

      <section className="rounded-xl border border-slate-800 bg-slate-900 p-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-xl font-semibold">Decision Agent Execution History</h2>
            <p className="mt-1 text-sm text-slate-400">Bounded operational summaries only; prompts and credentials are not shown.</p>
          </div>
          <button type="button" onClick={loadRuns} disabled={loading} className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-300 disabled:opacity-50">
            {loading ? "Refreshing…" : "Refresh"}
          </button>
        </div>
        {error && <p role="alert" className="mb-3 rounded-lg bg-rose-950 p-3 text-sm text-rose-200">{error}</p>}
        {loading ? (
          <p className="text-sm text-slate-400">Loading agent runs…</p>
        ) : runs.length === 0 ? (
          <p className="text-sm text-slate-400">No Decision Agent runs have been recorded.</p>
        ) : (
          <div className="space-y-3">
            {runs.map((run) => (
              <article key={run.workflow_id} className="rounded-lg border border-slate-800 bg-slate-950 p-4">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <h3 className="font-semibold text-white">{run.agent_name}</h3>
                    <p className="mt-1 break-all font-mono text-xs text-slate-500">{run.workflow_id}</p>
                  </div>
                  <span className={`text-xs font-semibold ${runStatusStyles[run.status] || "text-slate-300"}`}>{run.status}</span>
                </div>
                <div className="mt-3 grid gap-2 text-xs text-slate-400 sm:grid-cols-2 lg:grid-cols-4">
                  <p>Start: {run.start_time || "Unavailable"}</p>
                  <p>End: {run.end_time || "Unavailable"}</p>
                  <p>Duration: {run.duration_ms} ms</p>
                  <p>Model: {run.model_status}</p>
                  <p>Rules evaluated: {run.rules_evaluated}</p>
                  <p>Findings: {run.findings_generated}</p>
                  <p>Decisions proposed: {run.decisions_proposed}</p>
                  <p>Data sources: {run.data_sources.join(", ") || "None"}</p>
                </div>
                {run.errors.length > 0 && (
                  <ul className="mt-3 list-disc pl-5 text-xs text-amber-200">
                    {run.errors.map((item, index) => <li key={`${item.code}-${index}`}>{item.code}: {item.message}</li>)}
                  </ul>
                )}
              </article>
            ))}
          </div>
        )}
      </section>

      <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
        <h2 className="text-lg font-semibold">
          Integration Status
        </h2>

        <p className="mt-2 text-sm text-slate-400">
          The Decision Agent runs explicit airport analyses, records evidence and rule findings,
          and routes validated advisory recommendations through the existing administrator review
          and audit workflow. It does not execute airport operations.
        </p>
      </div>
    </div>
  );
}