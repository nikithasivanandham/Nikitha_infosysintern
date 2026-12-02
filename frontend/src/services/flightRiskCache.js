const cachedResults = new Map();
const inFlightRequests = new Map();

export const getCachedFlightRisk = (identity, load) => {
  const key = JSON.stringify(identity);
  if (cachedResults.has(key)) {
    return Promise.resolve(cachedResults.get(key));
  }
  if (inFlightRequests.has(key)) {
    return inFlightRequests.get(key);
  }

  const request = Promise.resolve().then(load).then((result) => {
    cachedResults.set(key, result);
    return result;
  }).finally(() => {
    inFlightRequests.delete(key);
  });
  inFlightRequests.set(key, request);
  return request;
};
