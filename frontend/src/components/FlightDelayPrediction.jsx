import { useState } from "react";
import { AlertCircle, BrainCircuit, LoaderCircle, Plane } from "lucide-react";
import { predictFlightDelay } from "../services/analysisApi";

const fieldClass =
  "w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2.5 text-sm text-white outline-none focus:border-sky-400";
const labelClass = "mb-1.5 block text-sm text-slate-300";

function localDate() {
  const today = new Date();
  const offset = today.getTimezoneOffset() * 60_000;
  return new Date(today.getTime() - offset).toISOString().slice(0, 10);
}

function getErrorMessage(error) {
  const detail = error.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => item.msg).filter(Boolean).join(" ");
  }
  if (error.message === "Network Error") {
    return "Cannot connect to the backend. Check that FastAPI is running.";
  }
  return error.message || "Flight-delay prediction failed.";
}

export default function FlightDelayPrediction() {
  const [form, setForm] = useState({
    flight_number: "",
    airline: "",
    origin: "",
    dest: "",
    flight_date: localDate(),
    sched_dep_time: "",
    sched_arr_time: "",
    sched_arrival_date: "",
    sched_duration_min: "",
    distance_miles: "",
  });
  const [prediction, setPrediction] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  function updateField(event) {
    const { name, value } = event.target;
    setForm((current) => ({
      ...current,
      [name]: ["airline", "origin", "dest", "flight_number"].includes(name)
        ? value.toUpperCase()
        : value,
    }));
  }

  async function submitPrediction(event) {
    event.preventDefault();
    setLoading(true);
    setError("");
    setPrediction(null);

    const payload = {
      ...form,
      flight_number: form.flight_number.trim() || undefined,
      sched_dep_time: Number(form.sched_dep_time.replace(":", "")),
      sched_arr_time: Number(form.sched_arr_time.replace(":", "")),
      sched_duration_min: Number(form.sched_duration_min),
      distance_miles: Number(form.distance_miles),
    };
    if (!payload.sched_arrival_date) delete payload.sched_arrival_date;

    try {
      setPrediction(await predictFlightDelay(payload));
    } catch (requestError) {
      setError(getErrorMessage(requestError));
    } finally {
      setLoading(false);
    }
  }

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
      <div className="mb-5 flex items-start gap-3">
        <div className="rounded-lg bg-sky-400/10 p-2">
          <BrainCircuit size={22} className="text-sky-400" />
        </div>
        <div>
          <h3 className="font-semibold text-white">Flight Delay Prediction</h3>
          <p className="mt-1 text-sm text-slate-400">
            Estimate delay probability and expected minutes from scheduled flight details.
          </p>
        </div>
      </div>

      <form onSubmit={submitPrediction} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <label className={labelClass} htmlFor="prediction-flight-number">Flight number (optional)</label>
            <input id="prediction-flight-number" name="flight_number" value={form.flight_number} onChange={updateField} placeholder="DL123" maxLength={20} className={fieldClass} />
          </div>
          <div>
            <label className={labelClass} htmlFor="prediction-airline">Airline code</label>
            <input id="prediction-airline" name="airline" value={form.airline} onChange={updateField} placeholder="DL" pattern="[A-Za-z0-9]{2,3}" maxLength={3} required className={fieldClass} />
          </div>
          <div>
            <label className={labelClass} htmlFor="prediction-origin">Origin airport</label>
            <input id="prediction-origin" name="origin" value={form.origin} onChange={updateField} placeholder="ATL" pattern="[A-Za-z]{3}" maxLength={3} required className={fieldClass} />
          </div>
          <div>
            <label className={labelClass} htmlFor="prediction-dest">Destination airport</label>
            <input id="prediction-dest" name="dest" value={form.dest} onChange={updateField} placeholder="ORD" pattern="[A-Za-z]{3}" maxLength={3} required className={fieldClass} />
          </div>
          <div>
            <label className={labelClass} htmlFor="prediction-date">Flight date</label>
            <input id="prediction-date" name="flight_date" type="date" value={form.flight_date} onChange={updateField} required className={fieldClass} />
          </div>
          <div>
            <label className={labelClass} htmlFor="prediction-arrival-date">Arrival date (optional)</label>
            <input id="prediction-arrival-date" name="sched_arrival_date" type="date" value={form.sched_arrival_date} onChange={updateField} className={fieldClass} />
          </div>
          <div>
            <label className={labelClass} htmlFor="prediction-departure-time">Scheduled departure (local)</label>
            <input id="prediction-departure-time" name="sched_dep_time" type="time" value={form.sched_dep_time ? `${form.sched_dep_time.slice(0, 2)}:${form.sched_dep_time.slice(2, 4)}` : ""} onChange={(event) => setForm((current) => ({ ...current, sched_dep_time: event.target.value.replace(":", "") }))} required className={fieldClass} />
          </div>
          <div>
            <label className={labelClass} htmlFor="prediction-arrival-time">Scheduled arrival (local)</label>
            <input id="prediction-arrival-time" name="sched_arr_time" type="time" value={form.sched_arr_time ? `${form.sched_arr_time.slice(0, 2)}:${form.sched_arr_time.slice(2, 4)}` : ""} onChange={(event) => setForm((current) => ({ ...current, sched_arr_time: event.target.value.replace(":", "") }))} required className={fieldClass} />
          </div>
          <div>
            <label className={labelClass} htmlFor="prediction-duration">Scheduled duration (minutes)</label>
            <input id="prediction-duration" name="sched_duration_min" type="number" min="1" step="1" value={form.sched_duration_min} onChange={updateField} placeholder="120" required className={fieldClass} />
          </div>
          <div>
            <label className={labelClass} htmlFor="prediction-distance">Distance (miles)</label>
            <input id="prediction-distance" name="distance_miles" type="number" min="1" step="any" value={form.distance_miles} onChange={updateField} placeholder="606" required className={fieldClass} />
          </div>
        </div>

        {error && (
          <p role="alert" className="flex items-start gap-2 rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-300">
            <AlertCircle size={18} className="mt-0.5 shrink-0" />
            {error}
          </p>
        )}

        <button type="submit" disabled={loading} className="flex w-full items-center justify-center gap-2 rounded-lg bg-sky-400 px-4 py-3 font-semibold text-slate-950 hover:bg-sky-300 disabled:cursor-not-allowed disabled:opacity-60">
          {loading ? <LoaderCircle size={18} className="animate-spin" /> : <Plane size={18} />}
          {loading ? "Predicting..." : "Predict Flight Delay"}
        </button>
      </form>

      {prediction && (
        <div className="mt-5 space-y-4 rounded-lg border border-slate-800 bg-slate-950 p-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="rounded-lg border border-slate-800 p-3">
              <p className="text-xs text-slate-400">Delay probability</p>
              <p className="mt-1 text-2xl font-bold text-white">
                {(prediction.delay_probability * 100).toFixed(1)}%
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 p-3">
              <p className="text-xs text-slate-400">Expected delay</p>
              <p className="mt-1 text-2xl font-bold text-white">
                {prediction.expected_delay_minutes} min
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 p-3">
              <p className="text-xs text-slate-400">Risk level</p>
              <p className="mt-1 text-2xl font-bold text-white">{prediction.risk_level}</p>
            </div>
          </div>

          <div>
            <h4 className="mb-2 text-sm font-semibold text-slate-200">Top contributing factors</h4>
            {prediction.top_factors?.length ? (
              <ul className="space-y-2">
                {prediction.top_factors.map((factor, index) => (
                  <li key={`${factor.factor}-${index}`} className="flex flex-wrap justify-between gap-2 rounded-md border border-slate-800 px-3 py-2 text-sm">
                    <span className="text-slate-200">{factor.factor}</span>
                    <span className={factor.effect === "increases delay risk" ? "text-amber-300" : "text-emerald-300"}>
                      {factor.effect}
                    </span>
                  </li>
                ))}
              </ul>
            ) : <p className="text-sm text-slate-400">No model factors were returned.</p>}
          </div>

          {prediction.warnings?.map((warning, index) => (
            <p key={index} className="rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">{warning}</p>
          ))}
          <p className="text-xs text-slate-400">Weather source: {prediction.weather_source}</p>
          <p className="rounded-md border border-amber-500/20 bg-amber-500/5 p-3 text-xs leading-5 text-amber-200">
            {prediction.disclaimer} This prediction is advisory and does not authorize operational action.
          </p>
        </div>
      )}
    </section>
  );
}
