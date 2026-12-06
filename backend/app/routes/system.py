"""Conflict endpoints, graph, analytics, health and maintenance."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.config import settings
from app.deps import get_user_id
from app.logging_conf import get_logger
from app.models.database import ping_database
from app.repositories.memory_repository import (
    conflict_repo,
    memory_repo,
)
from app.schemas.memory import (
    ConflictResolutionRequest,
    GraphResponse,
    HealthResponse,
    MemoryStatus,
    Page,
    ResolutionDecision,
    ReviewStatus,
)
from app.services.embeddings import active_provider_name
from app.services.llm import active_llm_name
from app.stores.graph_store import get_graph_store
from app.stores.vector_store import get_vector_store
from app.workflow.memory_workflow import run_ingestion

logger = get_logger(__name__)
router = APIRouter(prefix="/api", tags=["conflicts-graph-analytics"])


# --------------------------------------------------------------------------- #
# Conflicts
# --------------------------------------------------------------------------- #
@router.get("/conflicts", response_model=Page, summary="List detected conflicts")
def list_conflicts(
    user_id: str = Depends(get_user_id),
    review_status: Optional[str] = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
) -> Page:
    items, total = conflict_repo.list(user_id, status=review_status,
                                      page=page, page_size=page_size)
    return Page(items=[c.model_dump() for c in items], total=total,
                page=page, page_size=page_size)


@router.get("/conflicts/{conflict_id}", summary="Get conflict details")
def get_conflict(conflict_id: str, user_id: str = Depends(get_user_id)) -> dict:
    c = conflict_repo.get(conflict_id, user_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Conflict {conflict_id} not found.")
    payload = c.model_dump()
    if c.existing_memory_id:
        payload["existing_memory"] = (
            memory_repo.get(c.existing_memory_id, user_id)
        )
    return payload


@router.post("/conflicts/{conflict_id}/resolve", summary="Resolve a pending conflict")
def resolve_conflict(
    conflict_id: str,
    req: ConflictResolutionRequest,
    user_id: str = Depends(get_user_id),
) -> dict:
    conflict = conflict_repo.get(conflict_id, user_id)
    if conflict is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Conflict {conflict_id} not found.")
    if conflict.review_status != ReviewStatus.OPEN.value:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Conflict already resolved ({conflict.review_status}).",
        )

    # ConflictResolutionRequest sets use_enum_values=True, so req.decision arrives
    # as a plain str. Comparing that with `is ResolutionDecision.X` never matches and
    # every branch silently falls through, so normalise back to the enum first.
    decision = ResolutionDecision(req.decision)
    note = req.note or f"Human decision by {req.resolved_by}."
    existing = (
        memory_repo.get(conflict.existing_memory_id, user_id)
        if conflict.existing_memory_id
        else None
    )

    if decision is ResolutionDecision.REJECT:
        # Keep the existing memory; the pending claim stays in the audit record only.
        _resolve_pending_claim(
            user_id, conflict, MemoryStatus.REJECTED,
            f"Human rejected this claim. {note}",
        )
        memory_repo.record_rejected_claim(
            user_id,
            _extracted_from_conflict(conflict),
            reason=f"Human rejected. {note}",
            blocked_memory_id=conflict.existing_memory_id,
        )
        conflict_repo.update(
            conflict_id,
            review_status=ReviewStatus.REJECTED.value,
            decision=ResolutionDecision.REJECT.value,
            decision_explanation=f"Human rejected the new claim. {note}",
            resolved_by=req.resolved_by,
            resolved_at=_now(),
            resolution_note=note,
        )
        memory_repo.add_event(
            user_id, "conflict_rejected",
            f"Human rejected '{conflict.new_value}' for {conflict.entity}/"
            f"{conflict.attribute}. {note}",
            memory_id=conflict.existing_memory_id, entity=conflict.entity,
            attribute=conflict.attribute, decision=decision.value,
        )
        return {"conflict_id": conflict_id, "decision": decision.value,
                "explanation": "New claim rejected; existing memory retained."}

    if decision is ResolutionDecision.REPLACE:
        if existing is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND,
                                "Memory being replaced no longer exists.")
        pid = _pending_claim_id(user_id, conflict)
        if pid is None:  # no pending row (e.g. resolved out of band) - create one
            result = run_ingestion(
                user_id=user_id,
                text=None,
                overrides={
                    "entity": conflict.entity,
                    "attribute": conflict.attribute,
                    "value": conflict.new_value,
                    "source": _source_from_existing(existing),
                },
            )
            pid = (result.get("memory") or {}).get("id")
        else:
            src = _source_from_existing(existing)
            memory_repo.update(
                pid,
                status=MemoryStatus.ACTIVE.value,
                source_name=src["source_name"],
                source_type=src["source_type"],
                source_reliability=src["reliability"],
                verification_status="verified",
                evidence=src["evidence"],
                last_decision=ResolutionDecision.REPLACE.value,
                last_explanation=f"Human approved replacement. {note}",
            )
        memory_repo.set_status(
            existing.id, MemoryStatus.HISTORICAL, superseded_by_id=pid
        )
        memory_repo.add_revision(existing.id, user_id, "superseded",
                                 ResolutionDecision.REPLACE.value,
                                 f"Human approved replacement. {note}",
                                 existing.model_dump(), actor=req.resolved_by)
        memory_repo.add_event(
            user_id, "superseded",
            f"{conflict.entity} {conflict.attribute}: '{conflict.existing_value}' became "
            f"historical, superseded by '{conflict.new_value}' (human decision).",
            memory_id=existing.id, entity=conflict.entity,
            attribute=conflict.attribute, decision=decision.value,
            payload={"superseded_by": pid},
        )
        from app.services import graph_update

        if pid:
            graph_update.mark_superseded(user_id, existing.id, pid, conflict.attribute)
        conflict_repo.update(
            conflict_id,
            review_status=ReviewStatus.APPROVED.value,
            decision=ResolutionDecision.REPLACE.value,
            decision_explanation=f"Human approved replacement. {note}",
            resolved_by=req.resolved_by,
            resolved_at=_now(),
            resolution_note=note,
        )
        return {"conflict_id": conflict_id, "decision": decision.value,
                "explanation": "Human approved the new value; previous memory is historical.",
                "memory_id": pid}

    if decision is ResolutionDecision.COEXIST:
        # Activate the pending claim alongside the existing one.
        pid = _resolve_pending_claim(
            user_id, conflict, MemoryStatus.ACTIVE,
            f"Approved by human reviewer: both claims coexist. {note}",
        )
        conflict_repo.update(
            conflict_id,
            review_status=ReviewStatus.APPROVED.value,
            decision=ResolutionDecision.COEXIST.value,
            decision_explanation=f"Human approved coexistence. {note}",
            resolved_by=req.resolved_by,
            resolved_at=_now(),
            resolution_note=note,
        )
        return {"conflict_id": conflict_id, "decision": decision.value,
                "explanation": "Both claims are now active."}

    if decision is ResolutionDecision.MODIFY:
        if existing is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND,
                                "Target memory for modification no longer exists.")
        memory_repo.update(
            existing.id,
            value=conflict.new_value,
            last_decision=ResolutionDecision.MODIFY.value,
            last_explanation=f"Human modification. {note}",
            revision=existing.revision + 1,
        )
        memory_repo.add_revision(existing.id, user_id, "modified",
                                 ResolutionDecision.MODIFY.value, note,
                                 existing.model_dump(), actor=req.resolved_by)
        _resolve_pending_claim(
            user_id, conflict, MemoryStatus.REJECTED,
            f"Superseded by human correction of memory {existing.id}. {note}",
        )
        conflict_repo.update(
            conflict_id,
            review_status=ReviewStatus.APPROVED.value,
            decision=ResolutionDecision.MODIFY.value,
            decision_explanation=f"Human corrected the value. {note}",
            resolved_by=req.resolved_by,
            resolved_at=_now(),
            resolution_note=note,
        )
        return {"conflict_id": conflict_id, "decision": decision.value,
                "explanation": f"Memory {existing.id} corrected to '{conflict.new_value}'."}

    # PENDING_REVIEW from a human means "keep waiting" - no-op but recorded.
    conflict_repo.update(conflict_id, resolution_note=note)
    return {"conflict_id": conflict_id, "decision": decision.value,
            "explanation": "Conflict remains open for review."}


def _source_from_existing(existing) -> dict:
    if existing is None:
        return {}
    return {
        "source_name": f"human-approval (was {existing.source_name})",
        "source_type": existing.source_type,
        "source_url": existing.source_url,
        "reliability": max(existing.source_reliability, 0.8),
        "verified": True,
        "evidence": "Confirmed by a human reviewer in the Conflict Center.",
    }


def _pending_claim_id(user_id: str, conflict) -> Optional[str]:
    """The memory created in PENDING_REVIEW state for this conflict's slot."""
    from sqlalchemy import select

    from app.models.database import session_scope
    from app.models.db import MemoryRow

    with session_scope() as s:
        row = s.execute(
            select(MemoryRow)
            .where(
                MemoryRow.user_id == user_id,
                MemoryRow.status == MemoryStatus.PENDING_REVIEW.value,
                MemoryRow.entity == conflict.entity,
                MemoryRow.attribute == conflict.attribute,
                MemoryRow.value == conflict.new_value,
            )
            .order_by(MemoryRow.recorded_at.desc())
        ).scalars().first()
        return row.id if row else None


