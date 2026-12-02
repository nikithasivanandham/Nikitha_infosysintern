import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertCircle,
  BrainCircuit,
  CheckCircle2,
  ClipboardList,
  LoaderCircle,
  Plane,
  Play,
  Search,
} from "lucide-react";

import api from "../api";
import { normalizeWorkflowResponse } from "../utils/workflowResponse.js";
import { normalizePlanningWorkflowInput } from "../utils/planningWorkflowInput.js";
import WorkflowResultPanels from "./WorkflowResultPanels.jsx";

const cardClass = "rounded-xl border border-slate-800 bg-slate-900 p-5";
const fieldClass =
  "w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-3 text-sm text-white outline-none focus:border-sky-400";

function errorMessage(error, action) {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => item?.msg)
      .filter((message) => typeof message === "string");
    if (messages.length) return messages.join(" ");
  }
  if (detail && typeof detail === "object" && detail.message) {
    return detail.message;
  }
  if (error?.response?.status === 401) {
    return "Your session expired or is invalid. Sign in again.";
  }
  if (error?.response?.status === 403) {
    return `You are not authorized to ${action}.`;
  }
  if ([408, 504].includes(error?.response?.status) ||
      ["ECONNABORTED", "ETIMEDOUT"].includes(error?.code)) {
    return "The request timed out. Check the workflow status by retrieving its ID before retrying.";
  }
  if (error?.request && !error?.response) {
    return "The backend did not return a response. Check the API connection and retrieve the workflow before retrying.";
  }
  return error?.message || `Unable to ${action}.`;
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function WorkflowResults({ workflow }) {
  const input = workflow.input_data || {};
  const planning = workflow.planning_result;
  const flightNumbers = asArray(input.affected_flights);
  const persisted =
    Boolean(workflow.workflow_id && planning) &&
    !["failed", "pending"].includes(String(workflow.status || "").toLowerCase());
  return (
    <section className="space-y-5">
      <div className={cardClass}>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <Plane size={19} className="text-sky-400" />
              <h3 className="font-semibold text-white">Workflow results</h3>
            </div>
            <p className="mt-2 break-all font-mono text-xs text-slate-400">
              Workflow ID: {workflow.workflow_id || "Unavailable"}
            </p>
          </div>
          <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-3 py-1 text-xs text-sky-200">
            {workflow.status || "Status unavailable"}
          </span>
        </div>
        <dl className="mt-4 grid gap-3 sm:grid-cols-2">
          <div>
            <dt className="text-xs text-slate-500">Airport</dt>
            <dd className="mt-1 text-sm text-white">{input.airport || "Unknown"}</dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500">Affected flights</dt>
            <dd className="mt-1 break-words text-sm text-white">
              {flightNumbers.length ? flightNumbers.join(", ") : "None recorded"}
            </dd>
          </div>
          <div className="sm:col-span-2">
            <dt className="text-xs text-slate-500">Disruption details (reported, not independently verified)</dt>
            <dd className="mt-1 whitespace-pre-wrap text-sm text-slate-200">
              {input.disruption || "None recorded"}
            </dd>
          </div>
        </dl>
        {persisted && (
          <Link
            to={`/action-proposals?workflow_id=${encodeURIComponent(workflow.workflow_id)}`}
            className="mt-5 inline-flex items-center gap-2 rounded-lg bg-sky-400 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-300"
          >
            <Play size={16} />
            Generate Action Proposals
          </Link>
        )}
        {workflow.workflow_id && !persisted && (
          <p className="mt-4 text-sm text-amber-200">
            Proposal generation is unavailable until a planning result has been persisted.
          </p>
        )}
      </div>

      <WorkflowResultPanels workflow={workflow} />

      <p className="text-xs leading-5 text-slate-500">
        Workflow outputs are advisory. Reported disruption text is user-provided context, not verified evidence. No operational action is executed automatically.
      </p>
    </section>
  );
}

