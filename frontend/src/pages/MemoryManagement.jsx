import { useEffect, useState } from "react";
import api from "../api";
import { getRealWorldEligibilityLabel } from "../utils/decisionEvidence";

const MEMORY_TYPES = ["incident", "decision", "action"];
const STATUS_TYPES = ["pending", "verified", "rejected"];

export default function MemoryManagement({ userRole }) {
  const [summary, setSummary] = useState(null);
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [limit] = useState(25);
  const [offset, setOffset] = useState(0);
  const [filters, setFilters] = useState({
    airport: "",
    memory_type: "",
    verification_status: "",
    workflow_id: "",
    flight_number: "",
  });
  const [selected, setSelected] = useState(null);
  const [reviewEvidence, setReviewEvidence] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [workflowContext, setWorkflowContext] = useState(null);
  async function load() {
    setLoading(true);
    setError("");
    try {
      const params = { limit, offset };
      Object.entries(filters).forEach(([key, value]) => {
        if (value.trim()) params[key] = value.trim();
      });
      params.airport = params.airport?.toUpperCase();
      params.flight_number = params.flight_number?.toUpperCase();

      const [summaryResponse, listResponse] = await Promise.all([
        api.get("/memories/summary"),
        api.get("/memories", { params }),
      ]);
      setSummary(summaryResponse.data);
      setItems(listResponse.data.items || []);
      setTotal(listResponse.data.total || 0);
    } catch (err) {
      setError(err.response?.data?.detail || "Unable to load memory records.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, [offset]);

  function updateFilter(key, value) {
    setFilters((current) => ({ ...current, [key]: value }));
  }

  async function review(decision) {
    if (!selected || !reviewEvidence.trim()) {
      setError("Review evidence is required.");
      return;
    }
    try {
      await api.patch(`/memories/${selected.memory_id}/review`, {
        decision,
        evidence: { review_note: reviewEvidence.trim() },
      });
      setSelected(null);
      setReviewEvidence("");
      await load();
    } catch (err) {
      setError(err.response?.data?.detail || "Unable to review memory.");
    }
  }

  async function loadWorkflowContext() {
    if (!filters.workflow_id.trim()) {
      setError("Enter a workflow ID to load short-term context.");
      return;
    }
    setError("");
    try {
      const response = await api.get(
        `/memories/workflows/${encodeURIComponent(filters.workflow_id.trim())}/context`
      );
      setWorkflowContext(response.data);
    } catch (err) {
      setWorkflowContext(null);
      setError(err.response?.data?.detail || "Short-term context not found.");
    }
  }

  const cards = summary
    ? [
        ["Total", summary.total_memories],
        ["Short-term", summary.short_term_active_contexts],
        ["Verified", summary.verified_memories],
        ["Unverified", summary.unverified_memories],
        ["Incidents", summary.incidents],
        ["Decisions", summary.decisions],
        ["Actions", summary.actions],
        ["Outcomes", summary.outcomes],
        ["Lessons", summary.lessons],
      ]
    : [];

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Memory Management</h1>
        <p className="mt-1 text-sm text-slate-400">
          Browse operational memory and review eligible records.
        </p>
      </div>

      {error && (
        <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-300">
          {error}
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-9">
        {cards.map(([label, count]) => (
          <div key={label} className="rounded-xl border border-slate-700 bg-slate-900 p-4">
            <p className="text-xs text-slate-400">{label}</p>
            <p className="mt-2 text-2xl font-bold">{count}</p>
          </div>
        ))}
      </div>

      <div className="grid grid-cols-1 gap-3 rounded-xl border border-slate-700 bg-slate-900 p-4 md:grid-cols-3 xl:grid-cols-6">
        <input
          className="rounded border border-slate-700 bg-slate-950 px-3 py-2"
          placeholder="Airport"
          value={filters.airport}
          onChange={(event) => updateFilter("airport", event.target.value)}
        />
        <select
          className="rounded border border-slate-700 bg-slate-950 px-3 py-2"
          value={filters.memory_type}
          onChange={(event) => updateFilter("memory_type", event.target.value)}
        >
          <option value="">All types</option>
          {MEMORY_TYPES.map((type) => <option key={type} value={type}>{type}</option>)}
        </select>
        <select
          className="rounded border border-slate-700 bg-slate-950 px-3 py-2"
          value={filters.verification_status}
          onChange={(event) => updateFilter("verification_status", event.target.value)}
        >
          <option value="">All statuses</option>
          {STATUS_TYPES.map((status) => <option key={status} value={status}>{status}</option>)}
        </select>
        <input
          className="rounded border border-slate-700 bg-slate-950 px-3 py-2"
          placeholder="Workflow ID"
          value={filters.workflow_id}
          onChange={(event) => updateFilter("workflow_id", event.target.value)}
        />
        <input
          className="rounded border border-slate-700 bg-slate-950 px-3 py-2"
          placeholder="Flight"
          value={filters.flight_number}
          onChange={(event) => updateFilter("flight_number", event.target.value)}
        />
        <button
          type="button"
          onClick={() => {
            if (offset === 0) load();
            else setOffset(0);
          }}
          className="rounded bg-cyan-500 px-4 py-2 font-semibold text-slate-950"
        >
          Apply
        </button>
      </div>

      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          onClick={loadWorkflowContext}
          className="rounded border border-cyan-400/30 bg-cyan-400/10 px-4 py-2 text-sm text-cyan-300"
        >
          Load Short-term Context
        </button>
      </div>

      {workflowContext && (
        <div className="rounded-xl border border-cyan-400/20 bg-slate-900 p-4">
          <h2 className="font-semibold">Short-term Workflow Context</h2>
          <p className="mt-1 text-xs text-slate-500">
            Expires: {workflowContext.expires_at || "No expiration"}
          </p>
          <pre className="mt-3 max-h-64 overflow-auto rounded bg-slate-950 p-3 text-xs text-slate-300">
            {JSON.stringify(workflowContext, null, 2)}
          </pre>
        </div>
      )}

      <div className="overflow-x-auto rounded-xl border border-slate-700 bg-slate-900">
        {loading ? (
          <p className="p-6 text-slate-400">Loading memories...</p>
        ) : items.length === 0 ? (
          <p className="p-6 text-slate-400">No memory records match the filters.</p>
        ) : (
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-700 text-slate-400">
              <tr>
                <th className="p-3">Type</th>
                <th className="p-3">Airport</th>
                <th className="p-3">Summary</th>
                <th className="p-3">Status</th>
                <th className="p-3">Created</th>
              </tr>
            </thead>
            <tbody>
              {items.map((memory) => (
                <tr
                  key={memory.memory_id}
                  className="cursor-pointer border-b border-slate-800 hover:bg-slate-800"
                  onClick={() => setSelected(memory)}
                >
                  <td className="p-3 capitalize">{memory.memory_type}</td>
                  <td className="p-3">{memory.airport}</td>
                  <td className="max-w-xl p-3">{memory.summary}</td>
                  <td className="p-3">
                    <div className="flex flex-col gap-1">
                      <span className={memory.verification_status === "verified" ? "text-green-400" : "text-amber-300"}>
                        {memory.verification_status}
                      </span>
                      {memory.record_class === "synthetic_test" && (
                        <span className="text-[10px] font-semibold uppercase text-orange-300">
                          Synthetic test - not real-world evidence
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="p-3 text-slate-400">{memory.created_at || "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="flex items-center justify-between">
        <span className="text-sm text-slate-400">{total} records</span>
        <div className="flex gap-2">
          <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))} className="rounded border border-slate-700 px-3 py-2 disabled:opacity-40">
            Previous
          </button>
          <button type="button" disabled={offset + limit >= total} onClick={() => setOffset(offset + limit)} className="rounded border border-slate-700 px-3 py-2 disabled:opacity-40">
            Next
          </button>
        </div>
      </div>

      {selected && (
        <div className="rounded-xl border border-slate-700 bg-slate-900 p-5">
          <div className="flex items-start justify-between gap-4">
            <div>
              <h2 className="text-lg font-bold">Memory Details</h2>
              <p className="mt-1 text-xs text-slate-500">{selected.memory_id}</p>
            </div>
            <button type="button" onClick={() => setSelected(null)} className="text-slate-400">Close</button>
          </div>
          <dl className="mt-4 grid gap-3 md:grid-cols-2">
            <div><dt className="text-xs text-slate-500">Type</dt><dd>{selected.memory_type}</dd></div>
            <div><dt className="text-xs text-slate-500">Airport</dt><dd>{selected.airport}</dd></div>
            <div><dt className="text-xs text-slate-500">Workflow</dt><dd>{selected.workflow_id || "-"}</dd></div>
            <div><dt className="text-xs text-slate-500">Proposal</dt><dd>{selected.action_id || selected.proposal_id || "-"}</dd></div>
            <div><dt className="text-xs text-slate-500">Verification</dt><dd>{selected.verification_status}</dd></div>
            <div><dt className="text-xs text-slate-500">Outcome</dt><dd>{selected.outcome_status || "-"}</dd></div>
            <div><dt className="text-xs text-slate-500">Record class</dt><dd>{selected.record_class || "operational"}</dd></div>
            <div><dt className="text-xs text-slate-500">Real-world eligible</dt><dd>{getRealWorldEligibilityLabel(selected.real_world_eligible)}</dd></div>
          </dl>
          <p className="mt-4">{selected.summary}</p>
          <pre className="mt-4 max-h-48 overflow-auto rounded bg-slate-950 p-3 text-xs text-slate-300">
            {JSON.stringify(selected.evidence || {}, null, 2)}
          </pre>

          {userRole === "admin" && selected.verification_status === "pending" && (
            <div className="mt-4 space-y-3">
              <textarea
                className="w-full rounded border border-slate-700 bg-slate-950 p-3"
                rows={3}
                placeholder="Verification evidence or review note"
                value={reviewEvidence}
                onChange={(event) => setReviewEvidence(event.target.value)}
              />
              <div className="flex gap-2">
                <button type="button" onClick={() => review("verified")} className="rounded bg-green-500 px-4 py-2 font-semibold text-slate-950">Verify</button>
                <button type="button" onClick={() => review("rejected")} className="rounded bg-red-500 px-4 py-2 font-semibold text-white">Reject</button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}