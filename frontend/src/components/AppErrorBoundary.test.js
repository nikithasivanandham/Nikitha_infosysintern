import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import AppErrorBoundary from "./AppErrorBoundary.js";

test("error boundary presents a visible recovery message after a render error", () => {
  const error = new Error("synthetic render failure");
  const state = AppErrorBoundary.getDerivedStateFromError(error);
  const boundary = Object.create(AppErrorBoundary.prototype);
  boundary.state = state;
  boundary.props = { children: createElement("p", null, "unreachable") };

  const markup = renderToStaticMarkup(boundary.render());

  assert.match(markup, /unexpected error/);
  assert.match(markup, /Reload application/);
  assert.doesNotMatch(markup, /unreachable/);
});