def _resolve_pending_claim(user_id: str, conflict, status: MemoryStatus,
                           explanation: str) -> Optional[str]:
    """Move *this conflict's* pending claim to a final status. Never touches
    unrelated pending claims."""
    pid = _pending_claim_id(user_id, conflict)
    if not pid:
        return None
    memory_repo.update(
        pid,
        status=status.value,
        last_decision=conflict.decision,
        last_explanation=explanation,
    )
    memory_repo.add_event(
        user_id,
        f"review_{status.value}",
        f"Pending claim '{conflict.new_value}' for {conflict.entity}/"
        f"{conflict.attribute} -> {status.value}. {explanation}",
        memory_id=pid,
        entity=conflict.entity,
        attribute=conflict.attribute,
        decision=conflict.decision,
    )
    return pid


def _extracted_from_conflict(conflict):
    from app.repositories.memory_repository import entity_id_of  # noqa: F401
    from app.schemas.memory import ExtractedMemory, SourceInfo

    return ExtractedMemory(
        entity=conflict.entity or "unknown",
        attribute=conflict.attribute or "unknown",
        value=conflict.new_value or "",
        source=SourceInfo(source_name="pending-claim", source_type="unknown",
                          reliability=conflict.new_reliability),
    )


def _now():
    from app.schemas.memory import utcnow

    return utcnow()


