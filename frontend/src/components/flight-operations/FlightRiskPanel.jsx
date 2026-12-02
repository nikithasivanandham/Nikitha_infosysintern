import React, { useEffect, useState } from "react";
import { AlertTriangle, Plane } from "lucide-react";

import { RiskScore } from "./RiskScore";
import { RiskFactors } from "./RiskFactors";
import { getAirportBoardFlightRisk } from "../../services/flightApi";

const displayValue = (value) => (
  value == null || value === "" ? "Not reported" : String(value)
);

const displayStatus = (status) => {
  if (!status || status === "unknown") return "Not reported";
  return status.charAt(0).toUpperCase() + status.slice(1).toLowerCase();
};

const displayTime = (value, timezone) => {
  if (!value) return "Not reported";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Not reported";
  try {
    const zone = timezone || "UTC";
    return `${date.toLocaleString("en-GB", {
      timeZone: zone,
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    })} ${zone}`;
  } catch {
    return `${date.toLocaleString("en-GB", {
      timeZone: "UTC",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    })} UTC (airport timezone unavailable)`;
  }
};

const displayTimestamp = (value) => {
  if (!value) return "Not reported";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "Not reported"
    : `${date.toISOString().replace("T", " ").replace(/\.\d{3}Z$/, " UTC")}`;
};

const displayFlightDate = (value, timezone) => {
  if (!value) return "Not reported";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Not reported";
  try {
    return new Intl.DateTimeFormat("en-GB", {
      timeZone: timezone || "UTC",
      day: "2-digit",
      month: "short",
      year: "numeric",
    }).format(date);
  } catch {
    return "Not reported";
  }
};

const errorMessage = (error) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string"
    ? detail
    : "Unable to assess this flight from the selected airport snapshot.";
};

