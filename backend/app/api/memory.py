from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.permissions import require_roles
from app.schemas.memory import (
    LessonCreate,
    MemoryReviewRequest,
    OutcomeCreate,
    ShortTermMemoryUpdate,
)
from app.services.memory_service import (
    expire_short_term_memories,
    get_all_memories,
    get_memory_by_id,
    get_memory_summary,
    get_short_term_memory,
    get_verified_memories,
    record_outcome,
    upsert_short_term_memory,
    verify_lesson,
    verify_memory,
    save_automatic_memory,
)


router = APIRouter(prefix="/memories", tags=["Memory Management"])


@router.get("/summary")
def memory_summary(current_user: dict = Depends(require_roles("admin", "operator"))):
    expire_short_term_memories()
    return get_memory_summary()


@router.get("")
def list_memories(
    airport: str | None = Query(default=None, min_length=3, max_length=4),
    memory_type: str | None = Query(default=None),
    verification_status: str | None = Query(default=None),
    workflow_id: str | None = Query(default=None),
    flight_number: str | None = Query(default=None),
    incident_id: str | None = Query(default=None),
    proposal_id: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    try:
        items, total = get_all_memories(
            airport=airport,
            memory_type=memory_type,
            verification_status=verification_status,
            workflow_id=workflow_id,
            flight_number=flight_number,
            incident_id=incident_id,
            proposal_id=proposal_id,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
        return {"items": items, "total": total, "limit": limit, "offset": offset}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/verified")
def list_verified_memories(
    airport: str | None = Query(default=None, min_length=3, max_length=4),
    memory_type: str | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=20),
    disruption: str | None = Query(default=None, max_length=500),
    flight_number: str | None = Query(default=None, max_length=20),
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    terms = disruption.split() if disruption else []
    try:
        return get_verified_memories(
            airport=airport,
            memory_type=memory_type,
            limit=limit,
            disruption_terms=terms,
            flight_number=flight_number,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{memory_id}")
def memory_details(
    memory_id: str,
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    memory = get_memory_by_id(memory_id)
    if memory is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return memory


@router.patch("/{memory_id}/review")
def review_memory(
    memory_id: str,
    request: MemoryReviewRequest,
    current_user: dict = Depends(require_roles("admin")),
):
    try:
        return verify_memory(
            memory_id=memory_id,
            verifier_id=current_user["user_id"],
            verification_status=request.decision,
            evidence=request.evidence,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/lessons")
def create_lesson_candidate(
    request: LessonCreate,
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    try:
        synthetic_lesson = False
        for related_id in request.related_memory_ids:
            related = get_memory_by_id(related_id)
            if related is None:
                raise LookupError("Related memory not found")
            if related["memory_type"] not in {"incident", "decision", "outcome"}:
                raise ValueError("Lessons may only reference incidents, decisions, or outcomes")
            if related["airport"].upper() != request.airport.upper():
                raise ValueError("Lesson airport must match related memory airport")
            if related["record_class"] == "synthetic_test":
                synthetic_lesson = True
            elif related["verification_status"] != "verified":
                raise ValueError("Lessons may only reference verified real-world related memories")
            elif related["real_world_eligible"] is False:
                raise ValueError("Lessons may not reference non-real-world memories")

        evidence = {
            **request.evidence,
            "source": "authorized_lesson_candidate",
            "related_memory_ids": request.related_memory_ids,
        }
        if synthetic_lesson:
            evidence.update({
                "scenario_class": "synthetic_test",
                "synthetic": True,
                "confirmed_operational_event": False,
                "real_world_eligible": False,
            })

        lesson = save_automatic_memory(
            workflow_id=request.workflow_id,
            airport=request.airport,
            memory_type="lesson",
            summary=request.summary,
            created_by=current_user["user_id"],
            deduplication_key=f"lesson:{request.workflow_id}:{request.summary[:120]}",
            evidence=evidence,
            source_freshness="synthetic_test" if synthetic_lesson else "human_confirmed",
            related_memory_ids=request.related_memory_ids,
        )
        return lesson
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/outcomes")
def create_outcome(
    request: OutcomeCreate,
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    try:
        return record_outcome(
            memory_id=request.proposal_id or request.incident_id or str(request.workflow_id),
            workflow_id=request.workflow_id,
            airport=request.airport,
            outcome_status=request.outcome_status,
            summary=request.summary,
            confirmer_id=current_user["user_id"],
            evidence=request.evidence,
            incident_id=request.incident_id,
            proposal_id=request.proposal_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/{memory_id}/verify-lesson")
def validate_lesson(
    memory_id: str,
    request: MemoryReviewRequest,
    current_user: dict = Depends(require_roles("admin")),
):
    if request.decision != "verified":
        raise HTTPException(status_code=422, detail="Lesson validation can only verify a lesson")
    try:
        return verify_lesson(memory_id, current_user["user_id"], request.evidence)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/workflows/{workflow_id}/context")
def get_workflow_context(
    workflow_id: str,
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    expire_short_term_memories()
    context = get_short_term_memory(workflow_id, current_user["user_id"])
    if context is None:
        raise HTTPException(status_code=404, detail="Short-term workflow context not found")
    return context


@router.put("/workflows/{workflow_id}/context")
def update_workflow_context(
    workflow_id: str,
    request: ShortTermMemoryUpdate,
    airport: str = Query(..., min_length=3, max_length=4),
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    try:
        return upsert_short_term_memory(
            workflow_id=workflow_id,
            user_id=current_user["user_id"],
            airport=airport,
            active_disruption=request.active_disruption,
            affected_flights=request.affected_flights,
            research_findings=request.research_findings,
            rule_results=request.rule_results,
            planning_context=request.planning_context,
            agent_execution_state=request.agent_execution_state,
            generated_proposals=request.generated_proposals,
            evidence_references=request.evidence_references,
            checkpoint_metadata=request.checkpoint_metadata,
            retention_minutes=request.retention_minutes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
