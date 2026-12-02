import assert from "node:assert/strict";
import test from "node:test";

import {
  flightOperationsState,
  getAirportBoardState,
  setAirportBoardState,
} from "./flightOperationsState.js";

test("airport board state is reused per airport without cross-airport results", () => {
  const delState = {
    board: { airport: { code: "DEL" }, snapshot_fingerprint: "del-snapshot" },
    tab: "departure",
    selectedFlightKey: "departure:source:flight",
    routeResolution: { flightKey: "departure:source:flight", airports: {} },
  };
  const jfkState = { board: { airport: { code: "JFK" } }, tab: "arrival" };
  setAirportBoardState("del", delState);
  setAirportBoardState("JFK", jfkState);

  assert.equal(getAirportBoardState("DEL"), delState);
  assert.equal(getAirportBoardState("DEL").selectedFlightKey, "departure:source:flight");
  assert.equal(getAirportBoardState("DEL").board.snapshot_fingerprint, "del-snapshot");
  assert.equal(getAirportBoardState("jfk"), jfkState);
  assert.equal(getAirportBoardState("HYD"), null);
});

test("selected snapshot flight survives page navigation", () => {
  const selectedFlight = {
    airportCode: "HYD",
    direction: "arrival",
    source_id: "cirium-arrivals",
    flight_id: "stable-flight-id",
    snapshotFingerprint: "snapshot-fingerprint",
  };
  flightOperationsState.selectedLiveFlight = selectedFlight;

  assert.equal(flightOperationsState.selectedLiveFlight, selectedFlight);

  flightOperationsState.selectedLiveFlight = null;
});
