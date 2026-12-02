import api from "../api";

export async function predictFlightDelay(flight) {
  const { data } = await api.post("/api/analysis/predict", flight);
  const prediction = data?.predictions?.[0];
  if (!prediction || typeof prediction.delay_probability !== "number") {
    throw new Error("Invalid flight-delay prediction response.");
  }
  return prediction;
}
