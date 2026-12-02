import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiClient } from "../services/flightApi";
import { getAirportBoardState, setAirportBoardState } from "../services/flightOperationsState";
import FlightRouteMap from "../components/flight-operations/FlightRouteMap";

const value = (item) => item == null || item === "" ? "N/A" : String(item);
const ageLabel = (seconds) => {
  if (!Number.isFinite(seconds)) return "age unavailable";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min old`;
  return `${Math.floor(minutes / 60)} hr ${minutes % 60} min old`;
};
const buttonClass = "rounded bg-slate-800 px-3 py-2 disabled:opacity-40";
const fieldClass = "rounded border border-slate-700 bg-slate-950 p-2 text-slate-100";
const pageSize = 20;

const flightKey = (row) => [row.direction, row.source_id, row.flight_id].join(":");

export default function AirportBoard({ airport, timezone, onFlightSelected }) {
  const [board, setBoard] = useState(() => getAirportBoardState(airport)?.board || null);
  const [runways, setRunways] = useState(() => getAirportBoardState(airport)?.runways || null);
  const [error, setError] = useState("");
  const [loadingByKind, setLoadingByKind] = useState({ board: false, runways: false });
  const [tab, setTab] = useState(() => getAirportBoardState(airport)?.tab || "arrival");
  const [query, setQuery] = useState(() => getAirportBoardState(airport)?.query || "");
  const [terminal, setTerminal] = useState(() => getAirportBoardState(airport)?.terminal || "");
  const [status, setStatus] = useState(() => getAirportBoardState(airport)?.status || "");
  const [page, setPage] = useState(() => getAirportBoardState(airport)?.page || 0);
  const [selectedFlightKey, setSelectedFlightKey] = useState(() => getAirportBoardState(airport)?.selectedFlightKey || null);
  const [routeResolution, setRouteResolution] = useState(() => getAirportBoardState(airport)?.routeResolution || null);
  const [routeLoading, setRouteLoading] = useState(false);
  const [routeError, setRouteError] = useState("");
  const [refreshAttempt, setRefreshAttempt] = useState(() => getAirportBoardState(airport)?.refreshAttempt || null);
  const locks = useRef({ board: false, runways: false });
  const mounted = useRef(true);

  const zone = board?.airport?.timezone || runways?.airport?.timezone || timezone || null;
  const formatTime = (item) => item && !Number.isNaN(Date.parse(item))
    ? `${new Date(item).toLocaleString("en-GB", { timeZone: zone || "UTC" })} ${zone || "UTC (airport timezone unavailable)"}`
    : "N/A";

  const load = useCallback(async (kind, refreshMode = "read") => {
    if (!airport || locks.current[kind]) return null;
    locks.current[kind] = true;
    const attemptedAt = new Date();
    setLoadingByKind((current) => ({ ...current, [kind]: true }));
    setError("");
    if (kind === "board" && refreshMode !== "read") {
      setRefreshAttempt({ at: attemptedAt, outcome: "pending", errors: [] });
    }
    try {
      const suffix = kind === "runways" ? "/runways" : "";
      const endpoint = `/api/airport-board/${encodeURIComponent(airport)}${suffix}`;
      const response = kind === "board" && refreshMode !== "read"
        ? await apiClient.post(`${endpoint}/refresh`, null, {
          params: { force: refreshMode === "manual" },
        })
        : await apiClient.get(endpoint, {
          params: kind === "board" ? { snapshot_only: true } : undefined,
        });
      const { data } = response;
      const cached = getAirportBoardState(airport) || {};
      setAirportBoardState(airport, {
        ...cached,
        [kind]: data,
      });
      if (!mounted.current) return;
      if (kind === "board") {
        setBoard(data);
        setPage(0);
        if (refreshMode !== "read") {
          setRefreshAttempt({
            at: attemptedAt,
            outcome: data.refresh_outcome || "completed",
            errors: data.errors || [],
          });
        }
      } else {
        setRunways(data);
      }
      return data;
    } catch (requestError) {
      if (!mounted.current) return;
      const detail = requestError.response?.data?.detail;
      const message = typeof detail === "string"
        ? detail
        : detail?.message || requestError.message || "Request failed. Check backend/provider availability.";
      setError(`${message} Previous snapshot, if any, retained.`);
      if (kind === "board" && refreshMode !== "read") {
        setRefreshAttempt({
          at: attemptedAt,
          outcome: "request_failed",
          errors: [{ message }],
        });
      }
    } finally {
      locks.current[kind] = false;
      if (mounted.current) {
        setLoadingByKind((current) => ({ ...current, [kind]: false }));
      }
    }
  }, [airport]);

  useEffect(() => {
    mounted.current = true;
    const cached = getAirportBoardState(airport);
    if (!cached?.board) load("board");
    if (!cached?.runways) load("runways");
    return () => {
      mounted.current = false;
    };
  }, [load]);

  useEffect(() => {
    setAirportBoardState(airport, {
      ...getAirportBoardState(airport),
      board,
      runways,
      tab,
      query,
      terminal,
      status,
      page,
      selectedFlightKey,
      routeResolution,
      refreshAttempt,
    });
  }, [
    airport,
    board,
    runways,
    tab,
    query,
    terminal,
    status,
    page,
    selectedFlightKey,
    routeResolution,
    refreshAttempt,
  ]);

  const all = useMemo(
    () => (board?.rows || []).filter((row) => row.operational_data),
    [board],
  );
  const base = useMemo(() => all.filter((row) => (
    tab === "gates"
      ? Boolean(row.operational_data[`${row.direction}_gate`])
      : row.direction === tab
  )), [all, tab]);
  const terminals = useMemo(
    () => [...new Set(base.map((row) => value(row.operational_data[`${row.direction}_terminal`])))].sort(),
    [base],
  );
  const statuses = useMemo(
    () => [...new Set(base.map((row) => value(row.operational_data.status)))].sort(),
    [base],
  );
  const normalizedQuery = query.trim().toLowerCase();
  const rows = useMemo(() => base.filter((row) => {
    const operational = row.operational_data;
    const direction = row.direction;
    const matchesText = [
      operational.flight_number,
      operational.origin_airport,
      operational.destination_airport,
      operational[`${direction}_gate`],
      operational[`${direction}_terminal`],
    ].some((item) => value(item).toLowerCase().includes(normalizedQuery));
    return (!terminal || value(operational[`${direction}_terminal`]) === terminal)
      && (!status || value(operational.status) === status)
      && matchesText;
  }), [base, normalizedQuery, terminal, status]);
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const currentPage = Math.min(page, pages - 1);
  const visible = useMemo(
    () => rows.slice(currentPage * pageSize, (currentPage + 1) * pageSize),
    [rows, currentPage],
  );
  const selectedFlight = useMemo(() => (
    all.find((row) => row.direction === tab && flightKey(row) === selectedFlightKey) || null
  ), [all, selectedFlightKey, tab]);
  const selectedSource = selectedFlight
    ? board?.sources?.find((item) => item.source_id === selectedFlight.source_id)
    : null;
  const flightSelection = useMemo(() => selectedFlight ? ({
    ...selectedFlight,
    airportCode: String(board?.airport?.code || airport).toUpperCase(),
    snapshotFingerprint: board?.snapshot_fingerprint || null,
    dataMode: board?.data_mode === "synthetic" ? "synthetic" : "live",
    timezone: zone,
    snapshot: {
      status: board?.snapshot_status || "UNAVAILABLE",
      stale: Boolean(board?.stale),
      providerRetrievedAt: board?.provider_retrieved_at || null,
      cacheTimestamp: board?.cache_timestamp || null,
      source: selectedSource || null,
    },
  }) : null, [
    selectedFlight,
    board?.airport?.code,
    board?.snapshot_fingerprint,
    board?.data_mode,
    board?.snapshot_status,
    board?.stale,
    board?.provider_retrieved_at,
    board?.cache_timestamp,
    airport,
    zone,
    selectedSource,
  ]);
  useEffect(() => {
    onFlightSelected?.(flightSelection);
  }, [flightSelection, onFlightSelected]);
  const routeAirports = routeResolution?.flightKey === selectedFlightKey
    ? routeResolution.airports
    : null;
  const selectedOperational = selectedFlight?.operational_data;
  const originCode = String(selectedOperational?.origin_airport || "").trim().toUpperCase();
  const destinationCode = String(selectedOperational?.destination_airport || "").trim().toUpperCase();
  const selectedAirportCode = String(board?.airport?.iata || board?.airport?.code || airport).trim().toUpperCase();
  const source = selectedFlight
    ? board?.sources?.find((item) => item.source_id === selectedFlight.source_id)
    : null;
  const quotaExhausted = board?.quota_status === "exhausted";
  const snapshotLabel = board?.data_mode === "synthetic"
    ? "SYNTHETIC"
    : board?.snapshot_status || "Loading";
  const refreshOutcomeLabel = {
    pending: "in progress",
    updated: "updated successfully",
    partial: "partial data returned",
    failed: "failed",
    blocked: "blocked by quota, cooldown, or provider configuration",
    cached_fresh: "not sent; snapshot is within the backend cache TTL",
    coalesced: "joined an in-progress refresh; no duplicate provider request was sent",
    not_attempted: "not attempted",
    request_failed: "request failed",
  }[refreshAttempt?.outcome] || refreshAttempt?.outcome;

  useEffect(() => {
    if (tab !== "arrival" && tab !== "departure") {
      setSelectedFlightKey(null);
      return;
    }
    if (!board) return;
    setSelectedFlightKey((current) => (
      all.some((row) => row.direction === tab && flightKey(row) === current)
        ? current
        : null
    ));
  }, [all, board, tab]);

  useEffect(() => {
    if (!selectedFlight || !originCode || !destinationCode) {
      setRouteResolution(null);
      setRouteLoading(false);
      setRouteError(selectedFlight ? "This report is missing an origin or destination airport code." : "");
      return undefined;
    }
    const routeAirportCode = tab === "arrival" ? destinationCode : originCode;
    if (routeAirportCode !== selectedAirportCode) {
      setRouteResolution(null);
      setRouteLoading(false);
      setRouteError(`This report does not match the selected ${selectedAirportCode} ${tab === "arrival" ? "arrival" : "departure"} airport.`);
      return undefined;
    }
    if (routeResolution?.flightKey === selectedFlightKey && routeResolution.airports) {
      return undefined;
    }

    const controller = new AbortController();
    const params = new URLSearchParams();
    [...new Set([originCode, destinationCode])].forEach((code) => params.append("codes", code));
    setRouteResolution(null);
    setRouteLoading(true);
    setRouteError("");

    apiClient.get(
      `/api/airport-board/${encodeURIComponent(airport)}/route-coordinates?${params.toString()}`,
      { signal: controller.signal },
    ).then(({ data }) => {
      if (controller.signal.aborted) return;
      setRouteResolution({ flightKey: selectedFlightKey, airports: data.airports || {} });
      if (data.unresolved_codes?.length) {
        setRouteError(`Airport coordinates are not in the local registry for: ${data.unresolved_codes.join(", ")}.`);
      }
    }).catch((requestError) => {
      if (controller.signal.aborted || requestError.code === "ERR_CANCELED") return;
      const detail = requestError.response?.data?.detail;
      setRouteError(typeof detail === "string" ? detail : "Could not resolve route airport coordinates.");
    }).finally(() => {
      if (!controller.signal.aborted) setRouteLoading(false);
    });

    return () => controller.abort();
  }, [airport, selectedAirportCode, tab, selectedFlightKey, originCode, destinationCode, routeResolution]);

  const selectTab = (nextTab) => {
    setTab(nextTab);
    setPage(0);
    setQuery("");
    setTerminal("");
    setStatus("");
    setSelectedFlightKey(null);
  };

  const hasRouteMap = (tab === "arrival" || tab === "departure") && selectedFlight;

  return (
    <section id="airport-operations-board" className="scroll-mt-4 space-y-4 rounded-xl border border-slate-700 bg-slate-900 p-4 text-slate-100">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xl font-bold">{airport} airport operations board</h2>
        <span className={`rounded-full border px-3 py-1 text-xs font-semibold ${
          ["LIVE", "FRESH_CACHED"].includes(snapshotLabel)
            ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
            : snapshotLabel === "STALE_CACHED" || snapshotLabel === "PARTIAL"
              ? "border-amber-500/30 bg-amber-500/10 text-amber-300"
              : "border-slate-500/30 bg-slate-500/10 text-slate-300"
        }`}>
          Airport Board — {snapshotLabel.replaceAll("_", " ")}
        </span>
      </div>
      <p className="text-xs text-slate-400">
        Airport snapshots are persisted locally; stale data is explicitly labeled and never treated as current evidence. Not an operational clearance system.
      </p>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className={buttonClass}
          disabled={loadingByKind.board}
          onClick={() => load("board", "manual")}
          title="Requests a provider refresh, subject to backend quota, cooldown, and in-flight protections."
        >
          {loadingByKind.board ? "Checking flights and gates…" : "Check flights and gates"}
        </button>
        <button
          type="button"
          className={buttonClass}
          disabled={loadingByKind.runways}
          onClick={() => load("runways")}
        >
          {loadingByKind.runways ? "Loading runway reports…" : "Update local runway reports"}
        </button>
      </div>
      {loadingByKind.board && <p role="status">Checking flight and gate reports…</p>}
      {loadingByKind.runways && <p role="status">Loading local runway reports…</p>}
      {board && (
        <p className="text-xs text-slate-400">
          Last refresh attempt: {refreshAttempt
            ? `${refreshAttempt.at.toLocaleString()} — ${refreshOutcomeLabel}`
            : "No provider refresh attempted during this page session."}
        </p>
      )}
      {error && <p role="alert" className="text-rose-300">{error}</p>}
      {board?.airport?.timezone_error && (
        <p role="alert" className="rounded border border-rose-500/30 bg-rose-950/40 p-3 text-rose-200">
          Airport timezone unavailable: {board.airport.timezone_error}
        </p>
      )}
      {board && board.provider_retrieved_at && (
        <p className="text-xs text-slate-400">
          Provider data retrieved {formatTime(board.provider_retrieved_at)} ({ageLabel(board.age_seconds)}); saved locally {formatTime(board.cache_timestamp)} ({ageLabel(board.snapshot_age_seconds)}).
        </p>
      )}
      {board?.snapshot_status === "STALE_CACHED" && (
        <p role="status" className="rounded border border-amber-500/30 bg-amber-950/40 p-3 text-amber-200">
          Showing a stale saved snapshot for {board.airport?.code || airport}: provider data retrieved {formatTime(board.provider_retrieved_at)} ({ageLabel(board.age_seconds)}). Captured locally {formatTime(board.cache_timestamp)}.
          {quotaExhausted ? " Local Cirium quota is exhausted; no provider refresh was attempted. Manual checks cannot bypass the quota." : " This data is retrospective and must not support current operational assertions."}
        </p>
      )}
      {board?.snapshot_status === "UNAVAILABLE" && quotaExhausted && (
        <p role="status" className="rounded border border-amber-500/30 bg-amber-950/40 p-3 text-amber-200">
          No successful saved Cirium snapshot is available for {board.airport?.code || airport}. The local request budget is exhausted; no flight records are shown. Manual checks cannot bypass the quota.
        </p>
      )}

      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        {[
          ["Arrival reports", all.filter((row) => row.direction === "arrival").length, board],
          ["Departure reports", all.filter((row) => row.direction === "departure").length, board],
          ["Gate assignment reports", all.filter((row) => row.operational_data[`${row.direction}_gate`]).length, board],
          ["Runways listed", runways?.runways?.length, runways],
        ].map(([label, count, sourceData]) => (
          <div key={label} className="rounded border border-slate-700 p-3">
            <small className="text-slate-400">{label}</small>
            <div className="text-xl font-bold">{sourceData ? value(count) : "N/A"}</div>
          </div>
        ))}
      </div>

      {board && (
        <div className="space-y-1">
          <p>Mode: {board.data_mode} | {all.length} airport-board reports</p>
          <p className="text-xs text-slate-400">Provider report counts below are separate from local SQLite monitored-flight records.</p>
          {board.sources?.map((item) => (
            <p key={item.source_id} className="text-xs text-slate-400">
              {item.provider} | retrieved {formatTime(item.retrieved_at)}
            </p>
          ))}
          {board.errors?.map((item, index) => (
            <p key={`${item.code}-${index}`} className="text-amber-300">{item.code}: {item.message}</p>
          ))}
        </div>
      )}

      <div className="flex flex-wrap gap-2">
        {[["arrival", "Arrivals"], ["departure", "Departures"], ["gates", "Gates"], ["runways", "Runways"]].map(([key, label]) => (
          <button
            key={key}
            aria-pressed={tab === key}
            className={`${buttonClass}${tab === key ? " !bg-cyan-700" : ""}`}
            onClick={() => selectTab(key)}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === "runways" ? (
        <>
          <p className="text-xs text-slate-400">Static runway infrastructure and local manual reports only. Not official runway availability, occupancy or clearance.</p>
          {!runways && <p>Loading local runway reports…</p>}
          <div className="grid gap-3 sm:grid-cols-2">
            {runways?.runways?.map((runway) => (
              <article key={runway.code} className="space-y-2 rounded border border-slate-700 p-3">
                <div className="flex justify-between"><b>{runway.code}</b><span className="text-amber-300">{value(runway.status)} / Unverified</span></div>
                <div className="rounded bg-slate-700 p-3 text-center font-mono tracking-widest" aria-hidden="true">- - - - - - - -</div>
                <small>Length: {value(runway.length_ft)} ft | Surface: {value(runway.surface)} | Dataset closed: {runway.listed_closed == null ? "N/A" : String(runway.listed_closed)}</small>
                <small>{value(runway.reason)}{runway.updated_at ? ` | ${formatTime(runway.updated_at)} ${zone}` : ""}</small>
              </article>
            ))}
          </div>
        </>
      ) : (
        <>
          <div className="flex flex-wrap gap-2">
            <input
              className={fieldClass}
              aria-label="Search flights or gates"
              placeholder="Search flight, route or gate"
              value={query}
              onChange={(event) => { setQuery(event.target.value); setPage(0); }}
            />
            <select className={fieldClass} aria-label="Terminal" value={terminal} onChange={(event) => { setTerminal(event.target.value); setPage(0); }}>
              <option value="">All terminals</option>
              {terminals.map((item) => <option key={item}>{item}</option>)}
            </select>
            <select className={fieldClass} aria-label="Status" value={status} onChange={(event) => { setStatus(event.target.value); setPage(0); }}>
              <option value="">All statuses</option>
              {statuses.map((item) => <option key={item}>{item}</option>)}
            </select>
          </div>

          {tab === "gates" ? (
            <>
              <p className="text-xs text-slate-400">Reported assignments only. Occupancy, availability and conflicts cannot be established from these reports.</p>
              {[...new Set(visible.map((row) => value(row.operational_data[`${row.direction}_terminal`])))].sort().map((terminalCode) => (
                <div key={terminalCode}>
                  <h3 className="my-2 font-bold">Terminal {terminalCode}</h3>
                  <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                    {visible.filter((row) => value(row.operational_data[`${row.direction}_terminal`]) === terminalCode).map((row) => (
                      <article key={flightKey(row)} className="rounded border border-slate-700 p-3">
                        <b>{value(row.operational_data[`${row.direction}_gate`])} | {value(row.operational_data.flight_number)}</b>
                        <div>{row.direction} | {value(row.operational_data.status)}</div>
                        <small>Occupancy unknown</small>
                        <div className="text-xs text-slate-400">Scheduled: {formatTime(row.operational_data[`scheduled_${row.direction}`])} {zone}</div>
                      </article>
                    ))}
                  </div>
                </div>
              ))}
            </>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr>
                    {["Flight", "From", "To", "Status", `Scheduled ${zone}`, `Estimated ${zone}`, `Actual ${zone}`, "Delay min", "Gate", "Terminal", "Route"].map((heading) => (
                      <th className="p-2" key={heading}>{heading}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {visible.map((row) => {
                    const operational = row.operational_data;
                    const selected = flightKey(row) === selectedFlightKey;
                    return (
                      <tr
                        key={flightKey(row)}
                        aria-selected={selected}
                        tabIndex={0}
                        onClick={() => setSelectedFlightKey(flightKey(row))}
                        onKeyDown={(event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            setSelectedFlightKey(flightKey(row));
                          }
                        }}
                        className={`cursor-pointer border-t border-slate-700 focus:outline-none focus:ring-1 focus:ring-cyan-500 ${selected ? "bg-cyan-950/50" : ""}`}
                      >
                        {[
                          operational.flight_number,
                          operational.origin_airport,
                          operational.destination_airport,
                          operational.status,
                          formatTime(operational[`scheduled_${tab}`]),
                          formatTime(operational[`estimated_${tab}`]),
                          formatTime(operational[`actual_${tab}`]),
                          operational[`${tab}_delay_minutes`],
                          operational[`${tab}_gate`],
                          operational[`${tab}_terminal`],
                        ].map((item, index) => <td className="p-2" key={index}>{value(item)}</td>)}
                        <td className="p-2">
                          <button
                            type="button"
                            aria-pressed={selected}
                            onClick={() => setSelectedFlightKey(flightKey(row))}
                            className={`whitespace-nowrap rounded px-2 py-1 text-xs ${selected ? "bg-cyan-700 text-white" : "bg-slate-800 text-cyan-200 hover:bg-slate-700"}`}
                          >
                            {selected ? "Selected" : "View route"}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {!rows.length && <p>{board ? "No matching reports in this snapshot." : "Loading saved flight reports…"}</p>}
          <div className="flex flex-wrap items-center gap-3">
            <span>{rows.length} matching reports | Page {currentPage + 1} of {pages}</span>
            <button className={buttonClass} disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>Previous</button>
            <button className={buttonClass} disabled={currentPage + 1 >= pages} onClick={() => setPage(currentPage + 1)}>Next</button>
          </div>

          {hasRouteMap && (
            <FlightRouteMap
              flight={selectedFlight}
              direction={tab}
              airports={routeAirports}
              providerTimestamp={source?.retrieved_at}
              loading={routeLoading}
              error={routeError}
            />
          )}
        </>
      )}
    </section>
  );
}
