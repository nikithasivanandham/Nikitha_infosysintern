import { createElement, useState } from "react";

const PAGE_SIZE = 20;

function EvidencePage({ items, renderItem }) {
  const [page, setPage] = useState(0);
  const pageCount = Math.ceil(items.length / PAGE_SIZE);
  const visible = items.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);

  return createElement(
    "div",
    null,
    createElement(
      "ul",
      { className: "mt-3 space-y-2 text-sm text-slate-300" },
      visible.map((item, index) =>
        createElement(
          "li",
          { key: page * PAGE_SIZE + index },
          renderItem(item, page * PAGE_SIZE + index),
        ),
      ),
    ),
    pageCount > 1
      ? createElement(
          "div",
          {
            className:
              "mt-3 flex items-center justify-between text-xs text-slate-400",
          },
          createElement(
            "span",
            null,
            `Page ${page + 1} of ${pageCount} · ${items.length} records`,
          ),
          createElement(
            "div",
            { className: "flex gap-2" },
            createElement(
              "button",
              {
                type: "button",
                className:
                  "rounded border border-slate-700 px-2 py-1 disabled:opacity-40",
                onClick: () => setPage((current) => Math.max(0, current - 1)),
                disabled: page === 0,
              },
              "Previous",
            ),
            createElement(
              "button",
              {
                type: "button",
                className:
                  "rounded border border-slate-700 px-2 py-1 disabled:opacity-40",
                onClick: () =>
                  setPage((current) => Math.min(pageCount - 1, current + 1)),
                disabled: page >= pageCount - 1,
              },
              "Next",
            ),
          ),
        )
      : null,
  );
}

export function EvidenceSection({ title, items, renderItem }) {
  const safeItems = Array.isArray(items) ? items : [];
  if (safeItems.length === 0) {
    return null;
  }

  return createElement(
    "details",
    { className: "rounded-lg border border-slate-800 bg-slate-950 px-3 py-2" },
    createElement(
      "summary",
      { className: "cursor-pointer text-sm font-medium text-slate-200" },
      title,
      " ",
      createElement(
        "span",
        { className: "text-xs text-slate-500" },
        `(${safeItems.length})`,
      ),
    ),
    createElement(EvidencePage, {
      items: safeItems,
      renderItem: renderItem || ((item) => String(item)),
    }),
  );
}
