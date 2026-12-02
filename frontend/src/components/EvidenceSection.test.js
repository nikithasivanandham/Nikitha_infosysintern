import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { EvidenceSection } from "./EvidenceSection.js";

test("evidence panels start collapsed and render only one bounded page", () => {
  const records = Array.from({ length: 456 }, (_, index) => `record-${index}`);
  const markup = renderToStaticMarkup(
    createElement(EvidenceSection, {
      title: "Gate assessments",
      items: records,
      renderItem: (item) => item,
    }),
  );

  assert.match(markup, /^<details\b/);
  assert.doesNotMatch(markup, /<details\b[^>]*\bopen(?:=|\s|>)/);
  assert.equal((markup.match(/<li>/g) || []).length, 20);
  assert.match(markup, /Page 1 of 23 · 456 records/);
  assert.match(markup, /record-19/);
  assert.doesNotMatch(markup, /record-20/);
  assert.match(markup, />Next<\/button>/);
});
