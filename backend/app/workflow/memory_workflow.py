"""LangGraph workflow for MemoryMesh ingestion.

Nodes (in order):
    extract_memory -> validate_memory -> retrieve_related_memories
    -> detect_conflicts -> evaluate_temporal_validity -> evaluate_provenance
    -> resolve_conflict -> {human_review | update_memory_graph -> persist_memory
                            -> index_memory}

Conditional edges route on the resolution decision. Persistence is ordered so a
failure can never leave a half-written memory: relational rows commit first
(single transaction), secondary indexes are written after, and `reconcile`
repairs anything an interruption left behind.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional, TypedDict
from uuid import uuid4

from app.config import settings
from app.logging_conf import get_logger
from app.repositories.memory_repository import (
    conflict_repo,
    entity_id_of,
    memory_repo,
)
from app.schemas.memory import (
    Conflict,
    ExtractedMemory,
    Memory,
    MemoryStatus,
    ResolutionDecision,
    ReviewStatus,
    SourceInfo,
    VerificationStatus,
    utcnow,
)
from app.services import graph_update
from app.services.conflict_detection import detect
from app.services.conflict_resolution import Resolution, resolve
from app.services.embeddings import embed_texts
from app.services.extraction import extract_memory
from app.services.provenance import (
    ProvenanceScore,
    score_source,
    verification_status_for,
)
from app.services.retrieval import (
    build_embedding_text,
    candidates_for_conflict,
    similarity,
)
from app.services.temporal import compare, temporal_state
from app.services.validation import validate_memory

logger = get_logger(__name__)


class IngestionState(TypedDict, total=False):
    # input
    request_id: str
    user_id: str
    text: str
    overrides: dict[str, Any]
    source: dict[str, Any]
    idempotency_key: Optional[str]
    depends_on: list[str]
    use_llm: bool
    # intermediates
    extracted: dict[str, Any]
    validation: dict[str, Any]
    embedding: list[float]
    embedding_text: str
    candidates: list[dict[str, Any]]
    analyses: list[dict[str, Any]]
    temporal: dict[str, Any]
    provenance: dict[str, Any]
    resolution: dict[str, Any]
    # outputs
    memory: dict[str, Any]
    conflicts: list[dict[str, Any]]
    affected: list[str]
    warnings: list[str]
    stages: list[dict[str, Any]]
    retrieval_summary: dict[str, Any]
    pending_memory_id: str
    idempotent_replay: bool
    aborted: bool
    abort_reason: str


# --------------------------------------------------------------------------- #
# Node helpers
# --------------------------------------------------------------------------- #
def _stage(state: IngestionState, node: str, detail: dict[str, Any] | None = None) -> None:
    state.setdefault("stages", []).append(
        {"node": node, "at": utcnow().isoformat(), "detail": detail or {}}
    )


def node_extract_memory(state: IngestionState) -> IngestionState:
    source = SourceInfo(**(state.get("source") or {}))
    try:
        extracted = extract_memory(
            state.get("text") or "",
            source,
            overrides=state.get("overrides"),
            use_llm=state.get("use_llm", True),
        )
    except ValueError as exc:
        state["aborted"] = True
        state["abort_reason"] = str(exc)
        _stage(state, "extract_memory", {"aborted": True, "reason": str(exc)})
        return state
    state["extracted"] = extracted.model_dump()
    state["embedding_text"] = build_embedding_text(
        extracted.entity, extracted.attribute, extracted.value, extracted.context
    )
    _stage(
        state,
        "extract_memory",
        {
            "entity": extracted.entity,
            "attribute": extracted.attribute,
            "value": extracted.value,
            "context": extracted.context,
            "category": extracted.category,
        },
    )
    return state


def node_validate_memory(state: IngestionState) -> IngestionState:
    if state.get("aborted"):
        return state
    extracted = ExtractedMemory(**state["extracted"])
    result = validate_memory(extracted)
    state["validation"] = result.as_dict()
    state["extracted"] = extracted.model_dump()
    state.setdefault("warnings", []).extend(result.warnings)
    if not result.valid:
        state["aborted"] = True
        state["abort_reason"] = "; ".join(result.errors)
    _stage(state, "validate_memory", {"valid": result.valid,
                                      "checks": result.checks})
    return state


def node_retrieve_related_memories(state: IngestionState) -> IngestionState:
    if state.get("aborted"):
        return state
    extracted = ExtractedMemory(**state["extracted"])
    vec = embed_texts([state["embedding_text"]])[0]
    state["embedding"] = vec
    candidates = candidates_for_conflict(
        state["user_id"], extracted.entity, extracted.attribute,
        extracted.value, extracted.context, state["embedding_text"],
    )
    # Never compare a memory against itself (replay of the same submission).
    key = state.get("idempotency_key")
    if key:
        candidates = [c for c in candidates if c.idempotency_key != key]
    state["candidates"] = [c.model_dump() for c in candidates]
    state["retrieval_summary"] = {
        "candidates": len(candidates),
        "same_slot": sum(
            1 for c in candidates
            if c.entity_id == entity_id_of(extracted.entity)
            and c.attribute.lower() == extracted.attribute.lower()
        ),
        "similarity_threshold": settings.similarity_threshold,
    }
    _stage(state, "retrieve_related_memories", state["retrieval_summary"])
    return state


def node_detect_conflicts(state: IngestionState) -> IngestionState:
    if state.get("aborted"):
        return state
    extracted = ExtractedMemory(**state["extracted"])
    new_prov = score_source(extracted.source, extracted.confidence)
    analyses: list[dict[str, Any]] = []
    for raw in state.get("candidates", []):
        existing = Memory(**raw)
        if existing.status in (MemoryStatus.REJECTED.value, MemoryStatus.DELETED.value):
            continue
        sim = similarity(state["embedding_text"], existing)
        an = detect(extracted, existing, sim, new_prov,
                    use_llm=state.get("use_llm", True))
        if an.signals:
            analyses.append(
                {
                    "existing_id": existing.id,
                    "similarity": an.similarity,
                    "same_entity": an.same_entity,
                    "same_attribute": an.same_attribute,
                    "same_context": an.same_context,
                    "value_equal": an.value_equal,
                    "contradiction_kind": an.contradiction_kind,
                    "conflict_types": [t.value for t in an.conflict_types],
                    "severity": an.severity,
                    "signals": [s.model_dump() for s in an.signals],
                    "explanation": an.explanation(),
                    "new_credibility": an.new_provenance.credibility,
                    "existing_credibility": an.existing_provenance.credibility,
                    "temporal_relationship": getattr(
                        an.temporal, "relationship", "unknown"
                    ),
                }
            )
    analyses.sort(key=lambda a: (a["same_attribute"], a["severity"], a["similarity"]),
                  reverse=True)
    state["analyses"] = analyses
    _stage(state, "detect_conflicts",
           {"signals_found": len(analyses),
            "types": sorted({t for a in analyses for t in a["conflict_types"]})})
    return state


def node_evaluate_temporal_validity(state: IngestionState) -> IngestionState:
    if state.get("aborted"):
        return state
    extracted = ExtractedMemory(**state["extracted"])
    verdicts: dict[str, Any] = {}
    for raw in state.get("candidates", []):
        existing = Memory(**raw)
        v = compare(extracted, existing)
        verdicts[existing.id] = v.as_dict()
    state["temporal"] = {
        "new_valid_from": extracted.valid_from.isoformat() if extracted.valid_from else None,
        "new_valid_until": extracted.valid_until.isoformat() if extracted.valid_until else None,
        "recorded_at": utcnow().isoformat(),
        "per_candidate": verdicts,
        "note": (
            "Valid time (when the fact held) is tracked separately from transaction "
            "time (when the system learned it)."
        ),
    }
    _stage(state, "evaluate_temporal_validity", {"compared": len(verdicts)})
    return state


def node_evaluate_provenance(state: IngestionState) -> IngestionState:
    if state.get("aborted"):
        return state
    extracted = ExtractedMemory(**state["extracted"])
    prov = score_source(extracted.source, extracted.confidence)
    state["provenance"] = prov.as_dict()
    state["extracted"]["source"]["reliability"] = round(
        max(extracted.source.reliability, 0.0), 3
    )
    _stage(state, "evaluate_provenance",
           {"credibility": round(prov.credibility, 3), "verified": prov.verified})
    return state


def _exact_live_duplicate(extracted: ExtractedMemory, uid: str):
    """A live memory already carrying this exact fact, from the canonical records.

    Checked against the database rather than the retrieved candidate pool so a
    restatement is caught even when the original never surfaced as a candidate.
    """
    def norm(v: str | None) -> str:
        return re.sub(r"[^a-z0-9]", "", (v or "").lower())

    for m in memory_repo.find_slot(
        uid, entity_id_of(extracted.entity), extracted.attribute
    ):
        if (
            norm(m.value) == norm(extracted.value)
            and norm(m.context) == norm(extracted.context)
        ):
            return m
    return None


def node_resolve_conflict(state: IngestionState) -> IngestionState:
    if state.get("aborted"):
        return state
    extracted = ExtractedMemory(**state["extracted"])
    analyses = _rebuild_analyses(state)
    res = resolve(extracted, analyses, state["user_id"],
                  use_llm=state.get("use_llm", True),
                  exact_duplicate=_exact_live_duplicate(extracted, state["user_id"]))
    state["resolution"] = res.as_dict()
    if res.conflict:
        conflict_repo.create(res.conflict)
        state["conflicts"] = [res.conflict.model_dump()]
    else:
        state["conflicts"] = []
    _stage(state, "resolve_conflict",
           {"decision": res.decision.value, "explanation": res.explanation[:300]})
    return state


def _rebuild_analyses(state: IngestionState) -> list:
    """Reconstruct ConflictAnalysis objects for the resolver."""
    from app.services.conflict_detection import ConflictAnalysis, ConflictSignal
    from app.services.provenance import score_source as _score
    from app.schemas.memory import SourceInfo as _SI

    extracted = ExtractedMemory(**state["extracted"])
    out = []
    by_id = {c["id"]: Memory(**c) for c in state.get("candidates", [])}
    for a in state.get("analyses", []):
        existing = by_id.get(a["existing_id"])
        if existing is None:
            continue
        an = ConflictAnalysis(
            existing=existing,
            similarity=a["similarity"],
            same_entity=a["same_entity"],
            same_attribute=a["same_attribute"],
            same_context=a["same_context"],
            value_equal=a["value_equal"],
            contradiction_kind=a.get("contradiction_kind", ""),
            signals=[ConflictSignal(**s) for s in a["signals"]],
            new_provenance=_score(extracted.source, extracted.confidence),
            existing_provenance=_score(
                _SI(
                    source_name=existing.source_name,
                    source_type=existing.source_type,
                    source_url=existing.source_url,
                    reliability=existing.source_reliability,
                    verified=existing.verification_status
                    == VerificationStatus.VERIFIED.value,
                    evidence=existing.evidence,
                ),
                existing.confidence,
            ),
        )
        an.temporal = _TemporalShim(a.get("temporal_relationship", "same_window"))
        out.append(an)
    return out


class _TemporalShim:
    def __init__(self, relationship: str) -> None:
        self.relationship = relationship
        self.explanation = f"temporal relationship: {relationship}"


# --------------------------------------------------------------------------- #
# Persistence nodes
# --------------------------------------------------------------------------- #
def node_human_review(state: IngestionState) -> IngestionState:
    """PENDING_REVIEW: both claims are preserved; nothing is overwritten."""
    _stage(state, "human_review", {"queued": True,
                                   "conflict_ids": [c["id"] for c in state.get("conflicts", [])]})
    return state


def node_update_memory_graph(state: IngestionState) -> IngestionState:
    """Update the property graph to reflect the lifecycle change.

    The id of a memory that is about to be created is allocated here so the
    SUPERSEDED_BY / DERIVED_FROM edges reference the final id.
    """
    if state.get("aborted"):
        return state
    res = state.get("resolution", {})
    decision = res.get("decision")
    extracted = ExtractedMemory(**state["extracted"])
    uid = state["user_id"]

    creates_new = decision in (
        ResolutionDecision.REPLACE.value,
        ResolutionDecision.COEXIST.value,
        ResolutionDecision.PENDING_REVIEW.value,
    ) and not res.get("duplicate")
    if creates_new:
        state["pending_memory_id"] = f"mem_{uuid4().hex[:16]}"
        new_id = state["pending_memory_id"]
    else:
        new_id = res.get("modify_target_id") or ""

    if decision == ResolutionDecision.REPLACE.value:
        for old_id in res.get("supersede_ids", []):
            graph_update.mark_superseded(uid, old_id, new_id, extracted.attribute)
    elif decision == ResolutionDecision.MODIFY.value:
        target = res.get("modify_target_id")
        if target and new_id:
            graph_update.mark_derived(uid, new_id, target)
    elif decision == ResolutionDecision.PENDING_REVIEW.value:
        existing_id = res.get("target_memory_id")
        if existing_id:
            graph_update.mark_contradiction(
                uid, new_id, existing_id, extracted.attribute,
                res.get("explanation", ""),
            )

    # Corroboration: an identical value from another source supports the memory.
    for a in state.get("analyses", []):
        if a.get("value_equal") and a.get("existing_id") and new_id:
            graph_update.mark_supported(uid, new_id, a["existing_id"])

    _stage(state, "update_memory_graph",
           {"decision": decision, "new_memory_id": new_id or None})
    return state


def node_persist_memory(state: IngestionState) -> IngestionState:
    """Single transactional write of all relational state."""
    if state.get("aborted"):
        return _persist_aborted(state)

    extracted = ExtractedMemory(**state["extracted"])
    res = state.get("resolution", {})
    decision = res.get("decision")
    uid = state["user_id"]
    prov = state.get("provenance", {})
    now = utcnow()

    # Idempotency: a replayed submission is a no-op.
    replay = memory_repo.find_ingestion(uid, state.get("idempotency_key"))
    if replay:
        state["idempotent_replay"] = True
        state["memory"] = replay["result"].get("memory")
        _stage(state, "persist_memory", {"idempotent_replay": True})
        return state

    affected: list[str] = []

    if decision == ResolutionDecision.REJECT.value:
        memory_repo.record_rejected_claim(
            uid, extracted, res.get("explanation", ""), res.get("modify_target_id")
        )
        memory_repo.add_event(
            uid, "rejected", res.get("explanation", ""), entity=extracted.entity,
            attribute=extracted.attribute, decision=decision,
            valid_from=extracted.valid_from, valid_until=extracted.valid_until,
            payload={"value": extracted.value},
        )
        state["memory"] = None
        state["affected"] = affected

    elif decision == ResolutionDecision.MODIFY.value:
        target_id = res["modify_target_id"]
        before = memory_repo.get(target_id, uid)
        if before is None:  # pragma: no cover - defensive
            state["aborted"] = True
            state["abort_reason"] = f"Modification target {target_id} disappeared."
            return _persist_aborted(state)
        new_rev = before.revision + 1
        memory_repo.update(
            target_id,
            value=extracted.value,
            context=extracted.context or before.context,
            confidence=extracted.confidence,
            valid_from=extracted.valid_from or before.valid_from,
            valid_until=extracted.valid_until or before.valid_until,
            category=extracted.category,
            text=f"{extracted.entity} {extracted.attribute}: {extracted.value}"
            + (f" [{extracted.context}]" if extracted.context else ""),
            embedding_text=state["embedding_text"],
            source_name=extracted.source.source_name,
            source_type=extracted.source.source_type
            if isinstance(extracted.source.source_type, str)
            else extracted.source.source_type.value,
            source_url=extracted.source.source_url,
            source_reliability=extracted.source.reliability,
            evidence=extracted.source.evidence,
            verification_status=verification_status_for(extracted.source, prov.get("credibility", 0.5)),
            revision=new_rev,
            derived_from_id=before.id,
            is_correction=extracted.is_correction or before.is_correction,
            is_transition=extracted.is_transition or before.is_transition,
            last_decision=decision,
            last_explanation=res.get("explanation"),
            updated_at=now,
        )
        memory_repo.add_revision(
            target_id, uid, "modified", decision, res.get("explanation"),
            before.model_dump(),
        )
        memory_repo.add_event(
            uid, "modified",
            f"{extracted.entity} {extracted.attribute}: '{before.value}' -> "
            f"'{extracted.value}' (revision {new_rev})",
            memory_id=target_id, entity=extracted.entity,
            attribute=extracted.attribute, decision=decision,
            valid_from=extracted.valid_from, valid_until=extracted.valid_until,
            payload={"from": before.value, "to": extracted.value, "revision": new_rev},
        )
        updated = memory_repo.get(target_id, uid)
        state["memory"] = updated.model_dump() if updated else None
        state["affected"] = [target_id]

    elif decision == ResolutionDecision.REPLACE.value:
        new_id = state.get("pending_memory_id") or f"mem_{uuid4().hex[:16]}"
        for old_id in res.get("supersede_ids", []):
            old = memory_repo.get(old_id, uid)
            if old is None:
                continue
            close_at = extracted.valid_from or now
            memory_repo.set_status(
                old_id, MemoryStatus.HISTORICAL, superseded_by_id=new_id,
                valid_until=old.valid_until or close_at,
            )
            memory_repo.add_revision(
                old_id, uid, "superseded", decision, res.get("explanation"),
                old.model_dump(),
            )
            memory_repo.add_event(
                uid, "superseded",
                f"{old.entity} {old.attribute}: '{old.value}' became historical, "
                f"superseded by '{extracted.value}'",
                memory_id=old_id, entity=old.entity, attribute=old.attribute,
                decision=decision, valid_from=old.valid_from,
                valid_until=old.valid_until or close_at,
                payload={"superseded_by": new_id},
            )
            affected.append(old_id)
        mem = _new_memory(new_id, uid, extracted, state, decision, res,
                          supersedes_id=(res.get("supersede_ids") or [None])[0])
        memory_repo.create(mem, state.get("embedding"), extracted.keywords)
        memory_repo.add_revision(mem.id, uid, "created", decision,
                                 res.get("explanation"), mem.model_dump())
        memory_repo.add_event(
            uid, "created",
            f"{mem.entity} {mem.attribute}: {mem.value} (replaced "
            f"{', '.join(res.get('supersede_ids', [])) or 'nothing'})",
            memory_id=mem.id, entity=mem.entity, attribute=mem.attribute,
            decision=decision, valid_from=mem.valid_from, valid_until=mem.valid_until,
        )
        state["memory"] = mem.model_dump()
        state["affected"] = affected + [mem.id]

    else:  # COEXIST / PENDING_REVIEW / duplicate
        if res.get("duplicate"):
            target = res.get("target_memory_id") or (res.get("modify_target_id"))
            state["memory"] = (
                memory_repo.get(target, uid).model_dump()
                if target and memory_repo.get(target, uid)
                else None
            )
            memory_repo.add_event(
                uid, "duplicate_ignored",
                res.get("explanation", "Duplicate memory ignored."),
                memory_id=(state["memory"] or {}).get("id"),
                entity=extracted.entity, attribute=extracted.attribute,
                decision=decision,
            )
            state["affected"] = [(state["memory"] or {}).get("id")]
        else:
            new_id = state.get("pending_memory_id") or f"mem_{uuid4().hex[:16]}"
            mem = _new_memory(new_id, uid, extracted, state, decision, res)
            memory_repo.create(mem, state.get("embedding"), extracted.keywords)
            memory_repo.add_revision(mem.id, uid, "created", decision,
                                     res.get("explanation"), mem.model_dump())
            memory_repo.add_event(
                uid, "created",
                f"{mem.entity} {mem.attribute}: {mem.value}"
                + (f" [{mem.context}]" if mem.context else "")
                + (f" (pending review)" if decision == ResolutionDecision.PENDING_REVIEW.value else ""),
                memory_id=mem.id, entity=mem.entity, attribute=mem.attribute,
                decision=decision, valid_from=mem.valid_from, valid_until=mem.valid_until,
            )
            state["memory"] = mem.model_dump()
            state["affected"] = [mem.id]

    _stage(state, "persist_memory", {"affected": state.get("affected", [])})
    return state


def _new_memory(new_id: str, uid: str, extracted: ExtractedMemory, state: IngestionState,
                decision: str, res: dict, supersedes_id: str | None = None) -> Memory:
    prov = state.get("provenance", {})
    stype = extracted.source.source_type
    stype = stype if isinstance(stype, str) else stype.value
    return Memory(
        id=new_id,
        user_id=uid,
        entity=extracted.entity,
        entity_id=entity_id_of(extracted.entity),
        attribute=extracted.attribute,
        value=extracted.value,
        context=extracted.context,
        category=extracted.category,
        status=res.get("new_status", MemoryStatus.ACTIVE.value),
        verification_status=verification_status_for(extracted.source, prov.get("credibility", 0.5)),
        confidence=extracted.confidence,
        valid_from=extracted.valid_from,
        valid_until=extracted.valid_until,
        recorded_at=utcnow(),
        source_name=extracted.source.source_name,
        source_type=stype,
        source_url=extracted.source.source_url,
        source_reliability=extracted.source.reliability,
        evidence=extracted.source.evidence,
        revision=1,
        supersedes_id=supersedes_id,
        text=f"{extracted.entity} {extracted.attribute}: {extracted.value}"
        + (f" [{extracted.context}]" if extracted.context else ""),
        embedding_text=state["embedding_text"],
        idempotency_key=state.get("idempotency_key"),
        is_transition=extracted.is_transition,
        is_correction=extracted.is_correction,
        last_decision=decision,
        last_explanation=res.get("explanation"),
    )


def _persist_aborted(state: IngestionState) -> IngestionState:
    """Validation/extraction failure: keep an audit trail, store nothing."""
    memory_repo.add_event(
        state["user_id"], "rejected_input",
        state.get("abort_reason", "Input rejected before storage."),
        entity=(state.get("extracted") or {}).get("entity", ""),
        attribute=(state.get("extracted") or {}).get("attribute", ""),
        payload={"stage": state.get("stages", [])[-1]["node"] if state.get("stages") else "unknown"},
    )
    state["memory"] = None
    state["affected"] = []
    _stage(state, "persist_memory", {"skipped": True,
                                     "reason": state.get("abort_reason")})
    return state


def node_index_memory(state: IngestionState) -> IngestionState:
    """Secondary indexes (vector + graph). Failures are logged and reconciled."""
    if state.get("aborted") or not state.get("memory"):
        _stage(state, "index_memory", {"skipped": True})
        return state
    mem = Memory(**state["memory"])
    res = state.get("resolution", {})
    try:
        graph_update.index_memory(
            mem,
            supersedes_id=res.get("supersede_ids", [None])[0]
            if res.get("decision") == ResolutionDecision.REPLACE.value
            else None,
            derived_from_id=res.get("modify_target_id")
            if res.get("decision") == ResolutionDecision.MODIFY.value
            else None,
            contradicts_ids=[
                c.get("existing_memory_id")
                for c in state.get("conflicts", [])
                if c.get("existing_memory_id")
            ],
            depends_on=state.get("depends_on", []),
        )
        _stage(state, "index_memory", {"indexed": mem.id})
    except Exception as exc:  # pragma: no cover
        logger.error("Index update failed for %s: %s", mem.id, exc)
        state.setdefault("warnings", []).append(
            f"Secondary index update failed ({exc}); run POST /api/reconcile to repair."
        )
        _stage(state, "index_memory", {"error": str(exc)})
    return state


# --------------------------------------------------------------------------- #
# Routing
# --------------------------------------------------------------------------- #
def route_after_validate(state: IngestionState) -> str:
    return "abort" if state.get("aborted") else "retrieve_related_memories"


def route_after_resolve(state: IngestionState) -> str:
    if state.get("aborted"):
        return "abort"
    decision = (state.get("resolution") or {}).get("decision")
    if decision == ResolutionDecision.PENDING_REVIEW.value:
        return "human_review"
    return "update_memory_graph"


def route_after_review(state: IngestionState) -> str:
    return "update_memory_graph"


def route_after_graph(state: IngestionState) -> str:
    return "abort" if state.get("aborted") else "persist_memory"


def build_graph():
    """Compile the LangGraph workflow."""
    from langgraph.graph import END, StateGraph

    g = StateGraph(IngestionState)
    g.add_node("extract_memory", node_extract_memory)
    g.add_node("validate_memory", node_validate_memory)
    g.add_node("retrieve_related_memories", node_retrieve_related_memories)
    g.add_node("detect_conflicts", node_detect_conflicts)
    g.add_node("evaluate_temporal_validity", node_evaluate_temporal_validity)
    g.add_node("evaluate_provenance", node_evaluate_provenance)
    g.add_node("resolve_conflict", node_resolve_conflict)
    g.add_node("human_review", node_human_review)
    g.add_node("update_memory_graph", node_update_memory_graph)
    g.add_node("persist_memory", node_persist_memory)
    g.add_node("index_memory", node_index_memory)

    g.set_entry_point("extract_memory")
    g.add_edge("extract_memory", "validate_memory")
    g.add_conditional_edges(
        "validate_memory", route_after_validate,
        {"retrieve_related_memories": "retrieve_related_memories", "abort": "persist_memory"},
    )
    g.add_edge("retrieve_related_memories", "detect_conflicts")
    g.add_edge("detect_conflicts", "evaluate_temporal_validity")
    g.add_edge("evaluate_temporal_validity", "evaluate_provenance")
    g.add_edge("evaluate_provenance", "resolve_conflict")
    g.add_conditional_edges(
        "resolve_conflict", route_after_resolve,
        {
            "human_review": "human_review",
            "update_memory_graph": "update_memory_graph",
            "abort": "persist_memory",
        },
    )
    g.add_conditional_edges(
        "human_review", route_after_review,
        {"update_memory_graph": "update_memory_graph"},
    )
    g.add_conditional_edges(
        "update_memory_graph", route_after_graph,
        {"persist_memory": "persist_memory", "abort": "persist_memory"},
    )
    g.add_edge("persist_memory", "index_memory")
    g.add_edge("index_memory", END)
    return g.compile()


_compiled = None


def get_workflow():
    global _compiled
    if _compiled is None:
        _compiled = build_graph()
    return _compiled


def run_ingestion(
    user_id: str,
    text: str | None = None,
    overrides: dict | None = None,
    source: dict | None = None,
    idempotency_key: str | None = None,
    use_llm: bool = True,
    depends_on: list[str] | None = None,
) -> dict:
    """Execute the workflow and return the ingestion result payload."""
    request_id = f"ing_{uuid4().hex[:16]}"
    state: IngestionState = {
        "request_id": request_id,
        "user_id": user_id,
        "text": text or "",
        "overrides": overrides or {},
        "source": source or {},
        "idempotency_key": idempotency_key,
        "depends_on": depends_on or [],
        "use_llm": use_llm,
        "stages": [],
        "warnings": [],
        "affected": [],
        "conflicts": [],
        "aborted": False,
    }
    wf = get_workflow()
    final = wf.invoke(state, config={"recursion_limit": 40})

    resolution = final.get("resolution") or {}
    decision = resolution.get("decision") or ResolutionDecision.REJECT.value
    explanation = resolution.get("explanation") or final.get("abort_reason") or "Rejected."
    if final.get("aborted"):
        decision = ResolutionDecision.REJECT.value

    result = {
        "request_id": request_id,
        "idempotent_replay": bool(final.get("idempotent_replay")),
        "decision": decision,
        "explanation": explanation,
        "memory": final.get("memory"),
        "affected_memory_ids": final.get("affected", []),
        "conflicts": final.get("conflicts", []),
        "extracted": final.get("extracted"),
        "validation": final.get("validation"),
        "retrieval_summary": final.get("retrieval_summary", {}),
        "stages": final.get("stages", []),
        "warnings": final.get("warnings", []),
        "provenance": final.get("provenance"),
        "temporal": final.get("temporal"),
    }
    memory_repo.save_ingestion(
        request_id, user_id, idempotency_key, text, decision, result,
        final.get("stages", []),
    )
    return result