# --------------------------------------------------------------------------- #
# Graph / analytics / health
# --------------------------------------------------------------------------- #
@router.get("/graph", response_model=GraphResponse, summary="Memory graph")
def graph(
    user_id: str = Depends(get_user_id),
    limit: int = Query(200, ge=1, le=2000),
    edge_type: Optional[str] = Query(None),
) -> GraphResponse:
    nodes, edges = get_graph_store().export(user_id, limit)
    if edge_type:
        edges = [e for e in edges if e.type == edge_type]
        keep = {e.source for e in edges} | {e.target for e in edges}
        nodes = [n for n in nodes if n.id in keep]
    return GraphResponse(nodes=nodes, edges=edges)


@router.get("/analytics", summary="Memory statistics")
def analytics(user_id: str = Depends(get_user_id)) -> dict:
    stats = memory_repo.analytics(user_id)
    stats["vector_backend"] = get_vector_store().backend
    stats["graph_backend"] = get_graph_store().backend
    stats["llm_provider"] = active_llm_name()
    stats["embedding_provider"] = active_provider_name()
    return stats


@router.get("/health", response_model=HealthResponse, summary="Service and database health")
def health() -> HealthResponse:
    checks = {
        "database": ping_database(),
        "vector_store": get_vector_store().ping(),
        "graph_store": get_graph_store().ping(),
    }
    try:
        llm = active_llm_name()
        checks["llm"] = {"ok": True, "detail": llm}
    except Exception as exc:
        llm = "unavailable"
        checks["llm"] = {"ok": False, "detail": str(exc)[:300]}
    ok = all(c["ok"] for c in checks.values())
    return HealthResponse(
        status="ok" if ok else "degraded",
        version="1.0.0",
        environment=settings.environment,
        llm_provider=llm,
        embedding_provider=active_provider_name(),
        checks=checks,
    )


@router.post("/reconcile", summary="Repair secondary indexes after a partial failure")
def reconcile(user_id: str = Depends(get_user_id)) -> dict:
    return memory_repo.reconcile(user_id)
