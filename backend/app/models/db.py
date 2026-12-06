"""SQLAlchemy ORM models.

Everything is bitemporal: `valid_from`/`valid_until` describe when a fact held
in the real world, `recorded_at`/`updated_at` describe when the system learned
it. Historical rows are never deleted by conflict resolution.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, (set, frozenset)):
        return sorted(obj)
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    return str(obj)


class JSONDict(TypeDecorator):
    """JSON column that tolerates datetimes/enum-like values in audit payloads."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect) -> str | None:
        if value is None:
            return None
        return json.dumps(value, default=_json_default, ensure_ascii=False)

    def process_result_value(self, value: str | None, dialect) -> Any:
        if value is None:
            return None
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None


class Base(DeclarativeBase):
    pass


class MemoryRow(Base):
    __tablename__ = "memories"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)

    entity: Mapped[str] = mapped_column(String(200), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(200), nullable=False)
    attribute: Mapped[str] = mapped_column(String(200), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[str | None] = mapped_column(String(1000))
    category: Mapped[str] = mapped_column(String(50), default="fact")
    status: Mapped[str] = mapped_column(String(30), default="active", index=True)
    verification_status: Mapped[str] = mapped_column(String(30), default="unverified")

    confidence: Mapped[float] = mapped_column(Float, default=0.7)

    # valid time
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # transaction time
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    source_name: Mapped[str] = mapped_column(String(200), default="unknown")
    source_type: Mapped[str] = mapped_column(String(50), default="unknown")
    source_url: Mapped[str | None] = mapped_column(String(1000))
    source_reliability: Mapped[float] = mapped_column(Float, default=0.5)
    evidence: Mapped[str | None] = mapped_column(Text)

    revision: Mapped[int] = mapped_column(Integer, default=1)
    supersedes_id: Mapped[str | None] = mapped_column(String(64))
    superseded_by_id: Mapped[str | None] = mapped_column(String(64))
    derived_from_id: Mapped[str | None] = mapped_column(String(64))

    text: Mapped[str] = mapped_column(Text, default="")
    embedding_text: Mapped[str] = mapped_column(Text, default="")
    embedding: Mapped[list[float] | None] = mapped_column(JSONDict)
    keywords: Mapped[list[str]] = mapped_column(JSONDict, default=list)
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    is_transition: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_correction: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    last_decision: Mapped[str | None] = mapped_column(String(30))
    last_explanation: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_memories_slot", "user_id", "entity_id", "attribute", "status"),
        Index("ix_memories_valid", "user_id", "valid_from", "valid_until"),
        UniqueConstraint(
            "user_id", "idempotency_key", name="uq_memories_idempotency"
        ),
    )


class MemoryRevisionRow(Base):
    """Immutable audit log of every change to a memory slot."""

    __tablename__ = "memory_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    memory_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[str] = mapped_column(String(100), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    action: Mapped[str] = mapped_column(String(40))
    decision: Mapped[str | None] = mapped_column(String(30))
    explanation: Mapped[str | None] = mapped_column(Text)
    snapshot: Mapped[dict] = mapped_column(JSONDict, default=dict)
    actor: Mapped[str] = mapped_column(String(100), default="system")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class ConflictRow(Base):
    __tablename__ = "conflicts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(100), index=True)
    new_memory_id: Mapped[str | None] = mapped_column(String(64))
    existing_memory_id: Mapped[str | None] = mapped_column(String(64))
    new_value: Mapped[str] = mapped_column(Text, default="")
    existing_value: Mapped[str] = mapped_column(Text, default="")
    entity: Mapped[str] = mapped_column(String(200), default="")
    attribute: Mapped[str] = mapped_column(String(200), default="")
    conflict_types: Mapped[list[str]] = mapped_column(JSONDict, default=list)
    signals: Mapped[list[dict]] = mapped_column(JSONDict, default=list)
    similarity: Mapped[float] = mapped_column(Float, default=0.0)
    explanation: Mapped[str] = mapped_column(Text, default="")
    decision: Mapped[str | None] = mapped_column(String(30))
    decision_explanation: Mapped[str | None] = mapped_column(Text)
    new_reliability: Mapped[float] = mapped_column(Float, default=0.5)
    existing_reliability: Mapped[float] = mapped_column(Float, default=0.5)
    review_status: Mapped[str] = mapped_column(String(30), default="open", index=True)
    resolved_by: Mapped[str | None] = mapped_column(String(100))
    resolution_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RejectedClaimRow(Base):
    """REJECT never loses data - the claim is kept in an audit record."""

    __tablename__ = "rejected_claims"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(100), index=True)
    entity: Mapped[str] = mapped_column(String(200), default="")
    attribute: Mapped[str] = mapped_column(String(200), default="")
    value: Mapped[str] = mapped_column(Text, default="")
    context: Mapped[str | None] = mapped_column(String(1000))
    reason: Mapped[str] = mapped_column(Text, default="")
    source_name: Mapped[str] = mapped_column(String(200), default="unknown")
    source_type: Mapped[str] = mapped_column(String(50), default="unknown")
    source_reliability: Mapped[float] = mapped_column(Float, default=0.5)
    blocked_memory_id: Mapped[str | None] = mapped_column(String(64))
    raw_text: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class IngestionRow(Base):
    """Idempotency ledger + full workflow trace for each submission."""

    __tablename__ = "ingestions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(100), index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    raw_text: Mapped[str | None] = mapped_column(Text)
    decision: Mapped[str | None] = mapped_column(String(30))
    result_json: Mapped[dict] = mapped_column(JSONDict, default=dict)
    stages: Mapped[list[dict]] = mapped_column(JSONDict, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )

    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_ingestions_key"),
    )


class GraphEdgeRow(Base):
    """Embedded property graph. Mirrors what would live in Neo4j."""

    __tablename__ = "graph_edges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(100), index=True)
    source_id: Mapped[str] = mapped_column(String(200), index=True)
    source_label: Mapped[str] = mapped_column(String(50), default="Entity")
    target_id: Mapped[str] = mapped_column(String(200), index=True)
    target_label: Mapped[str] = mapped_column(String(50), default="Entity")
    edge_type: Mapped[str] = mapped_column(String(50), index=True)
    properties: Mapped[dict] = mapped_column(JSONDict, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    __table_args__ = (
        Index("ix_graph_edge_lookup", "user_id", "source_id", "edge_type"),
    )


class EventRow(Base):
    """Chronological event log used by the Memory Timeline page."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(100), index=True)
    memory_id: Mapped[str | None] = mapped_column(String(64), index=True)
    entity: Mapped[str] = mapped_column(String(200), default="")
    attribute: Mapped[str] = mapped_column(String(200), default="")
    event_type: Mapped[str] = mapped_column(String(40), default="created")
    decision: Mapped[str | None] = mapped_column(String(30))
    summary: Mapped[str] = mapped_column(Text, default="")
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    payload: Mapped[dict] = mapped_column(JSONDict, default=dict)
