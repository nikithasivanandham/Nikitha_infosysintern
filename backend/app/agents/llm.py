from app.research_agent.config import settings
from app.research_agent.providers.llm_provider import (
    get_llm as get_configured_llm,
)


def get_llm(*, timeout_seconds=120, max_retries=2):
    return get_configured_llm(
        settings,
        max_retries=max_retries,
        timeout_seconds=timeout_seconds,
    )