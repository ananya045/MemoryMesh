"""Provenance and Confidence Engine.

Credibility is derived from *provenance*, never from an LLM's self-reported
confidence. Multiple sources may support or contradict the same memory; the
aggregate score reflects that evidence.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.config import settings
from app.schemas.memory import Memory, SourceInfo, SourceType, VerificationStatus

# Base trust by how the claim arrived.
SOURCE_TYPE_WEIGHT: dict[str, float] = {
    SourceType.DOCUMENTATION.value: 0.95,
    SourceType.MONITORING.value: 0.90,
    SourceType.TICKET.value: 0.75,
    SourceType.API.value: 0.70,
    SourceType.USER.value: 0.60,
    SourceType.LLM.value: 0.30,
    SourceType.UNKNOWN.value: 0.20,
}

# How much the caller's own reliability rating counts.
DECLARED_WEIGHT = 0.35
TYPE_WEIGHT = 0.40
VERIFICATION_WEIGHT = 0.25


@dataclass
class ProvenanceScore:
    credibility: float
    components: dict[str, float]
    reasons: list[str]
    verified: bool
    low_trust: bool

    def as_dict(self) -> dict:
        return {
            "credibility": round(self.credibility, 3),
            "components": {k: round(v, 3) for k, v in self.components.items()},
            "reasons": self.reasons,
            "verified": self.verified,
            "low_trust": self.low_trust,
        }


def score_source(source: SourceInfo, confidence: float = 0.7) -> ProvenanceScore:
    reasons: list[str] = []
    stype = source.source_type if isinstance(source.source_type, str) else source.source_type.value
    base = SOURCE_TYPE_WEIGHT.get(stype, 0.35)

    declared = max(0.0, min(1.0, source.reliability))
    verified_bonus = 1.0 if (source.verified and stype != SourceType.LLM.value) else 0.0

    credibility = (
        TYPE_WEIGHT * base
        + DECLARED_WEIGHT * declared
        + VERIFICATION_WEIGHT * verified_bonus
    )

    if source.evidence:
        credibility += 0.05
        reasons.append("Supporting evidence supplied (+0.05).")
    if source.source_url:
        credibility += 0.03
        reasons.append("Citable source URL supplied (+0.03).")
    if stype == SourceType.LLM.value:
        credibility = min(credibility, 0.45)
        reasons.append("LLM-generated claims are capped at 0.45 credibility.")
    if source.source_name in ("", "unknown", "anonymous"):
        credibility = min(credibility, settings.min_source_reliability)
        reasons.append("Unattributed source: credibility capped.")
    if not source.evidence and verified_bonus == 0 and stype == SourceType.USER.value:
        reasons.append("User assertion without evidence: treated as unverified.")

    # Self-reported confidence has only a small, bounded influence.
    credibility += 0.05 * (max(0.0, min(1.0, confidence)) - 0.5)

    credibility = max(0.0, min(1.0, credibility))
    return ProvenanceScore(
        credibility=credibility,
        components={
            "source_type": base,
            "declared_reliability": declared,
            "verified": verified_bonus,
            "confidence_adj": 0.05 * (confidence - 0.5),
        },
        reasons=reasons,
        verified=bool(verified_bonus),
        low_trust=credibility < settings.min_source_reliability,
    )


def aggregate(memory: Memory, supporters: list[Memory] | None = None,
              contradictors: list[Memory] | None = None) -> ProvenanceScore:
    """Credibility of a memory given corroborating / contradicting memories."""
    base = score_source(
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
    score = base.credibility
    reasons = list(base.reasons)
    supporters = supporters or []
    contradictors = contradictors or []

    # Corroboration from *independent* sources only.
    distinct = {s.source_name.lower() for s in supporters if s.source_name != memory.source_name}
    if distinct:
        score += min(0.15, 0.05 * len(distinct))
        reasons.append(f"Corroborated by {len(distinct)} independent source(s).")
    if contradictors:
        penalty = min(0.25, 0.10 * len(contradictors))
        score -= penalty
        reasons.append(
            f"{len(contradictors)} contradicting claim(s) reduce credibility by {penalty:.2f}."
        )
    if memory.status in ("historical", "superseded"):
        reasons.append("Memory is historical; it is retained but not authoritative.")
    return ProvenanceScore(
        credibility=max(0.0, min(1.0, score)),
        components=base.components,
        reasons=reasons,
        verified=base.verified,
        low_trust=score < settings.min_source_reliability,
    )


def verification_status_for(source: SourceInfo, credibility: float) -> str:
    if source.verified and credibility >= 0.7:
        return VerificationStatus.VERIFIED.value
    if credibility < settings.min_source_reliability:
        return VerificationStatus.DISPUTED.value
    return VerificationStatus.UNVERIFIED.value


def compare_credibility(new_score: float, existing_score: float) -> tuple[str, str]:
    """Return (winner, explanation). 'tie' means no defensible winner."""
    gap = new_score - existing_score
    if abs(gap) < settings.credibility_tie_margin:
        return (
            "tie",
            f"Credibility gap {abs(gap):.2f} is below the tie margin "
            f"({settings.credibility_tie_margin:.2f}); neither claim can be declared "
            "authoritative without human review.",
        )
    if gap > 0:
        return (
            "new",
            f"New claim is more credible ({new_score:.2f} vs {existing_score:.2f}) "
            "based on source type, verification and evidence.",
        )
    return (
        "existing",
        f"Existing memory is more credible ({existing_score:.2f} vs {new_score:.2f}) "
        "based on source type, verification and evidence.",
    )
