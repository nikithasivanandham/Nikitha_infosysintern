"""Evidence-grounded synthesis module using structured LLM output with strict guardrails."""

from __future__ import annotations

import json
import re
from typing import Any, Literal
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.research_agent.prompts import SYSTEM_PROMPT, build_user_prompt
from app.research_agent.schemas import (
    DataMode,
    ErrorInfo,
    Finding,
    FindingKind,
    ResearchRequest,
    SourceRecord,
)

FORBIDDEN_KEYWORDS = [
    "metar",
    "speci",
    "approve",
    "approved",
    "approval",
    "authorize",
    "authorized",
    "authorization",
    "allocate",
    "allocated",
    "allocation",
    "instruction",
    "instructed",
]


class LLMFinding(BaseModel):
    """Evidence-grounded analytical inference."""

    finding: str = Field(..., min_length=1, description="Concise operational inference.")
    evidence_refs: list[str] = Field(..., min_length=1, description="Supporting source identifiers.")
    kind: Literal["inference"] = Field(..., description="Must always be inference.")
    limitations: list[str] = Field(..., min_length=1, description="Explicit uncertainties and limitations.")


class LLMSynthesis(BaseModel):
    """Structured response schema for LLM synthesis."""

    summary: str = Field(..., min_length=1, description="Concise, evidence-grounded summary.")
    findings: list[LLMFinding] = Field(..., max_length=5, description="Zero to five analytical inferences.")


class SynthesisOutcome(BaseModel):
    """Result of synthesis execution."""

    used_llm: bool = False
    summary: str | None = None
    findings: list[Finding] | None = None
    error: ErrorInfo | None = None


