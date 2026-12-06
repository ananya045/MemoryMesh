"""Pydantic schemas: the validated contract for every memory that enters the system."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


# --------------------------------------------------------------------------- #
# Enumerations
# --------------------------------------------------------------------------- #
class MemoryStatus(str, Enum):
    ACTIVE = "active"
    HISTORICAL = "historical"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"
    PENDING_REVIEW = "pending_review"
    DELETED = "deleted"


class VerificationStatus(str, Enum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    DISPUTED = "disputed"
    REJECTED = "rejected"


class SourceType(str, Enum):
    USER = "user"
    DOCUMENTATION = "documentation"
    TICKET = "ticket"
    MONITORING = "monitoring"
    API = "api"
    LLM = "llm"
    UNKNOWN = "unknown"


class MemoryCategory(str, Enum):
    INFRASTRUCTURE = "infrastructure"
    CONFIGURATION = "configuration"
    PROJECT = "project"
    PREFERENCE = "preference"
    FACT = "fact"
    RELATIONSHIP = "relationship"
    EVENT = "event"
    OTHER = "other"


class ResolutionDecision(str, Enum):
    REPLACE = "REPLACE"
    MODIFY = "MODIFY"
    COEXIST = "COEXIST"
    REJECT = "REJECT"
    PENDING_REVIEW = "PENDING_REVIEW"


class ConflictType(str, Enum):
    DIRECT_CONTRADICTION = "direct_contradiction"
    OUTDATED_INFORMATION = "outdated_information"
    DUPLICATE = "duplicate"
    CONTEXTUAL_DIFFERENCE = "contextual_difference"
    TEMPORAL_CONFLICT = "temporal_conflict"
    SOURCE_RELIABILITY = "source_reliability"
    UNCERTAIN = "uncertain"


class ReviewStatus(str, Enum):
    OPEN = "open"
    APPROVED = "approved"
    REJECTED = "rejected"
    DISMISSED = "dismissed"


# --------------------------------------------------------------------------- #
# Provenance
# --------------------------------------------------------------------------- #
class SourceInfo(BaseModel):
    """Where a claim came from. LLM self-reported confidence is never trusted
    as independent verification - it is recorded, but verification_status and
    source reliability drive decisions."""

    model_config = ConfigDict(use_enum_values=True)

    source_name: str = Field("unknown", min_length=1, max_length=200)
    source_type: SourceType = SourceType.UNKNOWN
    source_url: Optional[str] = None
    # 0.0 = anonymous rumour, 1.0 = signed authoritative documentation.
    reliability: float = Field(0.5, ge=0.0, le=1.0)
    verified: bool = False
    evidence: Optional[str] = Field(
        default=None, max_length=4000, description="Supporting quote or reference."
    )

    @field_validator("source_url")
    @classmethod
    def _strip_url(cls, v: Optional[str]) -> Optional[str]:
        return v.strip() if v and v.strip() else None


# --------------------------------------------------------------------------- #
# Extraction output (validated before anything is persisted)
# --------------------------------------------------------------------------- #
class ExtractedMemory(BaseModel):
    """Structured representation of a single atomic claim."""

    model_config = ConfigDict(use_enum_values=True)

    entity: str = Field(..., min_length=1, max_length=200)
    attribute: str = Field(..., min_length=1, max_length=200)
    value: str = Field(..., min_length=1, max_length=4000)
    context: Optional[str] = Field(default=None, max_length=1000)
    category: MemoryCategory = MemoryCategory.FACT
    confidence: float = Field(0.7, ge=0.0, le=1.0)

    # Valid time: when the fact held in the real world.
    valid_from: Optional[datetime] = None
    valid_until: Optional[datetime] = None
    # Transaction time: when the system learned it (set by the system).
    recorded_at: Optional[datetime] = None

    source: SourceInfo = Field(default_factory=SourceInfo)
    raw_text: Optional[str] = Field(default=None, max_length=8000)
    keywords: list[str] = Field(default_factory=list)

    # Semantic cues that materially change conflict resolution:
    #   is_transition - the statement asserts a state change ("migrated to",
    #                   "upgraded to", "now uses"), so it supersedes the old value.
    #   is_correction - the statement asserts the previous value was wrong
    #                   ("corrected", "actually", "should be"), so it modifies it.
    is_transition: bool = False
    is_correction: bool = False

    @field_validator("entity", "attribute", "value")
    @classmethod
    def _normalise(cls, v: str) -> str:
        v = " ".join((v or "").split())
        if not v:
            raise ValueError("must not be blank")
        return v

    @field_validator("context")
    @classmethod
    def _normalise_context(cls, v: Optional[str]) -> Optional[str]:
        v = " ".join((v or "").split())
        return v or None

    @model_validator(mode="after")
    def _check_validity_window(self) -> "ExtractedMemory":
        if self.valid_from and self.valid_until and self.valid_until < self.valid_from:
            raise ValueError("valid_until must not precede valid_from")
        return self


class NewMemoryRequest(BaseModel):
    """What an API client submits. Either free-form `text` or explicit fields."""

    model_config = ConfigDict(use_enum_values=True)

    text: Optional[str] = Field(
        default=None,
        max_length=8000,
        description="Free-form statement; the extraction engine structures it.",
    )
    entity: Optional[str] = Field(default=None, max_length=200)
    attribute: Optional[str] = Field(default=None, max_length=200)
    value: Optional[str] = Field(default=None, max_length=4000)
    context: Optional[str] = Field(default=None, max_length=1000)
    category: Optional[MemoryCategory] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    valid_from: Optional[datetime] = None
    valid_until: Optional[datetime] = None
    source: SourceInfo = Field(default_factory=SourceInfo)
    depends_on: list[str] = Field(
        default_factory=list,
        description="IDs of existing memories this memory depends on.",
    )
    user_id: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Optional; the X-User-Id header takes precedence when sent.",
    )
    # Re-submitting with the same key returns the original result unchanged.
    idempotency_key: Optional[str] = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _require_content(self) -> "NewMemoryRequest":
        if not (self.text and self.text.strip()) and not (
            self.entity and self.attribute and self.value
        ):
            raise ValueError(
                "Provide either `text`, or all of `entity`, `attribute` and `value`."
            )
        return self


# --------------------------------------------------------------------------- #
# Persisted memory
# --------------------------------------------------------------------------- #
class Memory(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    id: str
    user_id: str
    entity: str
    entity_id: str
    attribute: str
    value: str
    context: Optional[str] = None
    category: MemoryCategory = MemoryCategory.FACT
    status: MemoryStatus = MemoryStatus.ACTIVE
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED

    confidence: float = Field(0.7, ge=0.0, le=1.0)

    valid_from: Optional[datetime] = None
    valid_until: Optional[datetime] = None
    recorded_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    source_name: str = "unknown"
    source_type: str = SourceType.UNKNOWN.value
    source_url: Optional[str] = None
    source_reliability: float = Field(0.5, ge=0.0, le=1.0)
    evidence: Optional[str] = None

    revision: int = 1
    supersedes_id: Optional[str] = None
    superseded_by_id: Optional[str] = None
    derived_from_id: Optional[str] = None
    text: str = ""
    embedding_text: str = ""
    idempotency_key: Optional[str] = None
    is_transition: bool = False
    is_correction: bool = False
    last_decision: Optional[str] = None
    last_explanation: Optional[str] = None

    @property
    def is_current(self) -> bool:
        return self.status == MemoryStatus.ACTIVE.value


# --------------------------------------------------------------------------- #
# Conflicts
# --------------------------------------------------------------------------- #
class ConflictSignal(BaseModel):
    conflict_type: ConflictType
    severity: float = Field(0.5, ge=0.0, le=1.0)
    detail: str = ""
    deterministic: bool = True


class Conflict(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    id: str
    user_id: str
    new_memory_id: Optional[str] = None
    existing_memory_id: Optional[str] = None
    new_value: str = ""
    existing_value: str = ""
    entity: str = ""
    attribute: str = ""
    conflict_types: list[ConflictType] = Field(default_factory=list)
    signals: list[ConflictSignal] = Field(default_factory=list)
    similarity: float = 0.0
    explanation: str = ""
    decision: Optional[ResolutionDecision] = None
    decision_explanation: Optional[str] = None
    new_reliability: float = 0.5
    existing_reliability: float = 0.5
    review_status: ReviewStatus = ReviewStatus.OPEN
    created_at: datetime = Field(default_factory=utcnow)
    resolved_at: Optional[datetime] = None
    resolved_by: Optional[str] = None


class ConflictResolutionRequest(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    decision: ResolutionDecision
    resolved_by: str = "human"
    note: Optional[str] = Field(default=None, max_length=2000)


# --------------------------------------------------------------------------- #
# API envelopes
# --------------------------------------------------------------------------- #
class MemoryIngestionResult(BaseModel):
    """Full audit trail of one ingestion - what was decided and why."""

    model_config = ConfigDict(use_enum_values=True)

    request_id: str
    idempotent_replay: bool = False
    decision: ResolutionDecision
    explanation: str
    memory: Optional[Memory] = None
    affected_memory_ids: list[str] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)
    extracted: Optional[ExtractedMemory] = None
    validation: Optional[dict[str, Any]] = None
    retrieval_summary: dict[str, Any] = Field(default_factory=dict)
    stages: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class SearchRequest(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    query: str = Field(..., min_length=1, max_length=2000)
    entity: Optional[str] = None
    attribute: Optional[str] = None
    context: Optional[str] = None
    category: Optional[MemoryCategory] = None
    # Ask about a point in valid-time, e.g. "what was it on 2025-11-10?"
    as_of: Optional[datetime] = None
    include_historical: bool = False
    top_k: int = Field(10, ge=1, le=50)
    user_id: str = "default"


class RetrievedMemory(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    memory: Memory
    score: float
    reason: str
    temporal_state: str = "current"
    # How many identical copies of this fact existed and were grouped together.
    duplicate_count: int = 1


class AnswerStatus(str, Enum):
    """How much the reader can trust the composed answer."""

    CONFIRMED = "confirmed"
    PENDING_VERIFICATION = "pending_verification"
    CONFLICTING = "conflicting"
    HISTORICAL = "historical"
    NO_EVIDENCE = "no_evidence"


class EvidenceGroup(BaseModel):
    """One distinct fact plus every piece of evidence supporting it."""

    entity: str
    attribute: str
    value: str
    context: Optional[str] = None
    status: str
    temporal_state: str = "current"
    last_decision: Optional[str] = None
    score: float = 0.0
    sources: list[str] = Field(default_factory=list)
    best_reliability: float = 0.0
    record_count: int = 1
    duplicate_records: int = 0
    memory_ids: list[str] = Field(default_factory=list)
    primary_memory_id: Optional[str] = None


class SearchResponse(BaseModel):
    query: str
    as_of: Optional[datetime] = None
    results: list[RetrievedMemory] = Field(default_factory=list)
    answer: Optional[str] = None
    uncertainty: Optional[str] = None
    used_llm: bool = False
    total_candidates: int = 0
    # Structured answer metadata so the UI can label certainty instead of
    # making the reader infer it from prose.
    answer_status: AnswerStatus = AnswerStatus.NO_EVIDENCE
    answer_value: Optional[str] = None
    answer_entity: Optional[str] = None
    answer_attribute: Optional[str] = None
    evidence: list[EvidenceGroup] = Field(default_factory=list)
    has_open_conflict: bool = False
    open_conflict_ids: list[str] = Field(default_factory=list)


class Page(BaseModel):
    items: list[Any] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // max(1, self.page_size)))


class GraphNode(BaseModel):
    id: str
    label: str
    type: str
    properties: dict[str, Any] = Field(default_factory=dict)


class GraphEdge(BaseModel):
    id: str
    source: str
    target: str
    type: str
    properties: dict[str, Any] = Field(default_factory=dict)


class GraphResponse(BaseModel):
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: str
    version: str
    environment: str
    llm_provider: str
    embedding_provider: str
    checks: dict[str, dict[str, Any]] = Field(default_factory=dict)