export const FlightRiskPanel = ({ flight }) => {
  const [riskRecord, setRiskRecord] = useState(null);
  const [riskError, setRiskError] = useState(null);
  const [loadingKey, setLoadingKey] = useState(null);
  const direction = flight?.direction;
  const riskKey = flight ? JSON.stringify([
    flight.airportCode,
    flight.snapshotFingerprint,
    flight.dataMode,
    Boolean(flight.snapshot?.stale),
    direction,
    flight.source_id,
    flight.flight_id,
  ]) : "";
  const riskData = riskRecord?.key === riskKey ? riskRecord.data : null;
  const currentError = riskError?.key === riskKey ? riskError.message : null;
  const riskLoading = Boolean(riskKey && loadingKey === riskKey && !riskData && !currentError);
  const operational = flight?.operational_data || {};
  const flightStatus = displayStatus(operational.status);
  const statusColor = {
    Delayed: "border-amber-500/40 bg-amber-500/20 text-amber-300",
    Cancelled: "border-rose-500/40 bg-rose-500/20 text-rose-300",
    Diverted: "border-amber-500/40 bg-amber-500/20 text-amber-300",
    Landed: "border-emerald-500/40 bg-emerald-500/20 text-emerald-300",
    Active: "border-emerald-500/40 bg-emerald-500/20 text-emerald-300",
    Scheduled: "border-cyan-500/40 bg-cyan-500/20 text-cyan-300",
  }[flightStatus] || "border-slate-700 bg-slate-800 text-slate-300";
  const timeZone = flight?.timezone || "UTC";
  const scheduled = operational[`scheduled_${direction}`];
  const estimated = operational[`estimated_${direction}`];
  const actual = operational[`actual_${direction}`];
  const delay = operational[`${direction}_delay_minutes`];
  const gate = operational[`${direction}_gate`];
  const terminal = operational[`${direction}_terminal`];
  const directionLabel = direction === "arrival" ? "Arrival" : "Departure";
  const airportTimezone = flight?.timezone || null;
  const delayLabel = delay == null ? "Not reported" : `${delay} min`;
  const flightDate = displayFlightDate(scheduled || actual, airportTimezone);

  useEffect(() => {
    if (!flight) return undefined;
    let active = true;
    setRiskError(null);
    setLoadingKey(riskKey);
    if (!flight.snapshotFingerprint) {
      setRiskError({
        key: riskKey,
        message: "This airport board response has no snapshot identity; risk assessment is unavailable.",
      });
      setLoadingKey(null);
      return undefined;
    }

    getAirportBoardFlightRisk({
      airportCode: flight.airportCode,
      direction: flight.direction,
      sourceId: flight.source_id,
      flightId: flight.flight_id,
      snapshotFingerprint: flight.snapshotFingerprint,
      dataMode: flight.dataMode,
      stale: Boolean(flight.snapshot?.stale),
    }).then((data) => {
      if (active) setRiskRecord({ key: riskKey, data });
    }).catch((error) => {
      if (active) setRiskError({ key: riskKey, message: errorMessage(error) });
    }).finally(() => {
      if (active) setLoadingKey(null);
    });

    return () => {
      active = false;
    };
  }, [flight, riskKey]);

  if (!flight) {
    return (
      <div className="flex h-full flex-col items-center justify-center rounded-xl border border-slate-800 bg-slate-900/50 p-12 text-center">
        <Plane className="mb-3 h-12 w-12 -rotate-45 text-slate-700" />
        <h3 className="text-base font-semibold text-slate-300">No Flight Selected</h3>
        <p className="mt-1 max-w-sm text-xs text-slate-500">
          Select an arrival or departure from the airport board to view its snapshot-backed risk assessment.
        </p>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-900/80 shadow-2xl">
      <div className="border-b border-slate-800 bg-slate-950/90 p-3 sm:p-4">
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1.1fr)_minmax(320px,0.9fr)]">
          <section className="space-y-3 rounded-lg border border-slate-800 bg-slate-900/70 p-3 sm:p-4">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-2xl font-black text-white">
                {displayValue(operational.flight_number || operational.callsign)}
              </span>
              <span className={`rounded border px-2.5 py-0.5 text-xs font-bold uppercase ${statusColor}`}>
                {flightStatus}
              </span>
              <span className="text-xs text-slate-300">{displayValue(operational.airline)}</span>
              <span className="ml-auto rounded-full border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-[10px] font-bold uppercase tracking-wide text-cyan-300">
                {directionLabel}
              </span>
            </div>

            <div className="grid grid-cols-[minmax(48px,0.65fr)_minmax(90px,1fr)_minmax(48px,0.65fr)] items-center gap-2">
              <div className="text-left">
                <p className="text-[10px] uppercase tracking-wide text-slate-500">Origin</p>
                <p className="font-mono text-xl font-black text-white sm:text-2xl">
                  {displayValue(operational.origin_airport)}
                </p>
              </div>
              <div className="px-1">
                <p className={`mb-1 text-center text-[11px] font-semibold ${
                  typeof delay === "number" && delay > 0 ? "text-amber-300" : "text-slate-400"
                }`}>
                  Reported delay · {delayLabel}
                </p>
                <div className="relative border-t-2 border-dashed border-cyan-500/60">
                  <Plane
                    aria-hidden="true"
                    className="absolute left-1/2 top-1/2 h-5 w-5 -translate-x-1/2 -translate-y-1/2 rotate-90 bg-slate-900 text-cyan-300"
                  />
                </div>
              </div>
              <div className="text-right">
                <p className="text-[10px] uppercase tracking-wide text-slate-500">Destination</p>
                <p className="font-mono text-xl font-black text-white sm:text-2xl">
                  {displayValue(operational.destination_airport)}
                </p>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2 border-t border-slate-800 pt-2 text-xs">
              <div>
                <p className="text-slate-500">Scheduled {directionLabel.toLowerCase()}</p>
                <p className="font-mono text-slate-100">{displayTime(scheduled, timeZone)}</p>
              </div>
              <div>
                <p className="text-slate-500">Actual {directionLabel.toLowerCase()}</p>
                <p className="font-mono text-slate-100">{displayTime(actual, timeZone)}</p>
              </div>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-[10px] text-slate-400">
              <span>
                {directionLabel} delay: <b className={typeof delay === "number" && delay > 0 ? "text-amber-300" : "text-slate-200"}>
                  {delayLabel}
                </b>
              </span>
              <span>Flight date: {flightDate}</span>
              <span>Timezone: {airportTimezone || "Unavailable"}</span>
            </div>
          </section>

          <div className="grid grid-cols-2 content-center gap-x-5 gap-y-2 rounded-lg border border-slate-800 bg-slate-900/90 p-3 text-xs">
            <span className="text-slate-400">Scheduled time</span>
            <span className="text-right font-mono text-slate-100">{displayTime(scheduled, timeZone)}</span>
            <span className="text-slate-400">Estimated time</span>
            <span className="text-right font-mono text-slate-100">{displayTime(estimated, timeZone)}</span>
            <span className="text-slate-400">Actual time</span>
            <span className="text-right font-mono text-slate-100">{displayTime(actual, timeZone)}</span>
            <span className="text-slate-400">Reported delay</span>
            <span className="text-right font-mono text-slate-100">{delayLabel}</span>
            <span className="text-slate-400">Gate / terminal</span>
            <span className="text-right font-mono text-slate-100">
              {displayValue(gate)} / {displayValue(terminal)}
            </span>
            <span className="text-slate-400">Aircraft</span>
            <span className="text-right font-mono text-slate-100">
              {[operational.aircraft_type, operational.aircraft_registration]
                .filter(Boolean).join(" / ") || "Not reported"}
            </span>
          </div>
        </div>
      </div>

      <div className="border-b border-slate-800 bg-slate-950/50 px-5 py-3">
        <h3 className="text-sm font-bold text-white">Risk Assessment</h3>
      </div>

      <div className="flex-1 space-y-5 overflow-y-auto p-5">
        <div className="flex flex-wrap items-start gap-5">
          {riskData?.status === "assessed" && (
            <RiskScore
              score={riskData.risk_score}
              level={riskData.risk_level}
              size="gauge"
              showLabel
            />
          )}
          <div className="min-w-[220px] flex-1 space-y-2 rounded-xl border border-slate-800 bg-slate-950/50 p-3 text-xs text-slate-400">
            <p>
              Snapshot: <span className="font-semibold text-slate-200">
                {riskData?.snapshot?.status || flight.snapshot?.status || "Unavailable"}
              </span>
              {riskData?.snapshot?.stale && (
                <span className="ml-2 text-amber-300">Stale evidence — not current</span>
              )}
            </p>
            <p>Assessment timestamp: {displayTimestamp(riskData?.assessed_at)}</p>
            <p>Provider retrieval: {displayTimestamp(
              riskData?.snapshot?.provider_retrieved_at || flight.snapshot?.providerRetrievedAt
            )}</p>
            <p>Evidence source: {displayValue(
              riskData?.source?.provider || flight.snapshot?.source?.provider
            )} · {displayValue(
              riskData?.source?.data_type || flight.snapshot?.source?.data_type
            )}</p>
            {riskData?.status === "insufficient_evidence" && (
              <p role="status" className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-2 text-amber-200">
                Insufficient evidence for a risk score. {riskData.reason}
              </p>
            )}
          </div>
        </div>

        {riskLoading && (
          <p role="status" className="text-xs text-cyan-400">
            Assessing selected flight from the stored airport snapshot…
          </p>
        )}
        {currentError && (
          <div role="alert" className="flex items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-300">
            <AlertTriangle className="h-4 w-4" />
            {currentError}
          </div>
        )}

        {riskData && (
          <div>
            <h4 className="mb-3 text-xs font-bold uppercase tracking-wider text-slate-300">
              Risk Dimension Diagnostics
            </h4>
            <RiskFactors diagnostics={riskData.diagnostics} />
          </div>
        )}
      </div>
    </div>
  );
};

export default FlightRiskPanel;
