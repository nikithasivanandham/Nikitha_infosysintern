import { useEffect, useState } from "react";
import api from "../api";
import { getAirportRunwayOptions } from "../utils/workflowOperationalContext";

function responseRecords(value, key) {
  const records = Array.isArray(value)
    ? value
    : value && typeof value === "object" && Array.isArray(value[key])
      ? value[key]
      : null;
  return records?.filter(
    (record) =>
      record !== null &&
      typeof record === "object" &&
      !Array.isArray(record),
  ) ?? null;
}

function errorText(error) {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (error?.response?.status === 403) {
    return "This account is not authorized to list this resource.";
  }
  return error?.message || "The resource list could not be loaded.";
}

export default function AdvancedOperationalContext({
  airport,
  affectedFlights,
  userRole,
  value,
  onChange,
}) {
  const [resources, setResources] = useState({
    runways: [],
    staff: [],
    shifts: [],
    permissions: [],
  });
  const [errors, setErrors] = useState({});
  const [loading, setLoading] = useState({});
  const code = typeof airport === "string" ? airport.trim().toUpperCase() : "";
  const flights = Array.isArray(affectedFlights) ? affectedFlights : [];

  useEffect(() => {
    let active = true;
    setResources({ runways: [], staff: [], shifts: [], permissions: [] });
    setErrors({});
    setLoading({});

    async function loadList(key, url, listKey, params) {
      if (active) {
        setLoading((current) => ({ ...current, [key]: true }));
      }
      try {
        const response = await api.get(url, params ? { params } : undefined);
        const records = responseRecords(response.data, listKey);
        if (records === null) {
          throw new TypeError(`The ${key} response did not contain a list.`);
        }
        if (active) {
          setResources((current) => ({ ...current, [key]: records }));
        }
      } catch (error) {
        if (active) {
          setErrors((current) => ({ ...current, [key]: errorText(error) }));
        }
      } finally {
        if (active) {
          setLoading((current) => ({ ...current, [key]: false }));
        }
      }
    }

    if (/^[A-Z]{3,4}$/.test(code)) {
      void loadList(
        "runways",
        `/api/airport-board/${encodeURIComponent(code)}/runways`,
        "runways",
      );
    } else {
      setErrors((current) => ({
        ...current,
        runways: "Enter a valid airport code to load runway records.",
      }));
    }

    if (/^[A-Z]{3}$/.test(code)) {
      void loadList(
        "staff",
        "/staff/members",
        "staff",
        { airport_code: code },
      );
      void loadList(
        "shifts",
        "/staff/shifts",
        "shifts",
        { airport_code: code },
      );
    } else {
      setErrors((current) => ({
        ...current,
        staff: "Staff lookup requires a three-letter airport code.",
      }));
    }

    if (userRole === "pilot") {
      void loadList("permissions", "/permissions/requests", "");
    }

    return () => {
      active = false;
    };
  }, [code, userRole]);

  function update(field, nextValue) {
    onChange({ ...value, [field]: nextValue });
  }

  const runwayOptions = getAirportRunwayOptions({
    runways: resources.runways,
  });
  const staff = resources.staff.filter(
    (person) =>
      typeof person.staff_id === "string" &&
      person.staff_id.trim(),
  );
  const relevantPermissions = resources.permissions.filter(
    (request) =>
      typeof request.request_id === "string" &&
      typeof request.flight_number === "string" &&
      flights.some(
        (flight) =>
          flight.toUpperCase() === request.flight_number.toUpperCase(),
      ),
  );

  return (
    <details className="rounded-lg border border-slate-700 bg-slate-950">
      <summary className="cursor-pointer p-4 text-sm font-semibold text-slate-200">
        Advanced Operational Context (optional)
        <span className="mt-1 block text-xs font-normal text-slate-500">
          Checks are advisory only; they do not reserve gates, assign staff, change runway status, or grant permission.
        </span>
      </summary>
      <div className="space-y-5 border-t border-slate-800 p-4">
        <fieldset className="space-y-3">
          <legend className="font-semibold text-slate-200">Gate conflict check</legend>
          <p className="text-xs leading-5 text-amber-200">
            Use the Planning Workflow's optional capacity request to assess configured gate capacity for a time window. This additional check compares recorded overlaps only and does not confirm or reserve gate availability.
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-xs text-slate-400">
              Affected flight
              <select
                value={value.gateFlight || ""}
                onChange={(event) => update("gateFlight", event.target.value)}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-900 p-2 text-sm text-white"
              >
                <option value="">Not selected</option>
                {flights.map((flight) => (
                  <option key={flight} value={flight}>{flight}</option>
                ))}
              </select>
            </label>
            <label className="text-xs text-slate-400">
              Existing gate ID
              <input
                value={value.gateId || ""}
                onChange={(event) => update("gateId", event.target.value)}
                maxLength={50}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-900 p-2 text-sm text-white"
                placeholder="Enter known gate ID"
              />
            </label>
            <label className="text-xs text-slate-400">
              Start time (airport local time)
              <input
                type="time"
                value={value.gateStart || ""}
                onChange={(event) => update("gateStart", event.target.value)}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-900 p-2 text-sm text-white"
              />
            </label>
            <label className="text-xs text-slate-400">
              End time (same day)
              <input
                type="time"
                value={value.gateEnd || ""}
                onChange={(event) => update("gateEnd", event.target.value)}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-900 p-2 text-sm text-white"
              />
            </label>
          </div>
        </fieldset>

        <fieldset className="space-y-3">
          <legend className="font-semibold text-slate-200">Runway status check</legend>
          {errors.runways && (
            <p role="alert" className="text-xs text-amber-300">{errors.runways}</p>
          )}
          {loading.runways && (
            <p className="text-xs text-slate-400">Loading runway records…</p>
          )}
          <label className="block text-xs text-slate-400">
            Existing runway record
            <select
              value={value.runwayCode || ""}
              onChange={(event) => update("runwayCode", event.target.value)}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 p-2 text-sm text-white"
            >
              <option value="">No runway selected</option>
              {runwayOptions.map((runway) => (
                <option key={runway.code} value={runway.code}>
                  {runway.code} — {runway.status || "UNKNOWN"} (unverified)
                </option>
              ))}
            </select>
          </label>
          <p className="text-xs text-slate-500">
            Runway entries are registry records with advisory manual status; stale or unverified reports remain identified as such.
          </p>
        </fieldset>

        <fieldset className="space-y-3">
          <legend className="font-semibold text-slate-200">Staff availability checks</legend>
          {errors.staff && (
            <p role="alert" className="text-xs text-amber-300">{errors.staff}</p>
          )}
          {errors.shifts && (
            <p role="alert" className="text-xs text-amber-300">{errors.shifts}</p>
          )}
          <p className="text-xs text-slate-500">
            {loading.shifts
              ? "Loading shift records…"
              : `${resources.shifts.length} existing shift records loaded for this airport.`}
          </p>
          {loading.staff ? (
            <p className="text-xs text-slate-400">Loading staff choices…</p>
          ) : staff.length === 0 ? (
            <p className="text-xs text-slate-500">No staff choices are available from the authorized staff API.</p>
          ) : (
            <div className="grid gap-2 sm:grid-cols-2">
              {staff.map((person) => (
                <label key={person.staff_id} className="flex items-center gap-2 text-sm text-slate-300">
                  <input
                    type="checkbox"
                    checked={Array.isArray(value.staffIds) && value.staffIds.includes(person.staff_id)}
                    onChange={(event) => {
                      const selected = Array.isArray(value.staffIds)
                        ? value.staffIds
                        : [];
                      update(
                        "staffIds",
                        event.target.checked
                          ? [...selected, person.staff_id]
                          : selected.filter((staffId) => staffId !== person.staff_id),
                      );
                    }}
                  />
                  <span>{person.full_name || person.staff_id} · {person.role || "Role unknown"} · {person.employment_status || "status unknown"}</span>
                </label>
              ))}
            </div>
          )}
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="text-xs text-slate-400">
              Requested date
              <input
                type="date"
                value={value.staffDate || ""}
                onChange={(event) => update("staffDate", event.target.value)}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-900 p-2 text-sm text-white"
              />
            </label>
            <label className="text-xs text-slate-400">
              Start time
              <input
                type="time"
                value={value.staffStart || ""}
                onChange={(event) => update("staffStart", event.target.value)}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-900 p-2 text-sm text-white"
              />
            </label>
            <label className="text-xs text-slate-400">
              End time
              <input
                type="time"
                value={value.staffEnd || ""}
                onChange={(event) => update("staffEnd", event.target.value)}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-900 p-2 text-sm text-white"
              />
            </label>
          </div>
        </fieldset>

        <fieldset className="space-y-3">
          <legend className="font-semibold text-slate-200">Permission request validation</legend>
          {userRole === "pilot" ? (
            <>
              {loading.permissions && (
                <p className="text-xs text-slate-400">Loading your permission requests…</p>
              )}
              {errors.permissions && (
                <p role="alert" className="text-xs text-amber-300">{errors.permissions}</p>
              )}
              <label className="block text-xs text-slate-400">
                Your request for an affected flight
                <select
                  value={value.permissionRequestId || ""}
                  onChange={(event) => update("permissionRequestId", event.target.value)}
                  className="mt-1 w-full rounded border border-slate-700 bg-slate-900 p-2 text-sm text-white"
                >
                  <option value="">No permission request selected</option>
                  {relevantPermissions.map((request) => (
                    <option key={request.request_id} value={request.request_id}>
                      {request.flight_number} — {request.requested_action || "action not specified"} — {request.status || "unknown"}
                    </option>
                  ))}
                </select>
              </label>
            </>
          ) : (
            <p className="text-xs leading-5 text-slate-400">
              Permission requests can only be listed by the existing pilot-authorized API. This account cannot access that list; no broader permission was added.
            </p>
          )}
        </fieldset>
      </div>
    </details>
  );
}
