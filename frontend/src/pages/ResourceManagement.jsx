import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Layers, ArrowUpRight, AlertTriangle, RefreshCw, Search } from "lucide-react";
import api from "../api";
import {
  deriveResourceFreshness,
  getAuthenticatedSessionKey,
  getResourceAssessment,
  getResourceManagementView,
  runResourceAssessmentOnce,
  saveResourceAssessment,
  saveResourceManagementView,
} from "../services/resourceManagementState";
import {
  filterGateAssessments,
  formatGateFlightNumber,
  formatGateTime,
  getFlightStatusLabel,
  getReportedValue,
  getScheduledMovementTime,
} from "../services/resourceManagementGates";
import {
  getAirportStaffAssessments,
  getResourceStaffName,
  getResourceStaffTask,
  hasLegacyStaffNameSchema,
} from "../services/resourceManagementStaff";

const DEFAULT_GATE_TABLE_PREFERENCES = {
  search: "",
  direction: "all",
};

export default function ResourceManagement() {
  const [initialState] = useState(() => {
    const sessionKey = getAuthenticatedSessionKey();
    const view = getResourceManagementView(sessionKey);
    const airport = view?.selectedAirport || "";
    const dataMode = view?.lastDataMode || view?.result?.data_mode || "unknown";
    const cached = getResourceAssessment(sessionKey, airport, dataMode);
    const result = cached?.result || (
      view?.result?.airport_code?.toUpperCase() === airport
        ? view.result
        : null
    );
    return { sessionKey, view, airport, dataMode, result };
  });
  const sessionKey = initialState.sessionKey;
  const [airport, setAirport] = useState(initialState.airport);
  const [airportName, setAirportName] = useState(
    initialState.view?.selectedAirportName || initialState.airport,
  );
  const [airportQuery, setAirportQuery] = useState(
    initialState.view?.airportQuery || initialState.airport,
  );
  const [searchResults, setSearchResults] = useState(
    initialState.view?.searchResults || [],
  );
  const [result, setResult] = useState(initialState.result);
  const [gateTablePreferences, setGateTablePreferences] = useState(() => {
    const saved = initialState.view?.gateTablePreferences || {};
    return {
      ...DEFAULT_GATE_TABLE_PREFERENCES,
      search: String(saved.search || ""),
      direction: ["all", "arrival", "departure"].includes(saved.direction)
        ? saved.direction
        : "all",
    };
  });
  const [loadingAirport, setLoadingAirport] = useState("");
  const [searching, setSearching] = useState(false);
  const [freshnessNow, setFreshnessNow] = useState(Date.now());
  const loading = Boolean(loadingAirport);
  const [error, setError] = useState("");
  const [searchError, setSearchError] = useState("");
  const mounted = useRef(false);
  const assessmentSequence = useRef(0);
  const searchSequence = useRef(0);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      assessmentSequence.current += 1;
      searchSequence.current += 1;
    };
  }, []);

  useEffect(() => {
    const timer = window.setInterval(() => setFreshnessNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);


  useEffect(() => {
    saveResourceManagementView(sessionKey, {
      selectedAirport: airport,
      selectedAirportName: airportName,
      airportQuery,
      searchResults,
      result: result?.airport_code?.toUpperCase() === airport ? result : null,
      lastDataMode: result?.data_mode || initialState.dataMode,
      gateTablePreferences,
    });
  }, [
    sessionKey,
    airport,
    airportName,
    airportQuery,
    searchResults,
    result,
    initialState.dataMode,
    gateTablePreferences,
  ]);

  async function searchAirports(event) {
    event.preventDefault();
    const query = airportQuery.trim();
    if (!query) {
      setSearchError("Enter an airport code, name, or city.");
      return;
    }

    const sequence = ++searchSequence.current;
    setSearching(true);
    setSearchError("");
    setSearchResults([]);
    try {
      const response = await api.get("/api/airport-board/search", {
        params: { q: query },
      });
      if (mounted.current && searchSequence.current === sequence) {
        setSearchResults(response.data.airports || []);
        if (!(response.data.airports || []).length) {
          setSearchError("No matching airport was found.");
        }
      }
    } catch (requestError) {
      if (mounted.current && searchSequence.current === sequence) {
        setSearchError(
          requestError.response?.data?.detail || "Airport search is unavailable.",
        );
      }
    } finally {
      if (mounted.current && searchSequence.current === sequence) {
        setSearching(false);
      }
    }
  }

  function selectAirport(selected) {
    const selectedAirport = String(selected?.code || "").trim().toUpperCase();
    if (!/^[A-Z]{3,4}$/.test(selectedAirport)) return;

    assessmentSequence.current += 1;
    searchSequence.current += 1;
    setSearching(false);
    setLoadingAirport("");
    const dataMode = result?.data_mode || initialState.dataMode;
    const cached = getResourceAssessment(sessionKey, selectedAirport, dataMode);
    const cachedResult = cached?.result?.airport_code?.toUpperCase() === selectedAirport
      ? cached.result
      : null;
    setAirport(selectedAirport);
    setAirportName(selected.name || selectedAirport);
    setAirportQuery(selectedAirport);
    setSearchResults([]);
    setError("");
    setSearchError("");
    setResult(cachedResult);
  }

  async function assess() {
    const selectedAirport = airport.trim().toUpperCase();
    if (!/^[A-Z]{3,4}$/.test(selectedAirport) || loadingAirport) {
      if (!/^[A-Z]{3,4}$/.test(selectedAirport)) {
        setError("Search for and select a valid airport before assessing.");
      }
      return;
    }

    const sequence = ++assessmentSequence.current;
    const dataMode = result?.data_mode || initialState.dataMode;
    setLoadingAirport(selectedAirport);
    setError("");
    try {
      const assessment = await runResourceAssessmentOnce(
        sessionKey,
        selectedAirport,
        dataMode,
        async () => {
          const response = await api.post("/api/resources/assessment", {
            airport_code: selectedAirport,
            flight_numbers: [],
            horizon_minutes: 240,
            bucket_minutes: 60,
          });
          return response.data;
        },
      );
      if (sessionKey !== getAuthenticatedSessionKey()) return;
      if (assessment?.airport_code?.toUpperCase() !== selectedAirport) {
        throw new Error("Assessment response airport did not match the selected airport.");
      }
      if (hasLegacyStaffNameSchema(
        assessment?.staff_assessments,
        assessment?.staff_name_mapping_version,
      )) {
        throw new Error(
          "The Resource Agent response does not include staff names. Restart the backend and reassess; the saved flight snapshot will be reused",
        );
      }
      saveResourceAssessment(
        sessionKey,
        selectedAirport,
        assessment.data_mode || dataMode,
        assessment,
      );
      if (
        mounted.current
        && assessmentSequence.current === sequence
        && airport === selectedAirport
      ) {
        setResult(assessment);
      }
    } catch (requestError) {
      if (mounted.current && assessmentSequence.current === sequence) {
        const detail = requestError.response?.data?.detail;
        const message = typeof detail === "string"
          ? detail
          : detail?.message || requestError.message || "Unable to assess resources.";
        const previousTimestamp = result?.assessment_timestamp
          ? ` The previous successful assessment from ${result.assessment_timestamp} remains displayed.`
          : "";
        setError(`Reassessment failed: ${message}.${previousTimestamp}`);
      }
    } finally {
      if (mounted.current && assessmentSequence.current === sequence) {
        setLoadingAirport("");
      }
    }
  }

  function updateGateTablePreference(key, value) {
    setGateTablePreferences((current) => ({ ...current, [key]: value }));
  }

  const conflicts = result?.conflicts || [];
  const shortages = result?.shortages || [];
  const gates = result?.gate_assessments || [];
  const assignedGates = gates.filter((gate) => Boolean(getReportedValue(gate.assigned_gate)));
  const unassignedGates = gates.filter((gate) => !getReportedValue(gate.assigned_gate));
  const visibleGateRows = useMemo(
    () => filterGateAssessments(gates, gateTablePreferences),
    [gates, gateTablePreferences],
  );
  const runways = result?.runway_assessments || [];
  const displayedRunways = runways.filter((runway) => runway.runway_code !== "UNKNOWN");
  const staff = result?.staff_assessments || [];
  const forecasts = result?.demand_forecasts || [];
  const displayedFreshness = deriveResourceFreshness(result, freshnessNow);
  const airportTimezone = getReportedValue(result?.airport_timezone);
  const flightCoverage = result?.flight_coverage || {};
  const resourceCoverage = result?.resource_coverage || {};
  const dataSources = (result?.data_sources || []).filter(Boolean);
  const confirmedConflicts = result?.confirmed_conflicts ?? conflicts.filter((item) => item.status === "CONFIRMED").length;
  const potentialConflicts = result?.potential_conflicts ?? conflicts.filter((item) => item.status === "POTENTIAL").length;
  const confirmedShortages = result?.confirmed_shortages ?? shortages.length;
  const unknownConditions = result?.unknown_resource_conditions || [];
  const flightReportCount = flightCoverage.records_received ?? 0;
  const assessedFlightCount = flightCoverage.assessed ?? gates.length;
  const assignmentCoverage = gates.length
    ? `${((assignedGates.length / gates.length) * 100).toFixed(1)}%`
    : "unavailable";
  const physicalRunwayCount = displayedRunways.filter(
    (runway) => runway.infrastructure_listed,
  ).length;
  const verifiedRunwayCount = displayedRunways.filter(
    (runway) => runway.verified && runway.status !== "UNKNOWN",
  ).length;
  const staffRecords = getAirportStaffAssessments(
    staff,
    result?.airport_code || airport,
  );
  const legacyStaffNames = hasLegacyStaffNameSchema(
    staffRecords,
    result?.staff_name_mapping_version,
  );
  const staffWithShiftEvidence = resourceCoverage.staff_with_shift_evidence
    ?? staffRecords.filter((member) => (member.shift_coverage || []).length > 0).length;
  const snapshotIsStale = displayedFreshness.stale === true
    || displayedFreshness.snapshot_status === "STALE_CACHED";
  const snapshotEvidenceStatus = snapshotIsStale
    ? "stale"
    : flightReportCount === 0
      ? "unavailable"
      : assessedFlightCount < flightReportCount
        ? "partial"
        : "available";
  const gateEvidenceStatus = snapshotIsStale
    ? "stale"
    : gates.length === 0
      ? "unavailable"
      : unassignedGates.length === 0
        ? "available"
        : assignedGates.length > 0
          ? "partial"
          : "unavailable";
  const runwayEvidenceStatus = physicalRunwayCount === 0
    ? "unavailable"
    : verifiedRunwayCount === 0
      ? "unverified"
      : verifiedRunwayCount < physicalRunwayCount
        ? "partial"
        : "available";
  const staffEvidenceStatus = staffRecords.length === 0 ? "unavailable" : "unverified";
  const movementDemand = forecasts.reduce(
    (totals, forecast) => ({
      arrivals: totals.arrivals + (forecast.arrival_count || 0),
      departures: totals.departures + (forecast.departure_count || 0),
    }),
    { arrivals: 0, departures: 0 },
  );

  return (
    <div className="space-y-6 p-6">
      <section className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            <Layers size={28} className="text-sky-400" />
            <h1 className="text-2xl font-bold text-white">Resource Management</h1>
          </div>
          <p className="mt-2 text-sm text-slate-400">
            Deterministic airport resource assessment using saved and recorded local evidence.
          </p>
          <Link to="/flights" className="mt-2 inline-block text-sm text-cyan-400 hover:underline">Open Flight Operations</Link>
        </div>
        <div className="space-y-2">
          <p className="text-right text-sm text-slate-300">
            Selected airport: <strong className="text-white">{airportName || "None"}</strong>
            {airport && ` (${airport})`}
          </p>
          <form onSubmit={searchAirports} className="flex flex-wrap justify-end gap-2">
            <label htmlFor="resource-airport-search" className="sr-only">
              Search airport by code, name, or city
            </label>
            <input
              id="resource-airport-search"
              value={airportQuery}
              onChange={(event) => {
                setAirportQuery(event.target.value);
                setSearchError("");
                setSearchResults([]);
              }}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
              aria-label="Search airport by code, name, or city"
              placeholder="Airport code, name, or city"
            />
            <button type="submit" disabled={searching} className="flex items-center gap-2 rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 disabled:opacity-50">
              <Search size={16} /> {searching ? "Searching..." : "Search airports"}
            </button>
            <button type="button" onClick={assess} disabled={!airport || loading} className="flex items-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
              <RefreshCw size={16} className={loading ? "animate-spin" : ""} /> {loading ? "Assessing..." : result ? "Reassess" : "Assess"}
            </button>
          </form>
          {searchError && <p role="alert" className="text-right text-sm text-rose-300">{searchError}</p>}
          {searchResults.length > 0 && (
            <div className="max-h-56 space-y-1 overflow-y-auto rounded-lg border border-slate-800 bg-slate-900 p-2">
              {searchResults.map((item, index) => (
                <button
                  type="button"
                  key={item.ident || item.code || index}
                  onClick={() => selectAirport(item)}
                  className="block w-full rounded px-3 py-2 text-left text-sm text-slate-200 hover:bg-slate-800"
                >
                  {item.name} · {item.city || "City unavailable"} · {item.country || "Country unavailable"} · {item.code}
                </button>
              ))}
            </div>
          )}
          <Link to="/resources" className="flex items-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500">
            Gate Availability Checker <ArrowUpRight size={16} />
          </Link>
          <Link to="/staff" className="flex items-center gap-2 rounded-lg border border-slate-700 px-4 py-2 text-sm font-medium text-slate-200 hover:bg-slate-800">
            Staff Allocation <ArrowUpRight size={16} />
          </Link>
        </div>
      </section>
      <section className="flex items-start gap-3 rounded-xl border border-amber-500/30 bg-amber-500/10 p-4">
        <AlertTriangle size={20} className="shrink-0 text-amber-400" />
        <div>
          <p className="font-semibold text-amber-400">Resource information and limitations</p>
          <p className="mt-1 text-sm text-slate-300">
            Flight and gate reports follow the backend data mode. Reported gate assignments do not establish occupancy or availability. The gate conflict checker uses separate local database records. Static runway identifiers do not establish current status; manual reports remain unverified. Refresh only when needed to conserve API quota.
          </p>
        </div>
      </section>
      {error && (
        <section className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-200">
          {error}
        </section>
      )}
      {!result && !loading && !error && (
        <section className="rounded-xl border border-slate-800 bg-slate-900 p-6 text-sm text-slate-400" role="status">
          {airport
            ? `No saved assessment for ${airportName} (${airport}). Click Assess when you are ready to review local evidence.`
            : "Search for and select an airport, then click Assess to review locally available resource evidence."}
        </section>
      )}
      {loading && (
        <section className="rounded-xl border border-sky-500/30 bg-sky-500/10 p-4 text-sm text-sky-200" role="status">
          Assessing resources for {airport.trim().toUpperCase()}…
        </section>
      )}
      {result && (
        <>
          <h2 className="text-lg font-semibold text-white">
            Assessment for {airportName || airport} ({airport})
          </h2>
          <section className="grid gap-3 md:grid-cols-2 xl:grid-cols-4" aria-label="Snapshot evidence">
            {[
              ["Data mode", result.data_mode || "unknown"],
              ["Snapshot status", displayedFreshness.snapshot_status || "unknown"],
              [
                "Flight snapshot coverage",
                `${flightCoverage.records_received ?? "unknown"} received · ${flightCoverage.assessed ?? "unknown"} assessed · ${flightCoverage.excluded ?? "unknown"} excluded · ${flightCoverage.duplicates_removed ?? 0} duplicates · ${flightCoverage.unprocessed ?? 0} unprocessed`,
              ],
              ["Data sources", dataSources.length ? dataSources.join(", ") : "unknown"],
              [
                "Provider snapshot",
                displayedFreshness.provider_retrieved_at
                  ? new Date(displayedFreshness.provider_retrieved_at).toLocaleString()
                  : "unknown",
              ],
              [
                "Snapshot age",
                Number.isFinite(displayedFreshness.age_seconds)
                  ? `${Math.floor(displayedFreshness.age_seconds)} seconds`
                  : "unknown",
              ],
              ["Cache status", displayedFreshness.cache_status || "unknown"],
              ["Snapshot freshness", displayedFreshness.stale === true ? "stale" : displayedFreshness.stale === false ? "current" : "unknown"],
              ["Snapshot fingerprint", result.snapshot_fingerprint || "unavailable"],
              ["Assessment time", result.assessment_timestamp || "unknown"],
            ].map(([label, value]) => (
              <div key={label} className="rounded-xl border border-slate-800 bg-slate-900 p-4">
                <p className="text-xs text-slate-400">{label}</p>
                <p className="mt-1 break-words text-sm font-medium text-white">{String(value)}</p>
              </div>
            ))}
          </section>

          <section className="grid gap-4 md:grid-cols-4">
            {[
              ["Assessment", result.assessment_status],
              ["Flights", result.flight_coverage?.available ?? 0],
              ["Confirmed conflicts", confirmedConflicts],
              ["Potential conflicts", potentialConflicts],
              ["Confirmed shortages", confirmedShortages],
              ["Unknown resources", unknownConditions.length],
            ].map(([label, value]) => (
              <div key={label} className="rounded-xl border border-slate-800 bg-slate-900 p-4">
                <p className="text-xs text-slate-400">{label}</p>
                <p className="mt-1 text-xl font-semibold text-white">{String(value)}</p>
              </div>
            ))}
          </section>

          {snapshotIsStale && (
            <section role="status" className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-sm text-amber-200">
              This assessment uses a stale snapshot from {displayedFreshness.provider_retrieved_at || "an unknown provider retrieval time"}. Treat movement forecasts and reports as retrospective; no automatic refresh was performed.
            </section>
          )}

          <section className="grid gap-3 md:grid-cols-2 xl:grid-cols-4" aria-label="Resource evidence coverage">
            {[
              {
                label: "Flight reports assessed",
                value: `${assessedFlightCount} / ${flightReportCount} received`,
                status: snapshotEvidenceStatus,
              },
              {
                label: "Gate assignments",
                value: `${assignedGates.length} reported · ${unassignedGates.length} missing · ${assignmentCoverage}`,
                status: gateEvidenceStatus,
              },
              {
                label: "Runway evidence",
                value: `${physicalRunwayCount} physical · ${verifiedRunwayCount} operationally verified`,
                status: runwayEvidenceStatus,
              },
              {
                label: "Staff evidence",
                value: staffRecords.length
                  ? `${staffWithShiftEvidence} / ${staffRecords.length} with local shift records`
                  : "No airport staff records",
                status: staffEvidenceStatus,
              },
            ].map(({ label, value, status }) => (
              <div key={label} className="rounded-xl border border-slate-800 bg-slate-900 p-4">
                <p className="text-xs text-slate-400">{label}</p>
                <p className="mt-1 text-xl font-semibold text-white">{String(value)}</p>
                <p className="mt-2 text-xs uppercase tracking-wide text-slate-400">Evidence: {status}</p>
              </div>
            ))}
            {gates.length !== flightReportCount && (
              <p className="text-xs text-slate-400 md:col-span-2 xl:col-span-4">
                Gate coverage is calculated among {gates.length} assessed reports of {flightReportCount} snapshot reports.
              </p>
            )}
            {staffRecords.length > 0 && (
              <p className="text-xs text-slate-400 md:col-span-2 xl:col-span-4">
                Staff information comes from the local operational database; current attendance and availability are unverified. Evidence freshness is unknown unless a source timestamp is supplied.
              </p>
            )}
          </section>

          <section className="grid gap-3 md:grid-cols-2">
            <div className="rounded-xl border border-slate-800 bg-slate-900 p-4">
              <h2 className="font-semibold text-white">Movement demand within forecast horizon</h2>
              <p className="mt-2 text-sm text-slate-300">
                Arrivals {movementDemand.arrivals} · Departures {movementDemand.departures}
              </p>
              <p className="mt-1 text-xs text-slate-400">
                Snapshot-derived scheduled, estimated, or observed movements; not runway capacity or clearance.
              </p>
            </div>
          </section>

          <section className="grid gap-4 lg:grid-cols-2">
            <div className="min-w-0 rounded-xl border border-slate-800 bg-slate-900 p-5">
              <h2 className="font-semibold text-white">Gate assignments</h2>
              <p className="mt-1 text-xs text-slate-400">
                Scheduled airport movement times are shown in the selected airport’s local timezone.
              </p>
              <div className="mt-4 grid grid-cols-3 gap-2" aria-label="Gate assignment coverage">
                {[
                  ["Reported", assignedGates.length],
                  ["Not reported", unassignedGates.length],
                  ["Coverage (%)", gates.length ? assignmentCoverage : "Not available"],
                ].map(([label, value]) => (
                  <div key={label} className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2">
                    <p className="text-xs text-slate-400">{label}</p>
                    <p className="mt-1 text-sm font-semibold text-slate-100">{String(value)}</p>
                  </div>
                ))}
              </div>
              {gates.length !== assessedFlightCount && (
                <p className="mt-2 text-xs text-slate-400">
                  Coverage uses {gates.length} available gate assessment rows; no missing assignments are inferred for absent rows.
                </p>
              )}
              <div className="mt-4 grid gap-2 sm:grid-cols-2">
                <label className="text-xs text-slate-400">
                  Search gate or flight
                  <input
                    type="search"
                    value={gateTablePreferences.search}
                    onChange={(event) => updateGateTablePreference("search", event.target.value)}
                    placeholder="Gate or flight number"
                    className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-2 text-sm text-white placeholder:text-slate-500"
                  />
                </label>
                <label className="text-xs text-slate-400">
                  Direction
                  <select
                    value={gateTablePreferences.direction}
                    onChange={(event) => updateGateTablePreference("direction", event.target.value)}
                    className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-2 text-sm text-white"
                  >
                    <option value="all">All</option>
                    <option value="arrival">Arrivals</option>
                    <option value="departure">Departures</option>
                  </select>
                </label>
              </div>
              <p className="mt-3 text-xs text-slate-400">
                Showing {visibleGateRows.length} of {gates.length} reports.
              </p>
              <div className="mt-2 h-[28rem] overflow-auto rounded-lg border border-slate-800" role="region" aria-label="Scrollable gate assignments table" tabIndex={0}>
                <table className="w-full min-w-[760px] border-collapse text-left text-xs">
                  <thead className="sticky top-0 z-10 bg-slate-950 text-slate-300 shadow-sm shadow-black/30">
                    <tr>
                      <th scope="col" className="whitespace-nowrap border-b border-slate-700 px-3 py-2 font-semibold">Gate</th>
                      <th scope="col" className="whitespace-nowrap border-b border-slate-700 px-3 py-2 font-semibold">Flight</th>
                      <th scope="col" className="whitespace-nowrap border-b border-slate-700 px-3 py-2 font-semibold">Direction</th>
                      <th scope="col" className="whitespace-nowrap border-b border-slate-700 px-3 py-2 font-semibold">Flight status</th>
                      <th scope="col" className="whitespace-nowrap border-b border-slate-700 px-3 py-2 font-semibold">
                        Time ({airportTimezone ? `${airportTimezone} local` : "airport timezone unavailable"})
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800 text-slate-200">
                    {visibleGateRows.length === 0 ? (
                      <tr>
                        <td colSpan={5} className="px-3 py-8 text-center text-slate-400">
                          {gates.length === 0
                            ? "No flight gate assessment is available."
                            : "No reports match the selected filters."}
                        </td>
                      </tr>
                    ) : visibleGateRows.map((gate, index) => {
                      const gateId = getReportedValue(gate.assigned_gate);
                      const scheduledTime = getScheduledMovementTime(gate);
                      const status = getReportedValue(gate.flight_status).toLowerCase();
                      const statusStyle = status.includes("cancel")
                        ? "text-rose-300 font-semibold"
                        : status.includes("delay")
                          ? "text-amber-300 font-semibold"
                          : "text-slate-200";
                      return (
                        <tr key={gate.flight_instance_id || `${gate.airport_code}-${gate.flight_number}-${index}`} className="hover:bg-slate-800/50">
                          <td className="whitespace-nowrap px-3 py-2 font-medium">
                            {gateId || "Not reported"}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2">
                            {formatGateFlightNumber(gate) || "Not reported"}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 capitalize">
                            {getReportedValue(gate.direction) || "Not reported"}
                          </td>
                          <td className={`whitespace-nowrap px-3 py-2 ${statusStyle}`}>
                            {getFlightStatusLabel(gate)}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2">
                            {scheduledTime.available
                              ? formatGateTime(scheduledTime.value, airportTimezone)
                              : "Reassess to load"}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="mt-2 text-xs text-slate-400">
                Operational gate availability: Unverified
              </p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
              <h2 className="font-semibold text-white">Runway infrastructure and status</h2>
              {displayedRunways.length === 0 ? (
                <p className="mt-3 text-sm text-slate-400">No runway infrastructure or status records are available for this airport.</p>
              ) : displayedRunways.map((runway, index) => (
                <div key={index} className="mt-3 rounded-lg border border-slate-800 p-3 text-sm">
                  <p className="text-slate-200">{runway.runway_code}</p>
                  <p className="mt-1 text-slate-400">
                    Infrastructure: {runway.infrastructure_listed ? "Listed in airport registry" : "Not listed in airport registry"}
                  </p>
                  <p className="mt-1 text-slate-400">
                    {!runway.verified && runway.status === "UNKNOWN"
                      ? "Operational status unverified"
                      : `Manual report: ${runway.status} · ${runway.freshness} · unverified`}
                  </p>
                  {runway.status !== "UNKNOWN" && runway.reason && (
                    <p className="mt-1 text-slate-500">Manual report detail (unverified): {runway.reason}</p>
                  )}
                  {runway.evidence?.some((item) => item.source_type === "manual_user_report") && (
                    <p className="mt-1 text-xs text-slate-500">
                      Evidence: manual report
                      {runway.evidence.find((item) => item.source_type === "manual_user_report")?.provenance?.updated_by
                        ? ` · Reported by ${runway.evidence.find((item) => item.source_type === "manual_user_report").provenance.updated_by}`
                        : ""}
                      {runway.updated_at ? ` · Updated ${new Date(runway.updated_at).toLocaleString()}` : ""}
                    </p>
                  )}
                </div>
              ))}
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
              <h2 className="font-semibold text-white">Staff Management</h2>
              <p className="mt-2 text-xs text-slate-400">
                Names, roles and assigned tasks come from airport-specific local records. These records do not verify current attendance or availability.
              </p>
              {legacyStaffNames && (
                <p className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-300">
                  This saved assessment predates staff-name mapping. Click Reassess to reload staff names from local records; the cached flight snapshot will be reused.
                </p>
              )}
              {staffRecords.length === 0 ? (
                <p className="mt-3 text-sm text-slate-400">No airport-assigned staff records are available in the local database.</p>
              ) : (
                <>
                  <div className="mt-3 h-72 overflow-auto rounded-lg border border-slate-800">
                    <table className="w-full min-w-[560px] text-left text-sm">
                      <thead className="sticky top-0 z-10 border-b border-slate-700 bg-slate-950 text-xs uppercase text-slate-400">
                        <tr>
                          <th className="px-3 py-2.5">Staff ID</th>
                          <th className="px-3 py-2.5">Staff Name</th>
                          <th className="px-3 py-2.5">Staff Task</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800 text-slate-300">
                        {staffRecords.map((member) => (
                          <tr key={member.staff_id} className="hover:bg-slate-800/40">
                            <td className="px-3 py-2.5 font-medium text-slate-200">{member.staff_id}</td>
                            <td className="px-3 py-2.5">{getResourceStaffName(member)}</td>
                            <td className="px-3 py-2.5">
                              {getResourceStaffTask(member, result?.airport_code || airport)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <details className="mt-3 text-xs text-slate-400">
                    <summary>Staff evidence provenance and freshness</summary>
                    <ul className="mt-2 space-y-2 pl-4">
                      {staffRecords.map((member) => {
                        const evidence = member.evidence?.[0];
                        const provenance = evidence?.provenance || {};
                        return (
                          <li key={`staff-evidence-${member.staff_id}`}>
                            <p>
                              {member.staff_id}: local operational database · freshness {evidence?.fresh === true ? "current" : evidence?.fresh === false ? "stale" : "unknown"}
                              {provenance.record_created_at ? ` · Record created ${provenance.record_created_at}` : ""}
                              {member.status === "CONFLICT"
                                ? " · Recorded allocation overlap; availability unverified"
                                : " · Current attendance and availability unverified"}
                            </p>
                            {(member.shift_coverage || []).map((shift, index) => (
                              <p key={`${member.staff_id}-shift-${index}`} className="mt-1">
                                Recorded shift: {shift.shift_date}, minutes {shift.start_minute}–{shift.end_minute} · not attendance confirmation
                              </p>
                            ))}
                            {(member.missing_information || []).map((item, index) => (
                              <p key={`${member.staff_id}-missing-${index}`} className="mt-1 text-amber-300">
                                {item}
                              </p>
                            ))}
                          </li>
                        );
                      })}
                    </ul>
                  </details>
                </>
              )}
            </div>
          </section>

        </>
      )}
    </div>
  );
}