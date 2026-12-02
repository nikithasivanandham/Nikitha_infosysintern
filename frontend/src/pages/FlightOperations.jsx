import React, { useEffect, useRef, useState } from "react";
import { Compass } from "lucide-react";

import AirportBoard from "./AirportBoard";
import { FlightIntelligence } from "../components/flight-operations/FlightIntelligence";
import { FlightRiskPanel } from "../components/flight-operations/FlightRiskPanel";
import { apiClient, USE_DEMO_DATA } from "../services/flightApi";
import {
  flightOperationsState,
  getAirportBoardState,
} from "../services/flightOperationsState";

function UtcClock() {
  const [currentTime, setCurrentTime] = useState(() =>
    new Date().toUTCString().slice(17, 25)
  );

  useEffect(() => {
    const timer = setInterval(() => {
      setCurrentTime(new Date().toUTCString().slice(17, 25));
    }, 1000);
    return () => clearInterval(timer);
  }, []);

  return <span className="font-bold text-cyan-400">{currentTime}</span>;
}

export const FlightOperations = () => {
  const [selectedAirport, setSelectedAirport] = useState(
    () => flightOperationsState.selectedAirport
  );
  const [airportInput, setAirportInput] = useState(
    () => flightOperationsState.airportInput
  );
  const [airportMeta, setAirportMeta] = useState(
    () => flightOperationsState.airportMeta
  );
  const savedFlight = flightOperationsState.selectedLiveFlight;
  const savedBoard = getAirportBoardState(selectedAirport)?.board;
  const [selectedFlight, setSelectedFlight] = useState(() => (
    savedFlight?.airportCode === selectedAirport
      && savedFlight?.snapshotFingerprint
      && savedFlight.snapshotFingerprint === savedBoard?.snapshot_fingerprint
      ? savedFlight
      : null
  ));
  const [airportMatches, setAirportMatches] = useState([]);
  const [airportSearchError, setAirportSearchError] = useState("");
  const searchSequence = useRef(0);

  useEffect(() => {
    Object.assign(flightOperationsState, {
      selectedAirport,
      airportInput,
      airportMeta,
      selectedLiveFlight: selectedFlight,
    });
  }, [selectedAirport, airportInput, airportMeta, selectedFlight]);

  const handleAirportSearch = async (event) => {
    event.preventDefault();
    const query = airportInput.trim();
    if (!query) return;
    const requestId = ++searchSequence.current;
    setAirportSearchError("");
    setAirportMatches([]);
    try {
      const { data } = await apiClient.get("/api/airport-board/search", {
        params: { q: query },
      });
      if (requestId !== searchSequence.current) return;
      setAirportMatches(data.airports || []);
      if (!data.airports?.length) setAirportSearchError("No airport found.");
    } catch {
      if (requestId === searchSequence.current) {
        setAirportSearchError("Airport search unavailable.");
      }
    }
  };

  const selectAirport = async (airport) => {
    const requestId = ++searchSequence.current;
    setSelectedAirport(airport.code);
    setAirportInput(airport.code);
    setAirportMatches([]);
    setAirportSearchError("");
    setAirportMeta(null);
    setSelectedFlight(null);
    try {
      const { data } = await apiClient.get(
        `/api/airport-board/${encodeURIComponent(airport.code)}/metadata`
      );
      if (requestId === searchSequence.current) setAirportMeta(data);
    } catch {
      if (requestId === searchSequence.current) {
        setAirportSearchError("Airport metadata unavailable.");
      }
    }
  };

  return (
    <div className="flex min-h-screen flex-col bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-30 border-b border-slate-800 bg-slate-950/90 px-4 py-3.5 shadow-md backdrop-blur-md lg:px-8">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="rounded-xl border border-cyan-500/30 bg-cyan-500/10 p-2 text-cyan-400">
              <Compass className="h-5 w-5" />
            </div>
            <div>
              <h1 className="flex items-center gap-2 text-lg font-black tracking-tight text-white lg:text-xl">
                Flight Operations Control Deck
                <span className="rounded border border-cyan-800/60 bg-cyan-950/80 px-2 py-0.5 font-mono text-xs font-normal text-cyan-400">
                  DISPATCH v2.4
                </span>
              </h1>
              <p className="text-xs text-slate-400">
                AeroPulse Multi-Agent Dispatch &amp; Network Risk Mitigation Engine
              </p>
            </div>
          </div>
          <div className="flex items-center gap-3">
            <div className="hidden items-center gap-2 rounded-lg border border-slate-800 bg-slate-900 px-3 py-1.5 font-mono text-xs sm:flex">
              <span className="font-semibold text-slate-500">UTC:</span>
              <UtcClock />
            </div>
            <div className={`rounded-lg border px-3 py-1.5 text-xs font-semibold ${
              USE_DEMO_DATA
                ? "border-amber-500/30 bg-amber-500/10 text-amber-400"
                : "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
            }`}>
              {USE_DEMO_DATA ? "DEMO HELPERS ENABLED" : "SNAPSHOT-BASED RISK"}
            </div>
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-7xl flex-1 flex-col space-y-5 p-4 lg:p-6">
        <section className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-700 bg-slate-900/70 p-3">
          <div>
            <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">
              Selected airport
            </p>
            <p className="text-sm font-bold text-white">
              {airportMeta?.name || selectedAirport}
            </p>
          </div>
          <form onSubmit={handleAirportSearch} className="flex items-center gap-2">
            <label htmlFor="flight-airport-search" className="sr-only">
              Search airport by code, name, or city
            </label>
            <input
              id="flight-airport-search"
              value={airportInput}
              onChange={(event) => setAirportInput(event.target.value)}
              placeholder="Airport code, name, or city"
              maxLength={100}
              className="w-56 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs uppercase text-white outline-none focus:border-cyan-500"
            />
            <button
              type="submit"
              disabled={!airportInput.trim()}
              className="rounded-lg bg-cyan-600 px-3 py-2 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              Search
            </button>
          </form>
          {airportSearchError && (
            <p role="alert" className="w-full text-xs text-rose-300">
              {airportSearchError}
            </p>
          )}
          {!!airportMatches.length && (
            <div className="max-h-56 w-full space-y-1 overflow-auto">
              {airportMatches.map((airport, index) => (
                <button
                  type="button"
                  key={airport.ident || index}
                  onClick={() => selectAirport(airport)}
                  className="block w-full rounded bg-slate-800 p-2 text-left text-xs text-slate-200"
                >
                  {airport.name} | {airport.city} | {airport.country} | {airport.code} ({airport.type})
                </button>
              ))}
            </div>
          )}
        </section>

        <AirportBoard
          key={`airport-board-${selectedAirport}`}
          airport={selectedAirport}
          timezone={airportMeta?.timezone}
          onFlightSelected={setSelectedFlight}
        />

        {/^[A-Z]{3,4}$/.test(selectedAirport) && (
          <FlightIntelligence
            key={`flight-intelligence-${selectedAirport}`}
            airport={selectedAirport}
          />
        )}

        <section className="h-[800px] min-h-[600px]">
          <FlightRiskPanel flight={selectedFlight} />
        </section>
      </main>

      <footer className="border-t border-slate-900 bg-slate-950/80 px-6 py-4 text-center text-xs text-slate-500">
        <p className="font-mono">
          Flight Operations Control Center &bull; Snapshot-backed risk assessment
        </p>
      </footer>
    </div>
  );
};

export default FlightOperations;
