export const DECISION_QUEUE_PAGE_SIZE = 15;
export const DECISION_HISTORY_PAGE_SIZE = 10;

export function buildDecisionQueueParams({
  view = "active",
  page = 1,
  historyPage = 1,
  filters = {},
} = {}) {
  const params = {
    view,
    page,
    page_size: DECISION_QUEUE_PAGE_SIZE,
    history_page: historyPage,
    history_page_size: DECISION_HISTORY_PAGE_SIZE,
  };
  for (const [key, value] of Object.entries(filters)) {
    if (value !== "") params[key] = value;
  }
  return params;
}
