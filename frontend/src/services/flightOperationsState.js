export const flightOperationsState = {
  hasLoadedData: false,
  flights: [],
  pulseData: null,
  selectedFlight: null,
  selectedLiveFlight: null,
  selectedAirport: "DEL",
  airportInput: "DEL",
  airportMeta: null,
  searchTerm: "",
  riskFilter: "ALL",
  statusFilter: "ALL",
  sortBy: "risk",
};

const airportBoardStates = new Map();

export const getAirportBoardState = (airport) =>
  airportBoardStates.get(String(airport || "").trim().toUpperCase()) || null;

export const setAirportBoardState = (airport, state) => {
  airportBoardStates.set(String(airport || "").trim().toUpperCase(), state);
};
