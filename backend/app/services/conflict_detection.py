"""Conflict Detection Engine.

Deterministic rules produce the primary signals; an LLM adds semantic
interpretation on top when available. Detection never concludes that a memory
is *false* merely because it differs - it classifies the kind of difference.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.config import settings
from app.logging_conf import get_logger
from app.schemas.memory import (
    ConflictSignal,
    ConflictType,
    ExtractedMemory,
    Memory,
    SourceType,
    VerificationStatus,
)
from app.services.provenance import ProvenanceScore, score_source
from app.services.temporal import compare, overlaps

logger = get_logger(__name__)

_NUMERIC = re.compile(r"-?\d+(?:[.,]\d+)*(?:%|GB|MB|TB|ms|s|v\d+)?", re.I)
_VERSION = re.compile(r"\b\d+(?:\.\d+)+\b")
_NEGATIONS = {"none", "no", "disabled", "off", "false", "never", "not"}
_AFFIRMATIONS = {"all", "yes", "enabled", "on", "true", "always"}


def _norm(v: str) -> str:
    return re.sub(r"[^a-z0-9.]", "", (v or "").lower())


def _norm_ctx(v: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (v or "").lower())


@dataclass
class ConflictAnalysis:
    """Everything the resolver needs to make a defensible decision."""

    existing: Memory
    similarity: float
    same_entity: bool
    same_attribute: bool
    same_context: bool
    value_equal: bool
    contradiction_kind: str = ""
    signals: list[ConflictSignal] = field(default_factory=list)
    temporal: object | None = None
    new_provenance: ProvenanceScore | None = None
    existing_provenance: ProvenanceScore | None = None
    llm_explanation: str = ""

    @property
    def conflict_types(self) -> list[ConflictType]:
        seen: list[ConflictType] = []
        for s in self.signals:
            if s.conflict_type not in seen:
                seen.append(s.conflict_type)
        return seen

    @property
    def severity(self) -> float:
        if not self.signals:
            return 0.0
        return max(s.severity for s in self.signals)

    @property
    def is_duplicate(self) -> bool:
        return ConflictType.DUPLICATE in self.conflict_types

    @property
    def has_real_conflict(self) -> bool:
        real = {
            ConflictType.DIRECT_CONTRADICTION,
            ConflictType.OUTDATED_INFORMATION,
            ConflictType.TEMPORAL_CONFLICT,
            ConflictType.SOURCE_RELIABILITY,
        }
        return bool(real & set(self.conflict_types))

    def explanation(self) -> str:
        parts = [s.detail for s in self.signals if s.detail]
        if self.llm_explanation:
            parts.append(f"Semantic analysis: {self.llm_explanation}")
        return " ".join(dict.fromkeys(parts)) or "No conflict detected."


def detect(
    new: ExtractedMemory,
    existing: Memory,
    similarity: float,
    new_provenance: ProvenanceScore | None = None,
    use_llm: bool = True,
) -> ConflictAnalysis:
    """Analyse one new claim against one existing memory."""
    same_entity = _norm(new.entity) == _norm(existing.entity)
    same_attribute = _norm(new.attribute) == _norm(existing.attribute)
    same_context = _norm_ctx(new.context) == _norm_ctx(existing.context)
    value_equal = _norm(new.value) == _norm(existing.value)

    an = ConflictAnalysis(
        existing=existing,
        similarity=similarity,
        same_entity=same_entity,
        same_attribute=same_attribute,
        same_context=same_context,
        value_equal=value_equal,
        new_provenance=new_provenance or score_source(new.source, new.confidence),
        existing_provenance=_existing_provenance(existing),
    )

    # ---- duplicate -----------------------------------------------------
    if value_equal and same_attribute and same_context and similarity > 0.85:
        an.signals.append(
            ConflictSignal(
                conflict_type=ConflictType.DUPLICATE,
                severity=0.9,
                detail=(
                    f"Duplicate: '{existing.entity} {existing.attribute}' already "
                    f"records '{existing.value}'"
                    + (f" in context {existing.context}" if existing.context else "")
                    + "."
                ),
            )
        )
        return an

    if value_equal and same_attribute and same_context:
        an.signals.append(
            ConflictSignal(
                conflict_type=ConflictType.DUPLICATE,
                severity=0.7,
                detail="Identical value already recorded for this entity and attribute.",
            )
        )
        return an

    # ---- contextual difference (COEXIST candidate) ---------------------
    if same_entity and same_attribute and not same_context:
        an.signals.append(
            ConflictSignal(
                conflict_type=ConflictType.CONTEXTUAL_DIFFERENCE,
                severity=0.35,
                detail=(
                    f"Contextual difference: existing value applies to "
                    f"'{existing.context or 'no stated context'}' while the new claim "
                    f"applies to '{new.context or 'no stated context'}'. Both can be "
                    "valid simultaneously."
                ),
            )
        )

    # ---- direct contradiction ------------------------------------------
    if same_entity and same_attribute and same_context and not value_equal:
        kind = _contradiction_kind(new.value, existing.value)
        an.contradiction_kind = kind
        an.signals.append(
            ConflictSignal(
                conflict_type=ConflictType.DIRECT_CONTRADICTION,
                severity=0.95 if kind != "different" else 0.75,
                detail=(
                    f"Direct contradiction on {existing.entity} / {existing.attribute}: "
                    f"existing='{existing.value}' vs new='{new.value}' ({kind})."
                ),
            )
        )

    # ---- temporal -------------------------------------------------------
    verdict = compare(new, existing)
    an.temporal = verdict
    if verdict.relationship == "supersedes_by_time":
        an.signals.append(
            ConflictSignal(
                conflict_type=ConflictType.OUTDATED_INFORMATION,
                severity=0.85,
                detail=f"Outdated information: {verdict.explanation}",
            )
        )
    elif verdict.relationship == "disjoint_windows" and same_attribute:
        an.signals.append(
            ConflictSignal(
                conflict_type=ConflictType.CONTEXTUAL_DIFFERENCE,
                severity=0.3,
                detail=f"Temporal separation: {verdict.explanation}",
            )
        )
    elif verdict.relationship == "same_window" and an.has_real_conflict:
        an.signals.append(
            ConflictSignal(
                conflict_type=ConflictType.TEMPORAL_CONFLICT,
                severity=0.6,
                detail=(
                    "Both claims are valid over the same period, so they genuinely "
                    "compete for the same slot."
                ),
            )
        )

    # ---- source reliability --------------------------------------------
    # Only a genuine competitor for the same slot can raise this signal: two
    # claims that differ purely by context must not be ranked against each other.
    gap = an.new_provenance.credibility - an.existing_provenance.credibility
    competes = same_context and (
        same_attribute or similarity > settings.similarity_threshold
    )
    if abs(gap) >= 0.25 and competes:
        winner = "new" if gap > 0 else "existing"
        an.signals.append(
            ConflictSignal(
                conflict_type=ConflictType.SOURCE_RELIABILITY,
                severity=min(0.9, 0.4 + abs(gap)),
                detail=(
                    f"Source reliability difference: {winner} claim is better supported "
                    f"({an.new_provenance.credibility:.2f} vs "
                    f"{an.existing_provenance.credibility:.2f})."
                ),
            )
        )

    # ---- uncertainty ----------------------------------------------------
    if new.confidence < 0.5 or an.new_provenance.low_trust:
        an.signals.append(
            ConflictSignal(
                conflict_type=ConflictType.UNCERTAIN,
                severity=0.55,
                detail=(
                    "Uncertain information: low confidence and/or low-trust provenance "
                    f"({', '.join(an.new_provenance.reasons[:2]) or 'unverified'})."
                ),
            )
        )

    # ---- LLM semantic interpretation (advisory only) --------------------
    if use_llm and an.has_real_conflict:
        try:
            from app.services.llm import get_llm

            _signals, explanation = get_llm().classify_conflict(new, existing)
            if explanation:
                an.llm_explanation = explanation
            for s in _signals:
                if s.conflict_type not in an.conflict_types:
                    s.deterministic = False
                    an.signals.append(s)
        except Exception as exc:  # pragma: no cover - advisory path
            logger.debug("LLM conflict classification skipped: %s", exc)

    return an


def _contradiction_kind(new_value: str, old_value: str) -> str:
    """Classify how two values contradict, which drives REPLACE vs MODIFY."""
    nv, ov = _norm(new_value), _norm(old_value)
    new_nums, old_nums = _NUMERIC.findall(new_value), _NUMERIC.findall(old_value)
    new_ver = _VERSION.findall(new_value)
    old_ver = _VERSION.findall(old_value)

    if new_ver and old_ver and len(new_ver) == len(old_ver) == 1:
        return "version change"
    if new_nums and old_nums and len(new_nums) == len(old_nums):
        return "numeric change"
    if nv in _NEGATIONS and ov in _AFFIRMATIONS:
        return "boolean flip"
    if ov in _NEGATIONS and nv in _AFFIRMATIONS:
        return "boolean flip"
    if _token_overlap(new_value, old_value) > 0.5:
        return "partial correction"
    return "different values"


def _token_overlap(a: str, b: str) -> float:
    ta = {t for t in re.split(r"\W+", (a or "").lower()) if len(t) > 2}
    tb = {t for t in re.split(r"\W+", (b or "").lower()) if len(t) > 2}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _existing_provenance(memory: Memory) -> ProvenanceScore:
    from app.schemas.memory import SourceInfo

    return score_source(
        SourceInfo(
            source_name=memory.source_name,
            source_type=memory.source_type,
            source_url=memory.source_url,
            reliability=memory.source_reliability,
            verified=memory.verification_status == VerificationStatus.VERIFIED.value,
            evidence=memory.evidence,
        ),
        memory.confidence,
    )


def is_trusted(memory: Memory) -> bool:
    """A memory that must not be silently overwritten."""
    prov = _existing_provenance(memory)
    return prov.verified or prov.credibility >= 0.7
