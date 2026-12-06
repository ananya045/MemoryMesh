"""Conflict Resolution Engine.

Produces one of REPLACE / MODIFY / COEXIST / REJECT / PENDING_REVIEW, always
with an explanation. Guardrails:

* decisions are never based on LLM confidence alone;
* a low-trust claim can never overwrite a trusted memory;
* equally credible competing claims are preserved as PENDING_REVIEW rather than
  being forced into a winner;
* history is never destroyed - REPLACE marks rows historical/superseded.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from uuid import uuid4

from app.config import settings
from app.logging_conf import get_logger
from app.schemas.memory import (
    Conflict,
    ConflictSignal,
    ConflictType,
    ExtractedMemory,
    Memory,
    MemoryStatus,
    ResolutionDecision,
    ReviewStatus,
    VerificationStatus,
    utcnow,
)
from app.services.conflict_detection import ConflictAnalysis, is_trusted
from app.services.provenance import compare_credibility

logger = get_logger(__name__)

# How a detected contradiction maps onto a decision.
KIND_TO_DECISION: dict[str, ResolutionDecision] = {
    "version change": ResolutionDecision.REPLACE,
    "boolean flip": ResolutionDecision.REPLACE,
    "different values": ResolutionDecision.REPLACE,
    "numeric change": ResolutionDecision.MODIFY,
    "partial correction": ResolutionDecision.MODIFY,
}


@dataclass
class Resolution:
    decision: ResolutionDecision
    explanation: str
    rationale: list[str] = field(default_factory=list)
    target_memory: Optional[Memory] = None
    conflict: Optional[Conflict] = None
    store_new: bool = True
    supersede_ids: list[str] = field(default_factory=list)
    modify_target_id: Optional[str] = None
    rejected: bool = False
    duplicate: bool = False
    new_status: str = MemoryStatus.ACTIVE.value
    new_valid_until: Optional[datetime] = None
    llm_suggestion: Optional[str] = None

    def as_dict(self) -> dict:
        return {
            "decision": self.decision.value,
            "explanation": self.explanation,
            "rationale": self.rationale,
            "store_new": self.store_new,
            "supersede_ids": self.supersede_ids,
            "modify_target_id": self.modify_target_id,
            "target_memory_id": self.target_memory.id if self.target_memory else None,
            "duplicate": self.duplicate,
            "new_status": self.new_status,
            "llm_suggestion": self.llm_suggestion,
        }


def resolve(
    new: ExtractedMemory,
    analyses: list[ConflictAnalysis],
    user_id: str,
    use_llm: bool = True,
    exact_duplicate: Optional[Memory] = None,
) -> Resolution:
    """Choose a decision from every conflict analysis gathered for a claim.

    `exact_duplicate` is a live memory already carrying this exact
    entity/attribute/value/context, supplied by the caller from the canonical
    records. It short-circuits everything else: restating a fact that is
    already recorded must never create a second row, even when other
    (typically historical) memories in the same slot do contradict it.
    """
    if exact_duplicate is not None:
        return Resolution(
            decision=ResolutionDecision.COEXIST,
            explanation=(
                f"Duplicate of existing memory {exact_duplicate.id}: "
                f"'{exact_duplicate.entity} {exact_duplicate.attribute}' already "
                f"records '{exact_duplicate.value}'"
                + (f" in context {exact_duplicate.context}"
                   if exact_duplicate.context else "")
                + ". Nothing new was stored; the existing memory remains authoritative."
            ),
            rationale=[
                "exact duplicate of a live memory",
                f"source {new.source.source_name}",
            ],
            target_memory=exact_duplicate,
            store_new=False,
            duplicate=True,
        )

    if not analyses:
        return Resolution(
            decision=ResolutionDecision.COEXIST,
            explanation=(
                "No conflicting memory exists for this entity and attribute; the claim "
                "is stored as a new active memory."
            ),
            rationale=["no candidates retrieved"],
        )

    # Rank: strongest conflict first.
    ranked = sorted(
        analyses,
        key=lambda a: (a.same_attribute, a.same_entity, a.severity, a.similarity),
        reverse=True,
    )
    primary = ranked[0]
    contradictions = [a for a in ranked if a.has_real_conflict]

    # ---------------------------------------------------------------- duplicates
    # A restatement of a value that is still live in the slot is a duplicate even
    # when other candidates (usually the historical value it replaced) disagree.
    # Requiring *every* analysis to be a duplicate used to let a second identical
    # row through whenever any historical memory shared the slot.
    live_duplicates = [
        a for a in ranked
        if a.is_duplicate
        and a.existing.status in (MemoryStatus.ACTIVE.value,
                                  MemoryStatus.PENDING_REVIEW.value)
    ]
    if live_duplicates or all(a.is_duplicate for a in ranked):
        dup = live_duplicates[0] if live_duplicates else ranked[0]
        return Resolution(
            decision=ResolutionDecision.COEXIST,
            explanation=(
                f"Duplicate of existing memory {dup.existing.id}: the same value is "
                "already recorded for this entity, attribute and context. Nothing new "
                "was stored; the existing memory remains authoritative."
            ),
            rationale=["duplicate detected", f"similarity {dup.similarity:.2f}"],
            target_memory=dup.existing,
            store_new=False,
            duplicate=True,
        )

    # ------------------------------------------------- no genuine contradiction
    if not contradictions:
        contextual = [a for a in ranked if ConflictType.CONTEXTUAL_DIFFERENCE in a.conflict_types]
        if contextual:
            a = contextual[0]
            return Resolution(
                decision=ResolutionDecision.COEXIST,
                explanation=(
                    f"Coexistence: '{new.entity} {new.attribute}' = '{new.value}' "
                    f"(context: {new.context or 'unspecified'}) does not contradict "
                    f"'{a.existing.value}' (context: {a.existing.context or 'unspecified'}) "
                    "because the two apply to different contexts. Both memories remain active."
                ),
                rationale=["contextual difference", "no direct contradiction"],
                target_memory=a.existing,
            )
        uncertain = [a for a in ranked if ConflictType.UNCERTAIN in a.conflict_types]
        if uncertain:
            return _pending(new, uncertain[0], user_id,
                            "The claim is uncertain (low confidence or low-trust source) "
                            "and overlaps an existing memory, so it is held for review "
                            "rather than applied.")
        return Resolution(
            decision=ResolutionDecision.COEXIST,
            explanation=(
                "Related memories were found but none contradict this claim; it is "
                "stored as an additional active memory."
            ),
            rationale=["related but non-conflicting memories"],
            target_memory=ranked[0].existing,
        )

    # --------------------------------------------------------- genuine conflict
    a = contradictions[0]
    new_cred = a.new_provenance.credibility
    old_cred = a.existing_provenance.credibility
    rationale: list[str] = [
        f"conflict types: {', '.join(t.value for t in a.conflict_types)}",
        f"credibility new={new_cred:.2f} existing={old_cred:.2f}",
    ]

    # (1) REJECT - unreliable new information must never overwrite trusted memory.
    if a.new_provenance.low_trust:
        return _reject(
            new, a, user_id,
            "Rejected: the new claim comes from an unreliable or unattributed source "
            f"(credibility {new_cred:.2f}) and cannot overwrite the trusted memory "
            f"'{a.existing.entity} {a.existing.attribute}' = '{a.existing.value}' "
            f"(credibility {old_cred:.2f}). The claim is kept in the audit record.",
            rationale + ["new claim below trust floor"],
        )

    existing_trusted = is_trusted(a.existing)
    winner, why = compare_credibility(new_cred, old_cred)

    if winner == "existing" and existing_trusted:
        return _reject(
            new, a, user_id,
            f"Rejected: {why} The existing memory is verified/high-trust, so the "
            "unsupported new claim was not allowed to overwrite it.",
            rationale + ["existing memory is trusted"],
        )

    # (2) The statement itself declares what should happen to the old value.
    #     "migrated to X" supersedes; "corrected ... is Y" modifies. Provenance
    #     has already cleared the trust floor above, so this is safe.
    if new.is_transition:
        return _replace(
            new, a, user_id,
            f"Replacement: the statement explicitly reports a state change, so "
            f"'{a.existing.value}' becomes historical and '{new.value}' becomes the "
            "active value, linked by SUPERSEDED_BY. " + why,
            rationale + ["explicit transition cue", "previous value retained as history"],
        )
    if new.is_correction:
        return Resolution(
            decision=ResolutionDecision.MODIFY,
            explanation=(
                f"Modification: the statement explicitly corrects the record, so "
                f"'{a.existing.value}' is corrected to '{new.value}'. The memory keeps "
                "its identity and its revision history is preserved."
            ),
            rationale=rationale + ["explicit correction cue", "revision history preserved"],
            target_memory=a.existing,
            store_new=False,
            modify_target_id=a.existing.id,
            conflict=_build_conflict(
                new, a, user_id, ResolutionDecision.MODIFY,
                f"Corrected '{a.existing.value}' to '{new.value}' (explicit correction).",
            ),
        )

    # (3) PENDING_REVIEW - equally credible, no defensible winner.
    if winner == "tie":
        temporal = getattr(a.temporal, "relationship", None)
        if temporal == "supersedes_by_time":
            # Time ordering settles it even when credibility is equal.
            return _replace(new, a, user_id,
                            "Replacement: the new claim's validity window starts after "
                            "the existing claim's window closed, so it supersedes it "
                            f"regardless of equal credibility. {why}",
                            rationale + ["temporal ordering broke the tie"])
        return _pending(new, a, user_id,
                        f"Pending review: {why} Both claims are preserved - "
                        f"'{a.existing.value}' remains active and '{new.value}' is held "
                        "for human verification.",
                        rationale + ["credibility tie below margin"])

    # (3) Temporal supersession always wins over a mere credibility edge.
    if getattr(a.temporal, "relationship", None) == "supersedes_by_time":
        return _replace(new, a, user_id,
                        f"Replacement: {a.temporal.explanation} The previous value "
                        f"'{a.existing.value}' becomes historical.",
                        rationale + ["supersedes_by_time"])

    # (4) REPLACE vs MODIFY from the shape of the contradiction.
    if winner == "new":
        kind = _kind_of(a)
        decision = KIND_TO_DECISION.get(kind, ResolutionDecision.REPLACE)
        if decision is ResolutionDecision.MODIFY:
            return Resolution(
                decision=ResolutionDecision.MODIFY,
                explanation=(
                    f"Modification: '{a.existing.value}' is corrected to '{new.value}' "
                    f"({kind}). The existing memory keeps its identity and its revision "
                    "history is preserved."
                ),
                rationale=rationale + [f"contradiction kind: {kind}"],
                target_memory=a.existing,
                store_new=False,
                modify_target_id=a.existing.id,
                conflict=_build_conflict(
                    new, a, user_id, ResolutionDecision.MODIFY,
                    f"Corrected '{a.existing.value}' to '{new.value}' ({kind}).",
                ),
            )
        supersede = [x.existing.id for x in contradictions if x.same_attribute]
        return Resolution(
            decision=ResolutionDecision.REPLACE,
            explanation=(
                f"Replacement: '{new.value}' supersedes '{a.existing.value}' for "
                f"{a.existing.entity} / {a.existing.attribute} ({kind}; {why}). The "
                "previous memory is retained as historical and linked with SUPERSEDED_BY."
            ),
            rationale=rationale + [f"contradiction kind: {kind}"],
            target_memory=a.existing,
            supersede_ids=supersede or [a.existing.id],
            conflict=_build_conflict(new, a, user_id, ResolutionDecision.REPLACE,
                                     f"'{new.value}' supersedes '{a.existing.value}'."),
        )

    # (5) Existing is more credible but not formally trusted -> keep both, review.
    return _pending(
        new, a, user_id,
        f"Pending review: {why} The existing memory is better supported but not "
        "formally verified, so both claims are preserved for human judgement.",
        rationale + ["existing more credible, not verified"],
    )


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _kind_of(a: ConflictAnalysis) -> str:
    return a.contradiction_kind or "different values"


def _reject(new: ExtractedMemory, a: ConflictAnalysis, user_id: str,
            explanation: str, rationale: list[str]) -> Resolution:
    return Resolution(
        decision=ResolutionDecision.REJECT,
        explanation=explanation,
        rationale=rationale,
        target_memory=a.existing,
        store_new=False,
        rejected=True,
        conflict=_build_conflict(new, a, user_id, ResolutionDecision.REJECT, explanation),
    )


def _replace(new: ExtractedMemory, a: ConflictAnalysis, user_id: str,
             explanation: str, rationale: list[str]) -> Resolution:
    return Resolution(
        decision=ResolutionDecision.REPLACE,
        explanation=explanation,
        rationale=rationale,
        target_memory=a.existing,
        supersede_ids=[a.existing.id],
        conflict=_build_conflict(new, a, user_id, ResolutionDecision.REPLACE, explanation),
    )


def _pending(new: ExtractedMemory, a: ConflictAnalysis, user_id: str,
             explanation: str, rationale: list[str] | None = None) -> Resolution:
    return Resolution(
        decision=ResolutionDecision.PENDING_REVIEW,
        explanation=explanation,
        rationale=rationale or [f"conflict types: {', '.join(t.value for t in a.conflict_types)}"],
        target_memory=a.existing,
        new_status=MemoryStatus.PENDING_REVIEW.value,
        conflict=_build_conflict(
            new, a, user_id, ResolutionDecision.PENDING_REVIEW, explanation
        ),
    )


def _build_conflict(new: ExtractedMemory, a: ConflictAnalysis, user_id: str,
                    decision: ResolutionDecision, explanation: str) -> Conflict:
    return Conflict(
        id=f"cfl_{uuid4().hex[:16]}",
        user_id=user_id,
        existing_memory_id=a.existing.id,
        new_value=new.value,
        existing_value=a.existing.value,
        entity=new.entity,
        attribute=new.attribute,
        conflict_types=a.conflict_types,
        signals=a.signals,
        similarity=round(a.similarity, 4),
        explanation=a.explanation(),
        decision=decision,
        decision_explanation=explanation,
        new_reliability=round(a.new_provenance.credibility, 3),
        existing_reliability=round(a.existing_provenance.credibility, 3),
        review_status=(
            ReviewStatus.OPEN
            if decision is ResolutionDecision.PENDING_REVIEW
            else ReviewStatus.APPROVED
        ),
        resolved_at=None if decision is ResolutionDecision.PENDING_REVIEW else utcnow(),
        resolved_by=None if decision is ResolutionDecision.PENDING_REVIEW else "system",
    )


def apply_human_resolution(
    conflict: Conflict, decision: ResolutionDecision, note: str | None, actor: str
) -> dict:
    """Describe the mutations a human decision requires (applied by the workflow)."""
    return {
        "conflict_id": conflict.id,
        "decision": decision.value,
        "note": note,
        "actor": actor,
        "existing_memory_id": conflict.existing_memory_id,
        "new_value": conflict.new_value,
    }
