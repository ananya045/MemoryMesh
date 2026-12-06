"""Memory endpoints."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.deps import get_optional_user_id, get_user_id
from app.logging_conf import get_logger
from app.repositories.memory_repository import memory_repo
from app.schemas.memory import (
    Memory,
    MemoryIngestionResult,
    NewMemoryRequest,
    Page,
    SearchRequest,
    SearchResponse,
)
from app.services.chat import answer_question
from app.workflow.memory_workflow import run_ingestion

logger = get_logger(__name__)
router = APIRouter(prefix="/api/memories", tags=["memories"])


@router.post(
    "",
    response_model=MemoryIngestionResult,
    status_code=status.HTTP_201_CREATED,
    summary="Add a memory and run conflict resolution",
)
def create_memory(
    req: NewMemoryRequest,
    user_id: Optional[str] = Depends(get_optional_user_id),
) -> MemoryIngestionResult:
    effective_user_id = user_id or req.user_id or "default"
    for dependency_id in req.depends_on:
        if memory_repo.get(dependency_id, effective_user_id) is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"Dependency memory {dependency_id!r} does not exist for this user.",
            )

    overrides = {
        "entity": req.entity,
        "attribute": req.attribute,
        "value": req.value,
        "context": req.context,
        "category": req.category,
        "confidence": req.confidence,
        "valid_from": req.valid_from,
        "valid_until": req.valid_until,
        "source": req.source,
    }
    overrides = {k: v for k, v in overrides.items() if v is not None}
    try:
        result = run_ingestion(
            user_id=effective_user_id,
            text=req.text,
            overrides=overrides,
            source=req.source.model_dump(),
            idempotency_key=req.idempotency_key,
            depends_on=req.depends_on,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))
    except Exception as exc:
        logger.exception("Ingestion failed", extra={"event": "ingestion_error"})
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"Memory ingestion failed: {exc}",
        )
    return MemoryIngestionResult(**result)


@router.get("", response_model=Page, summary="List memories with filters")
def list_memories(
    user_id: str = Depends(get_user_id),
    entity: Optional[str] = Query(None),
    attribute: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    context: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    include_historical: bool = Query(True),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
) -> Page:
    items, total = memory_repo.list(
        user_id,
        entity=entity,
        attribute=attribute,
        category=category,
        status=status_filter,
        context=context,
        search=search,
        include_historical=include_historical,
        page=page,
        page_size=page_size,
    )
    return Page(
        items=[m.model_dump() for m in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/entities", summary="Distinct entity names")
def list_entities(user_id: str = Depends(get_user_id)) -> dict:
    return {"entities": memory_repo.distinct_entities(user_id)}


@router.get("/timeline", summary="Chronological memory change events")
def timeline(
    user_id: str = Depends(get_user_id),
    entity: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
) -> dict:
    return {"events": memory_repo.events(user_id, limit=limit, entity=entity)}


@router.get("/rejected", summary="Audit record of rejected claims")
def rejected(user_id: str = Depends(get_user_id),
             limit: int = Query(100, ge=1, le=500)) -> dict:
    return {"rejected_claims": memory_repo.rejected_claims(user_id, limit)}


@router.post("/search", response_model=SearchResponse,
             summary="Context-aware memory retrieval")
def search(req: SearchRequest, user_id: str = Depends(get_user_id)) -> SearchResponse:
    req.user_id = user_id
    return answer_question(req.query, user_id, top_k=req.top_k)


@router.get("/{memory_id}", response_model=Memory, summary="Get memory details")
def get_memory(memory_id: str, user_id: str = Depends(get_user_id)) -> Memory:
    m = memory_repo.get(memory_id, user_id)
    if m is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Memory {memory_id} not found.")
    return m


@router.get("/{memory_id}/history", summary="Historical revisions of a memory")
def history(memory_id: str, user_id: str = Depends(get_user_id)) -> dict:
    if memory_repo.get(memory_id, user_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Memory {memory_id} not found.")
    return {
        "memory_id": memory_id,
        "revisions": memory_repo.history(memory_id, user_id),
    }