def build_evidence_bundle(
    request: ResearchRequest,
    findings: list[Finding],
    sources: list[SourceRecord],
    missing_information: list[str],
    errors: list[ErrorInfo],
    historical_memories: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble a safe, secret-free evidence bundle for LLM ingestion."""
    return {
        "request_context": {
            "request_id": request.request_id,
            "airport_code": request.airport_code,
            "disruption_type": request.disruption_type.value,
            "disruption_description": request.disruption_description,
            "affected_flights": request.affected_flights,
            "research_requirements": request.research_requirements,
            "planning_objective": request.planning_objective,
            "data_mode": request.data_mode.value,
            "as_of": request.as_of.isoformat() if request.as_of else None,
        },
        "tool_findings": [
            {
                "finding": f.finding,
                "evidence_refs": f.evidence_refs,
                "kind": f.kind.value,
                "limitations": f.limitations,
            }
            for f in findings
        ],
        "sources": [
            {
                "source_id": s.source_id,
                "provider": s.provider,
                "data_type": s.data_type,
                "retrieved_at": s.retrieved_at.isoformat(),
            }
            for s in sources
        ],
        "missing_information": missing_information,
        "error_codes": [e.code for e in errors],
        "verified_historical_context": [
            {
                "memory_id": memory.get("memory_id"),
                "memory_type": memory.get("memory_type"),
                "summary": memory.get("summary"),
                "airport": memory.get("airport"),
                "verified_at": memory.get("verified_at"),
                "source_freshness": memory.get("source_freshness"),
                "freshness_status": memory.get("freshness_status"),
                "provenance": memory.get("evidence"),
            }
            for memory in (historical_memories or [])[:5]
        ],
    }


def _extract_numbers(text: str) -> set[str]:
    """Extract numeric tokens (integers and floating point numbers) from text.

    Known limitations of simple numeric regex matching:
    - Does not normalize number formatting (e.g., '1,000' vs '1000' or scientific notation).
    - Treats numbers embedded inside flight callsigns (e.g. '101' in 'AIC101') as numeric strings.
    - May match dates/timestamps as sequences of integers.
    """
    matches = re.findall(r"\b\d+(?:\.\d+)?\b", text)
    # Normalize by stripping trailing .0 where applicable
    normalized = set()
    for m in matches:
        normalized.add(m)
        try:
            val = float(m)
            if val.is_integer():
                normalized.add(str(int(val)))
        except ValueError:
            pass
    return normalized


def _check_forbidden_keywords(text: str, allowed_context: str) -> str | None:
    """Detect forbidden domain keywords unless they exist legitimately in the evidence context.

    Known limitations of keyword filtering:
    - Case-insensitive whole-word regex matching may flag legitimate advisory explanations
      (e.g., 'No delay information was provided by OpenSky').
    - Does not evaluate grammatical context or negation.
    """
    allowed_lower = allowed_context.lower()
    text_lower = text.lower()

    for kw in FORBIDDEN_KEYWORDS:
        pattern = r"\b" + re.escape(kw) + r"\b"
        if re.search(pattern, text_lower):
            # Only allow if the exact keyword appeared in the evidence bundle
            if not re.search(pattern, allowed_lower):
                return kw
    return None


def synthesize(
    llm: BaseChatModel | None,
    request: ResearchRequest,
    findings: list[Finding],
    sources: list[SourceRecord],
    missing_information: list[str],
    errors: list[ErrorInfo],
    historical_memories: list[dict[str, Any]] | None = None,
) -> SynthesisOutcome:
    """Perform evidence-grounded LLM synthesis with pre- and post-generation guardrails.

    Never raises exceptions; all errors return SynthesisOutcome with an ErrorInfo.
    """
    # 1. Skip synthesis if there is no evidence
    if not findings and not sources:
        return SynthesisOutcome(used_llm=False, summary=None, findings=None, error=None)

    if llm is None:
        err = ErrorInfo(
            tool="llm",
            code="LLM_UNAVAILABLE",
            message="LLM instance not provided or configured.",
            retryable=False,
        )
        return SynthesisOutcome(used_llm=False, summary=None, findings=None, error=err)

    # 2. Build sanitized bundle
    evidence_bundle = build_evidence_bundle(
        request=request,
        findings=findings,
        sources=sources,
        missing_information=missing_information,
        errors=errors,
        historical_memories=historical_memories,
    )
    bundle_str = json.dumps(evidence_bundle, default=str)
    allowed_numbers = _extract_numbers(bundle_str)
    known_source_ids = {s.source_id for s in sources}

    # 3. Format messages and invoke with structured output
    messages = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=build_user_prompt(evidence_bundle)),
    ]

    try:
        if llm._llm_type == "chat-google-generative-ai":
            structured_llm = llm.with_structured_output(
                LLMSynthesis,
                method="json_schema",
            )
        else:
            structured_llm = llm.with_structured_output(
                LLMSynthesis,
                method="function_calling",
            )
        response = structured_llm.invoke(messages)
    except Exception as exc:
        exc_name = type(exc).__name__.lower()
        if "timeout" in exc_name:
            code = "LLM_TIMEOUT"
            retryable = True
            msg = "LLM synthesis invocation timed out."
        else:
            code = "LLM_UNAVAILABLE"
            retryable = False
            msg = f"LLM synthesis invocation failed: {type(exc).__name__}"

        err = ErrorInfo(tool="llm", code=code, message=msg, retryable=retryable)
        return SynthesisOutcome(used_llm=False, summary=None, findings=None, error=err)

    # 4. Type validation
    if not isinstance(response, LLMSynthesis):
        err = ErrorInfo(
            tool="llm",
            code="LLM_INVALID_OUTPUT",
            message="LLM failed to return structured synthesis output.",
            retryable=False,
        )
        return SynthesisOutcome(used_llm=False, summary=None, findings=None, error=err)

    # 5. Guardrail validations
    summary = response.summary.strip()
    if not summary:
        err = ErrorInfo(
            tool="llm",
            code="LLM_REJECTED_UNGROUNDED",
            message="LLM generated an empty summary.",
            retryable=False,
        )
        return SynthesisOutcome(used_llm=False, summary=None, findings=None, error=err)

    # Validate findings structure and citations
    validated_findings: list[Finding] = []

    for idx, f in enumerate(response.findings):
        if (
            f.kind != "inference"
            or not f.finding.strip()
            or not f.evidence_refs
            or not f.limitations
            or any(not item.strip() for item in f.limitations)
        ):
            err = ErrorInfo(
                tool="llm",
                code="LLM_REJECTED_UNGROUNDED",
                message=(
                    f"LLM finding at index {idx} "
                    "violates inference grounding requirements."
                ),
                retryable=False,
            )
            return SynthesisOutcome(used_llm=False, error=err)

        if any(ref not in known_source_ids for ref in f.evidence_refs):
            err = ErrorInfo(
                tool="llm",
                code="LLM_REJECTED_UNGROUNDED",
                message=(
                    f"LLM finding at index {idx} "
                    "contains an unknown source identifier."
                ),
                retryable=False,
            )
            return SynthesisOutcome(used_llm=False, error=err)

        validated_findings.append(
            Finding(
                finding=f.finding.strip(),
                evidence_refs=list(dict.fromkeys(f.evidence_refs)),
                kind=FindingKind.inference,
                limitations=f.limitations,
            )
        )

    # Numeric grounding check across summary and finding texts
    all_output_text = summary + " " + " ".join(f.finding for f in response.findings)
    output_numbers = _extract_numbers(all_output_text)
    invented_numbers = output_numbers - allowed_numbers
    if invented_numbers:
        err = ErrorInfo(
            tool="llm",
            code="LLM_REJECTED_UNGROUNDED",
            message=f"LLM output contains ungrounded numeric values: {sorted(list(invented_numbers))}.",
            retryable=False,
        )
        return SynthesisOutcome(used_llm=False, summary=None, findings=None, error=err)

    # Forbidden keyword guard
    violation_kw = _check_forbidden_keywords(all_output_text, bundle_str)
    if violation_kw:
        err = ErrorInfo(
            tool="llm",
            code="LLM_REJECTED_UNGROUNDED",
            message=f"LLM output contains forbidden unauthorized or ungrounded term '{violation_kw}'.",
            retryable=False,
        )
        return SynthesisOutcome(used_llm=False, summary=None, findings=None, error=err)

    return SynthesisOutcome(
        used_llm=True,
        summary=summary,
        findings=validated_findings,
        error=None,
    )
