import { Component, createElement } from "react";

export default class AppErrorBoundary extends Component {
  state = { error: null };

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error("Application render failed:", error, info);
  }

  render() {
    if (!this.state.error) {
      return this.props.children;
    }

    return createElement(
      "main",
      {
        className:
          "flex min-h-screen items-center justify-center bg-slate-950 p-6 text-white",
      },
      createElement(
        "section",
        {
          className:
            "w-full max-w-xl rounded-xl border border-red-500/30 bg-slate-900 p-6",
          role: "alert",
        },
        createElement(
          "h1",
          { className: "text-xl font-semibold text-red-300" },
          "The application encountered an unexpected error",
        ),
        createElement(
          "p",
          { className: "mt-3 text-sm text-slate-300" },
          "Your data has not been changed. Reload the page to try again.",
        ),
        createElement(
          "button",
          {
            type: "button",
            onClick: () => window.location.reload(),
            className:
              "mt-5 rounded-lg bg-sky-400 px-4 py-2 font-semibold text-slate-950",
          },
          "Reload application",
        ),
      ),
    );
  }
}
