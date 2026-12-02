import unittest
from unittest.mock import patch

import httpx

from app.agents.llm import get_llm
from app.agents.planning_agent import run_planning_agent
from app.research_agent.config import settings


class PlanningAgentOfflineTests(unittest.TestCase):
    def test_planner_uses_the_configured_ollama_provider(self):
        sentinel = object()
        with (
            patch.object(settings, "LLM_PROVIDER", "ollama"),
            patch.object(settings, "OLLAMA_BASE_URL", "http://127.0.0.1:9"),
            patch.object(settings, "OLLAMA_MODEL", "test-model"),
            patch(
                "app.research_agent.providers.llm_provider.ChatOllama",
                return_value=sentinel,
            ) as chat_ollama,
        ):
            result = get_llm()

        self.assertIs(result, sentinel)
        chat_ollama.assert_called_once()
        self.assertEqual(
            chat_ollama.call_args.kwargs["base_url"],
            "http://127.0.0.1:9",
        )
        self.assertEqual(chat_ollama.call_args.kwargs["model"], "test-model")

    def test_connection_failure_returns_deterministic_fallback(self):
        connection_error = httpx.ConnectError(
            "Connection refused",
            request=httpx.Request("POST", "http://127.0.0.1:9"),
        )
        with patch(
            "app.agents.planning_agent.get_llm",
            side_effect=connection_error,
        ):
            result = run_planning_agent(
                workflow_id="wf-offline",
                airport="JFK",
                disruption="Synthetic test",
                affected_flights=["AA101"],
            )

        self.assertEqual(
            result.status,
            "fallback_planning_used_pending_review",
        )
        self.assertIn(
            "human operational review",
            result.planning_objective,
        )

    def test_connection_failure_preserves_submitted_planning_objective(self):
        connection_error = httpx.ConnectError(
            "Connection refused",
            request=httpx.Request("POST", "http://127.0.0.1:9"),
        )
        with patch(
            "app.agents.planning_agent.get_llm",
            side_effect=connection_error,
        ):
            result = run_planning_agent(
                workflow_id="wf-offline-objective",
                airport="JFK",
                disruption="Synthetic reported gate conflict",
                affected_flights=["AA101"],
                planning_objective="Coordinate an evidence-led gate response.",
            )

        self.assertEqual(
            result.planning_objective,
            "Coordinate an evidence-led gate response.",
        )


if __name__ == "__main__":
    unittest.main()