export default function AirportPlanningWorkflow() {
  const [airport, setAirport] = useState("");
  const [disruption, setDisruption] = useState("");
  const [affectedFlights, setAffectedFlights] = useState("");
  const [workflowId, setWorkflowId] = useState("");
  const [selectedWorkflow, setSelectedWorkflow] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [retrieving, setRetrieving] = useState(false);
  const [error, setError] = useState("");
  const [retrievalError, setRetrievalError] = useState("");
  const submittingRef = useRef(false);
  const retrievingRef = useRef(false);

  async function handleSubmit(event) {
    event.preventDefault();
    if (submittingRef.current) return;
    setError("");

    let inputData;
    try {
      inputData = normalizePlanningWorkflowInput({
        airport,
        disruption,
        affectedFlights,
      });
    } catch (validationError) {
      setError(validationError.message);
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    setSelectedWorkflow(null);
    try {
      const response = await api.post("/workflows/", {
        workflow_type: "airport_disruption",
        input_data: inputData,
      });
      const workflow = normalizeWorkflowResponse(response.data);
      setSelectedWorkflow(workflow);
      if (workflow.workflow_id) setWorkflowId(workflow.workflow_id);
    } catch (requestError) {
      setError(errorMessage(requestError, "run the planning workflow"));
      const detail = requestError?.response?.data?.detail;
      const failedId =
        detail && typeof detail === "object" ? detail.workflow_id : null;
      if (typeof failedId === "string" && failedId.trim()) {
        setWorkflowId(failedId);
        try {
          const response = await api.get(
            `/workflows/${encodeURIComponent(failedId)}`,
          );
          setSelectedWorkflow(normalizeWorkflowResponse(response.data));
        } catch (retrievalRequestError) {
          console.error("Could not retrieve the failed workflow record:", retrievalRequestError);
        }
      }
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  async function handleRetrieve(event) {
    event.preventDefault();
    if (retrievingRef.current) return;
    const requestedId = workflowId.trim();
    if (!requestedId) {
      setRetrievalError("Enter a workflow ID.");
      return;
    }

    retrievingRef.current = true;
    setRetrieving(true);
    setRetrievalError("");
    try {
      const response = await api.get(
        `/workflows/${encodeURIComponent(requestedId)}`,
      );
      setSelectedWorkflow(normalizeWorkflowResponse(response.data));
    } catch (requestError) {
      setRetrievalError(errorMessage(requestError, "retrieve this workflow"));
    } finally {
      retrievingRef.current = false;
      setRetrieving(false);
    }
  }

  return (
    <section className="space-y-5">
      <div className={cardClass}>
        <div className="mb-5 flex items-center gap-2">
          <BrainCircuit size={20} className="text-sky-400" />
          <h2 className="font-semibold text-white">Start Airport Workflow</h2>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <label className="block text-sm text-slate-300" htmlFor="planning-airport">
            Airport Code
            <input
              id="planning-airport"
              value={airport}
              onChange={(event) => setAirport(event.target.value.toUpperCase())}
              placeholder="IATA or ICAO code"
              maxLength={4}
              autoComplete="off"
              className={`${fieldClass} mt-2`}
              required
            />
          </label>

          <label className="block text-sm text-slate-300" htmlFor="planning-disruption">
            Disruption Details
            <textarea
              id="planning-disruption"
              value={disruption}
              onChange={(event) => setDisruption(event.target.value)}
              placeholder="Describe the reported disruption, such as a delay, weather condition, gate conflict, runway restriction, or staff shortage."
              rows={4}
              maxLength={4000}
              className={`${fieldClass} mt-2`}
              required
            />
            <span className="mt-1 block text-xs text-slate-500">
              This description is treated as reported context, not independently verified evidence.
            </span>
          </label>

          <label className="block text-sm text-slate-300" htmlFor="planning-flights">
            Affected Flight Numbers
            <input
              id="planning-flights"
              value={affectedFlights}
              onChange={(event) => setAffectedFlights(event.target.value)}
              placeholder="AI101, 6E202"
              autoComplete="off"
              className={`${fieldClass} mt-2`}
              required
            />
            <span className="mt-1 block text-xs text-slate-500">
              Separate flight identifiers with commas. Whitespace is removed and duplicates are ignored.
            </span>
          </label>

          {error && (
            <p role="alert" className="flex gap-2 rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-300">
              <AlertCircle size={18} className="shrink-0" />
              {error}
            </p>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="flex w-full items-center justify-center gap-2 rounded-lg bg-sky-400 px-4 py-3 font-semibold text-slate-950 hover:bg-sky-300 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {submitting ? (
              <>
                <LoaderCircle size={18} className="animate-spin" />
                Running Workflow...
              </>
            ) : (
              <>
                <Play size={18} />
                Run Planning Workflow
              </>
            )}
          </button>
        </form>
      </div>

      <div className={cardClass}>
        <div className="mb-4 flex items-center gap-2">
          <Search size={20} className="text-sky-400" />
          <h2 className="font-semibold text-white">Retrieve Existing Workflow</h2>
        </div>
        <form onSubmit={handleRetrieve} className="flex flex-col gap-3 sm:flex-row">
          <input
            value={workflowId}
            onChange={(event) => setWorkflowId(event.target.value)}
            placeholder="Enter workflow ID"
            aria-label="Workflow ID"
            className={`${fieldClass} min-w-0 flex-1`}
            required
          />
          <button
            type="submit"
            disabled={retrieving}
            className="flex items-center justify-center gap-2 rounded-lg bg-sky-400 px-5 py-3 font-semibold text-slate-950 hover:bg-sky-300 disabled:opacity-60"
          >
            {retrieving ? (
              <>
                <LoaderCircle size={18} className="animate-spin" />
                Retrieving...
              </>
            ) : (
              <>
                <Search size={18} />
                Retrieve Workflow
              </>
            )}
          </button>
        </form>
        {retrievalError && (
          <p role="alert" className="mt-3 rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-300">
            {retrievalError}
          </p>
        )}
        {selectedWorkflow && (
          <p role="status" className="mt-3 flex items-center gap-2 text-sm text-emerald-300">
            <CheckCircle2 size={16} />
            Persisted workflow results are displayed below.
          </p>
        )}
      </div>

      {selectedWorkflow ? (
        <WorkflowResults workflow={selectedWorkflow} />
      ) : (
        <div className={`${cardClass} py-8 text-center`}>
          <ClipboardList size={34} className="mx-auto mb-3 text-slate-600" />
          <p className="font-medium text-slate-300">No planning workflow selected</p>
          <p className="mt-2 text-sm text-slate-500">
            Run a planning workflow or retrieve a saved workflow ID to view its complete results.
          </p>
        </div>
      )}
    </section>
  );
}
