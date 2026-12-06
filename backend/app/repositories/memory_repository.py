"""Repository layer: all persistence for memories, revisions, conflicts,
rejected claims, ingestions and events. Repositories own the transactional
boundary for relational writes and keep the vector/graph indexes reconciled.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.logging_conf import get_logger
from app.models.database import session_scope
from app.models.db import (
    ConflictRow,
    EventRow,
    IngestionRow,
    MemoryRevisionRow,
    MemoryRow,
    RejectedClaimRow,
)
from app.schemas.memory import (
    Conflict,
    ConflictSignal,
    ConflictType,
    ExtractedMemory,
    Memory,
    MemoryStatus,
    utcnow,
)
from app.services.embeddings import cosine
from app.stores.graph_store import get_graph_store
from app.stores.vector_store import get_vector_store

logger = get_logger(__name__)


def _entity_id(name: str) -> str:
    slug = " ".join((name or "").split()).lower()
    return "ent_" + slug.replace(" ", "-")


def entity_id_of(name: str) -> str:
    return _entity_id(name)


def _to_memory(row: MemoryRow) -> Memory:
    data = {c.name: getattr(row, c.name) for c in row.__table__.columns}
    data.pop("embedding", None)
    data.pop("keywords", None)
    return Memory(**data)


class MemoryRepository:
    # ------------------------------------------------------------------ #
    # writes
    # ------------------------------------------------------------------ #
    def create(self, memory: Memory, embedding: list[float] | None = None,
               keywords: list[str] | None = None) -> Memory:
        with session_scope() as s:
            row = MemoryRow(
                **{
                    k: v
                    for k, v in memory.model_dump().items()
                    if k in MemoryRow.__table__.columns.keys()
                }
            )
            row.embedding = embedding
            row.keywords = keywords or []
            s.add(row)
        self._index(memory, embedding)
        return memory

    def update(self, memory_id: str, **fields: Any) -> Optional[Memory]:
        with session_scope() as s:
            row = s.get(MemoryRow, memory_id)
            if row is None:
                return None
            for k, v in fields.items():
                if hasattr(row, k) and k in MemoryRow.__table__.columns.keys():
                    setattr(row, k, v)
            row.updated_at = utcnow()
            s.flush()
            memory = _to_memory(row)
            embedding = row.embedding
        if any(
            k in fields
            for k in ("value", "entity", "attribute", "context", "status", "embedding_text")
        ):
            self._index(memory, embedding)
        return memory

    def set_status(self, memory_id: str, status: MemoryStatus,
                   superseded_by_id: str | None = None,
                   valid_until: datetime | None = None) -> Optional[Memory]:
        fields: dict[str, Any] = {"status": status.value}
        if superseded_by_id:
            fields["superseded_by_id"] = superseded_by_id
        if valid_until is not None:
            fields["valid_until"] = valid_until
        return self.update(memory_id, **fields)

    def _index(self, memory: Memory, embedding: list[float] | None) -> None:
        """Best-effort secondary index write; failures are logged, not fatal."""
        try:
            vec = embedding
            if vec is None:
                from app.services.embeddings import embed_one

                vec = embed_one(memory.embedding_text or memory.text or memory.value)
            get_vector_store().upsert(
                memory_id=memory.id,
                user_id=memory.user_id,
                vector=vec,
                document=memory.embedding_text or memory.text,
                metadata={
                    "entity_id": memory.entity_id,
                    "attribute": memory.attribute.lower(),
                    "status": memory.status,
                    "category": memory.category,
                },
            )
        except Exception as exc:  # pragma: no cover
            logger.error("Vector index write failed for %s: %s", memory.id, exc)

    # ------------------------------------------------------------------ #
    # reads
    # ------------------------------------------------------------------ #
    def get(self, memory_id: str, user_id: str | None = None) -> Optional[Memory]:
        with session_scope() as s:
            row = s.get(MemoryRow, memory_id)
            if row is None:
                return None
            if user_id and row.user_id != user_id:
                # Cross-tenant access is refused, indistinguishable from missing.
                return None
            return _to_memory(row)

    def list(
        self,
        user_id: str,
        *,
        entity: str | None = None,
        attribute: str | None = None,
        category: str | None = None,
        status: str | None = None,
        context: str | None = None,
        search: str | None = None,
        include_historical: bool = True,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Memory], int]:
        page = max(1, page)
        page_size = max(1, min(page_size, 200))
        stmt = select(MemoryRow).where(MemoryRow.user_id == user_id)
        if entity:
            stmt = stmt.where(MemoryRow.entity_id == _entity_id(entity))
        if attribute:
            stmt = stmt.where(func.lower(MemoryRow.attribute) == attribute.lower())
        if category:
            stmt = stmt.where(MemoryRow.category == category)
        if status:
            stmt = stmt.where(MemoryRow.status == status)
        elif not include_historical:
            stmt = stmt.where(MemoryRow.status == MemoryStatus.ACTIVE.value)
        if context:
            stmt = stmt.where(func.lower(MemoryRow.context).like(f"%{context.lower()}%"))
        if search:
            like = f"%{search.lower()}%"
            stmt = stmt.where(
                or_(
                    func.lower(MemoryRow.value).like(like),
                    func.lower(MemoryRow.entity).like(like),
                    func.lower(MemoryRow.attribute).like(like),
                    func.lower(MemoryRow.text).like(like),
                )
            )
        total = (
            s_count := self._count(stmt.with_only_columns(func.count(), maintain_column_froms=True))
        )
        with session_scope() as s:
            rows = (
                s.execute(
                    stmt.order_by(MemoryRow.recorded_at.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
                .scalars()
                .all()
            )
            items = [_to_memory(r) for r in rows]
        return items, s_count

    def _count(self, stmt) -> int:
        with session_scope() as s:
            return int(s.execute(stmt).scalar() or 0)

    def find_slot(
        self,
        user_id: str,
        entity_id: str,
        attribute: str,
        statuses: tuple[str, ...] = (MemoryStatus.ACTIVE.value, MemoryStatus.PENDING_REVIEW.value),
    ) -> list[Memory]:
        """All memories occupying the same (entity, attribute) slot."""
        with session_scope() as s:
            rows = s.execute(
                select(MemoryRow)
                .where(
                    MemoryRow.user_id == user_id,
                    MemoryRow.entity_id == entity_id,
                    func.lower(MemoryRow.attribute) == attribute.lower(),
                    MemoryRow.status.in_(statuses),
                )
                .order_by(MemoryRow.recorded_at.desc())
            ).scalars().all()
        return [_to_memory(r) for r in rows]

    def vector_candidates(
        self, user_id: str, vector: list[float], top_k: int
    ) -> list[tuple[Memory, list[float]]]:
        """Semantic candidates: Chroma first, exhaustive cosine scan as fallback.

        Returns (memory, embedding) pairs so callers can score without a re-read.
        """
        store = get_vector_store()
        pairs = store.query(vector, user_id=user_id, top_k=top_k * 2)
        found: list[tuple[Memory, list[float]]] = []
        seen: set[str] = set()
        for mid, _sim in pairs:
            m = self.get(mid, user_id)
            if m and m.id not in seen:
                seen.add(m.id)
                found.append((m, self.embedding_of(mid) or []))
        if len(found) < top_k:
            # Embedded fallback: score every active/historical memory directly.
            with session_scope() as s:
                rows = s.execute(
                    select(MemoryRow).where(
                        MemoryRow.user_id == user_id,
                        MemoryRow.status.in_(
                            (
                                MemoryStatus.ACTIVE.value,
                                MemoryStatus.PENDING_REVIEW.value,
                                MemoryStatus.HISTORICAL.value,
                            )
                        )
                    )
                ).scalars().all()
            scored = []
            for r in rows:
                if r.id in seen:
                    continue
                sim = cosine(vector, r.embedding or [])
                scored.append((sim, r))
            scored.sort(key=lambda t: t[0], reverse=True)
            for sim, r in scored[: top_k * 2]:
                if sim <= 0:
                    continue
                seen.add(r.id)
                found.append((_to_memory(r), r.embedding or []))
        return found[:top_k]

    def embedding_of(self, memory_id: str) -> list[float] | None:
        with session_scope() as s:
            row = s.get(MemoryRow, memory_id)
            return list(row.embedding) if row and row.embedding else None

    def keyword_candidates(self, user_id: str, terms: list[str], top_k: int = 20) -> list[Memory]:
        like_terms = [t.lower() for t in terms if t and len(t) > 2]
        if not like_terms:
            return []
        conds = []
        for t in like_terms:
            conds.append(func.lower(MemoryRow.text).like(f"%{t}%"))
            conds.append(func.lower(MemoryRow.entity).like(f"%{t}%"))
        with session_scope() as s:
            rows = s.execute(
                select(MemoryRow)
                .where(MemoryRow.user_id == user_id, or_(*conds))
                .order_by(MemoryRow.recorded_at.desc())
                .limit(top_k * 2)
            ).scalars().all()
        return [_to_memory(r) for r in rows]

    # ------------------------------------------------------------------ #
    # revisions / events / audit
    # ------------------------------------------------------------------ #
    def add_revision(self, memory_id: str, user_id: str, action: str,
                     decision: str | None, explanation: str | None,
                     snapshot: dict, actor: str = "system") -> None:
        with session_scope() as s:
            prev = s.execute(
                select(func.max(MemoryRevisionRow.revision)).where(
                    MemoryRevisionRow.memory_id == memory_id
                )
            ).scalar() or 0
            s.add(
                MemoryRevisionRow(
                    memory_id=memory_id,
                    user_id=user_id,
                    revision=prev + 1,
                    action=action,
                    decision=decision,
                    explanation=explanation,
                    snapshot=snapshot,
                    actor=actor,
                )
            )

    def history(self, memory_id: str, user_id: str | None = None) -> list[dict]:
        with session_scope() as s:
            rows = s.execute(
                select(MemoryRevisionRow)
                .where(
                    MemoryRevisionRow.memory_id == memory_id,
                    *( [MemoryRevisionRow.user_id == user_id] if user_id else [] ),
                )
                .order_by(MemoryRevisionRow.revision.asc())
            ).scalars().all()
        return [
            {
                "revision": r.revision,
                "action": r.action,
                "decision": r.decision,
                "explanation": r.explanation,
                "actor": r.actor,
                "created_at": r.created_at,
                "snapshot": r.snapshot,
            }
            for r in rows
        ]

    def add_event(self, user_id: str, event_type: str, summary: str,
                  memory_id: str | None = None, entity: str = "",
                  attribute: str = "", decision: str | None = None,
                  valid_from: datetime | None = None,
                  valid_until: datetime | None = None,
                  payload: dict | None = None) -> None:
        with session_scope() as s:
            s.add(
                EventRow(
                    user_id=user_id,
                    event_type=event_type,
                    summary=summary,
                    memory_id=memory_id,
                    entity=entity,
                    attribute=attribute,
                    decision=decision,
                    valid_from=valid_from,
                    valid_until=valid_until,
                    payload=payload or {},
                )
            )

    def events(self, user_id: str, limit: int = 100,
               entity: str | None = None) -> list[dict]:
        stmt = select(EventRow).where(EventRow.user_id == user_id)
        if entity:
            stmt = stmt.where(func.lower(EventRow.entity) == entity.lower())
        with session_scope() as s:
            rows = s.execute(
                stmt.order_by(EventRow.recorded_at.desc(), EventRow.id.desc()).limit(limit)
            ).scalars().all()
        return [
            {
                "id": r.id,
                "event_type": r.event_type,
                "summary": r.summary,
                "memory_id": r.memory_id,
                "entity": r.entity,
                "attribute": r.attribute,
                "decision": r.decision,
                "valid_from": r.valid_from,
                "valid_until": r.valid_until,
                "recorded_at": r.recorded_at,
                "payload": r.payload or {},
            }
            for r in rows
        ]

    def record_rejected_claim(self, user_id: str, extracted: ExtractedMemory,
                              reason: str, blocked_memory_id: str | None) -> str:
        cid = f"rej_{uuid4().hex[:16]}"
        with session_scope() as s:
            s.add(
                RejectedClaimRow(
                    id=cid,
                    user_id=user_id,
                    entity=extracted.entity,
                    attribute=extracted.attribute,
                    value=extracted.value,
                    context=extracted.context,
                    reason=reason,
                    source_name=extracted.source.source_name,
                    source_type=extracted.source.source_type,
                    source_reliability=extracted.source.reliability,
                    blocked_memory_id=blocked_memory_id,
                    raw_text=extracted.raw_text,
                )
            )
        return cid

    def rejected_claims(self, user_id: str, limit: int = 100) -> list[dict]:
        with session_scope() as s:
            rows = s.execute(
                select(RejectedClaimRow)
                .where(RejectedClaimRow.user_id == user_id)
                .order_by(RejectedClaimRow.created_at.desc())
                .limit(limit)
            ).scalars().all()
        return [
            {c.name: getattr(r, c.name) for c in r.__table__.columns} for r in rows
        ]

    # ------------------------------------------------------------------ #
    # idempotency
    # ------------------------------------------------------------------ #
    def find_ingestion(self, user_id: str, idempotency_key: str | None) -> Optional[dict]:
        if not idempotency_key:
            return None
        with session_scope() as s:
            row = s.execute(
                select(IngestionRow).where(
                    IngestionRow.user_id == user_id,
                    IngestionRow.idempotency_key == idempotency_key,
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            return {"id": row.id, "result": row.result_json, "decision": row.decision}

    def save_ingestion(self, ingestion_id: str, user_id: str,
                       idempotency_key: str | None, raw_text: str | None,
                       decision: str | None, result: dict,
                       stages: list[dict]) -> None:
        with session_scope() as s:
            existing = s.execute(
                select(IngestionRow).where(
                    IngestionRow.user_id == user_id,
                    IngestionRow.idempotency_key == idempotency_key,
                )
            ).scalar_one_or_none() if idempotency_key else None
            if existing:
                existing.result_json = result
                existing.decision = decision
                existing.stages = stages
                return
            s.add(
                IngestionRow(
                    id=ingestion_id,
                    user_id=user_id,
                    idempotency_key=idempotency_key,
                    raw_text=raw_text,
                    decision=decision,
                    result_json=result,
                    stages=stages,
                )
            )

    # ------------------------------------------------------------------ #
    # analytics
    # ------------------------------------------------------------------ #
    def analytics(self, user_id: str) -> dict:
        with session_scope() as s:
            by_status = dict(
                s.execute(
                    select(MemoryRow.status, func.count())
                    .where(MemoryRow.user_id == user_id)
                    .group_by(MemoryRow.status)
                ).all()
            )
            by_category = dict(
                s.execute(
                    select(MemoryRow.category, func.count())
                    .where(MemoryRow.user_id == user_id, MemoryRow.status == "active")
                    .group_by(MemoryRow.category)
                ).all()
            )
            by_source = dict(
                s.execute(
                    select(MemoryRow.source_type, func.count())
                    .where(MemoryRow.user_id == user_id)
                    .group_by(MemoryRow.source_type)
                ).all()
            )
            total = sum(by_status.values())
            entities = int(
                s.execute(
                    select(func.count(func.distinct(MemoryRow.entity_id))).where(
                        MemoryRow.user_id == user_id
                    )
                ).scalar()
                or 0
            )
            avg_conf = s.execute(
                select(func.avg(MemoryRow.confidence)).where(
                    MemoryRow.user_id == user_id, MemoryRow.status == "active"
                )
            ).scalar()
            avg_rel = s.execute(
                select(func.avg(MemoryRow.source_reliability)).where(
                    MemoryRow.user_id == user_id, MemoryRow.status == "active"
                )
            ).scalar()
            verified = int(
                s.execute(
                    select(func.count()).where(
                        MemoryRow.user_id == user_id,
                        MemoryRow.verification_status == "verified",
                    )
                ).scalar()
                or 0
            )
            conflict_rows = s.execute(
                select(ConflictRow.decision, func.count())
                .where(ConflictRow.user_id == user_id)
                .group_by(ConflictRow.decision)
            ).all()
            open_conflicts = int(
                s.execute(
                    select(func.count()).where(
                        ConflictRow.user_id == user_id,
                        ConflictRow.review_status == "open",
                    )
                ).scalar()
                or 0
            )
            total_conflicts = int(
                s.execute(
                    select(func.count()).where(ConflictRow.user_id == user_id)
                ).scalar()
                or 0
            )
            rejected = int(
                s.execute(
                    select(func.count()).where(RejectedClaimRow.user_id == user_id)
                ).scalar()
                or 0
            )
            revisions = int(
                s.execute(
                    select(func.count()).where(MemoryRevisionRow.user_id == user_id)
                ).scalar()
                or 0
            )
            daily = s.execute(
                select(
                    func.date(MemoryRow.recorded_at).label("d"), func.count()
                )
                .where(MemoryRow.user_id == user_id)
                .group_by("d")
                .order_by("d")
            ).all()

        return {
            "total_memories": total,
            "active_memories": by_status.get("active", 0),
            "historical_memories": by_status.get("historical", 0)
            + by_status.get("superseded", 0),
            "pending_review": by_status.get("pending_review", 0),
            "rejected_memories": by_status.get("rejected", 0),
            "total_conflicts": total_conflicts,
            "open_conflicts": open_conflicts,
            "rejected_claims": rejected,
            "revisions": revisions,
            "entities": entities,
            "verified_memories": verified,
            "avg_confidence": round(float(avg_conf or 0), 3),
            "avg_source_reliability": round(float(avg_rel or 0), 3),
            "by_status": by_status,
            "by_category": by_category,
            "by_source_type": by_source,
            "by_decision": {k or "unknown": v for k, v in conflict_rows},
            "timeline": [{"date": str(d), "count": c} for d, c in daily],
        }

    def distinct_entities(self, user_id: str) -> list[str]:
        with session_scope() as s:
            rows = s.execute(
                select(MemoryRow.entity)
                .where(MemoryRow.user_id == user_id)
                .distinct()
                .order_by(MemoryRow.entity)
            ).scalars().all()
        return list(rows)

    def reconcile(self, user_id: str | None = None) -> dict:
        """Repair secondary indexes after a partial failure.

        Ensures every non-deleted memory has a vector entry and that graph
        edges referencing deleted memories are dropped.
        """
        from app.services.embeddings import embed_texts

        with session_scope() as s:
            stmt = select(MemoryRow)
            if user_id:
                stmt = stmt.where(MemoryRow.user_id == user_id)
            rows = s.execute(stmt).scalars().all()
        memories = [( _to_memory(r), r.embedding) for r in rows]
        missing = [m for m, e in memories if not e]
        if missing:
            vecs = embed_texts([m.embedding_text or m.text for m in missing])
            store = get_vector_store()
            for m, v in zip(missing, vecs):
                self.update(m.id, embedding=v)
                store.upsert(m.id, m.user_id, v, m.embedding_text or m.text,
                             {"entity_id": m.entity_id, "status": m.status})
        graph = get_graph_store()
        live = {m.id for m, _ in memories if m.status != "deleted"}
        removed = 0
        nodes, edges = graph.export(user_id, limit=5000)
        for e in edges:
            if (e.source.startswith("mem_") and e.source not in live) or (
                e.target.startswith("mem_") and e.target not in live
            ):
                graph.deactivate(user_id or "default", e.source, e.type, e.target)
                removed += 1
        return {"memories": len(memories), "re_embedded": len(missing), "edges_pruned": removed}


class ConflictRepository:
    def create(self, conflict: Conflict) -> Conflict:
        with session_scope() as s:
            s.add(
                ConflictRow(
                    **{
                        k: v
                        for k, v in conflict.model_dump().items()
                        if k in ConflictRow.__table__.columns.keys()
                    }
                )
            )
        return conflict

    def update(self, conflict_id: str, **fields: Any) -> Optional[Conflict]:
        with session_scope() as s:
            row = s.get(ConflictRow, conflict_id)
            if row is None:
                return None
            for k, v in fields.items():
                if k in ConflictRow.__table__.columns.keys():
                    setattr(row, k, v)
            s.flush()
            return _to_conflict(row)

    def get(self, conflict_id: str, user_id: str | None = None) -> Optional[Conflict]:
        with session_scope() as s:
            row = s.get(ConflictRow, conflict_id)
            if row is None or (user_id and row.user_id != user_id):
                return None
            return _to_conflict(row)

    def list(self, user_id: str, status: str | None = None,
             page: int = 1, page_size: int = 20) -> tuple[list[Conflict], int]:
        page, page_size = max(1, page), max(1, min(page_size, 200))
        stmt = select(ConflictRow).where(ConflictRow.user_id == user_id)
        if status:
            stmt = stmt.where(ConflictRow.review_status == status)
        with session_scope() as s:
            total = int(
                s.execute(
                    stmt.with_only_columns(func.count(), maintain_column_froms=True)
                ).scalar()
                or 0
            )
            rows = s.execute(
                stmt.order_by(ConflictRow.created_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
        return [_to_conflict(r) for r in rows], total

    def open_for_memory(self, memory_id: str, user_id: str) -> list[Conflict]:
        with session_scope() as s:
            rows = s.execute(
                select(ConflictRow).where(
                    ConflictRow.user_id == user_id,
                    ConflictRow.review_status == "open",
                    or_(
                        ConflictRow.new_memory_id == memory_id,
                        ConflictRow.existing_memory_id == memory_id,
                    ),
                )
            ).scalars().all()
        return [_to_conflict(r) for r in rows]


def _to_conflict(row: ConflictRow) -> Conflict:
    data = {c.name: getattr(row, c.name) for c in row.__table__.columns}
    data.pop("resolution_note", None)
    data["signals"] = [
        ConflictSignal(**sig) if isinstance(sig, dict) else sig
        for sig in (data.get("signals") or [])
    ]
    return Conflict(**data)


memory_repo = MemoryRepository()
conflict_repo = ConflictRepository()
