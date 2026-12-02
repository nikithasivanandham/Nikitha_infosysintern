const views = new Map();

export function getAIDecisionsSessionKey() {
  return typeof window === "undefined"
    ? ""
    : window.sessionStorage.getItem("airport-access-token") || "";
}

export function getAIDecisionsView(sessionKey) {
  return views.get(String(sessionKey || "")) || null;
}

export function saveAIDecisionsView(sessionKey, view) {
  views.set(String(sessionKey || ""), view);
}

export function clearAIDecisionsState(sessionKey) {
  if (sessionKey === undefined) {
    views.clear();
  } else {
    views.delete(String(sessionKey || ""));
  }
}

if (typeof window !== "undefined") {
  let observedSessionKey = getAIDecisionsSessionKey();
  const clearForAuthChange = () => {
    clearAIDecisionsState();
    observedSessionKey = getAIDecisionsSessionKey();
  };
  window.addEventListener("airport-logout", clearForAuthChange);
  window.addEventListener("airport-login", clearForAuthChange);
  window.addEventListener("storage", () => {
    const currentSessionKey = getAIDecisionsSessionKey();
    if (currentSessionKey !== observedSessionKey) {
      clearAIDecisionsState();
      observedSessionKey = currentSessionKey;
    }
  });
}
