"""AI Memory Chat: context-aware question answering over stored memories.

Answers are grounded strictly in retrieved memories. Current vs historical facts
are distinguished, sources are always shown, and uncertainty is stated explicitly
rather than hidden.

Two rules drive the composition:

* one distinct fact is stated once, no matter how many records repeat it;
* a claim awaiting human review is never presented as a confirmed fact.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app.logging_conf import get_logger
from app.repositories.memory_repository import conflict_repo, memory_repo
from app.schemas.memory import (
    AnswerStatus,
    EvidenceGroup,
    RetrievedMemory,
    SearchRequest,
    SearchResponse,
)
from app.services.retrieval import _norm, fact_key, retrieve
from app.services.temporal import CURRENT

logger = get_logger(__name__)

_AS_OF = re.compile(
    r"\b(?:on|as of|in|during|at)\s+"
    r"(?P<date>\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}"
    r"|(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4})\b",
    re.I,
)
_DATE_PATTERNS = [
    ("%Y-%m-%d", r"\b(\d{4}-\d{2}-\d{2})\b"),
    ("%d %B %Y", r"\b(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|"
                  r"September|October|November|December)\s+\d{4})\b"),
    ("%B %d, %Y", r"\b((?:January|February|March|April|May|June|July|August|September|"
                  r"October|November|December)\s+\d{1,2},?\s+\d{4})\b"),
]
_HISTORY_HINT = re.compile(
    r"\b(previously|earlier|before|used to|history|historical|at the time|back in|"
    r"what was|who was|last month|last week|last year)\b",
    re.I,
)
_CURRENT_HINT = re.compile(r"\b(current|currently|now|today|latest|present)\b", re.I)
_ENTITY = re.compile(r"\b([A-Z][A-Za-z0-9]*(?:\s+[A-Z][A-Za-z0-9]*){0,3})\b")

# Statuses that must never be described as settled fact.
_UNSETTLED = {"pending_review", "disputed"}


def _parse_as_of(question: str) -> tuple[datetime | None, bool]:
    """Return (as_of_instant, explicit_history_request)."""
    m = _AS_OF.search(question or "")
    as_of = None
    if m:
        raw = m.group("date")
        for fmt, pat in _DATE_PATTERNS:
            mm = re.search(pat, raw, re.I)
            if not mm:
                continue
            try:
                as_of = datetime.strptime(mm.group(1), fmt).replace(
                    hour=23, minute=59, second=59, tzinfo=timezone.utc
                )
                break
            except ValueError:
                continue
    history = bool(_HISTORY_HINT.search(question or "")) or as_of is not None
    return as_of, history


def _guess_entity(question: str, user_id: str) -> str | None:
    """Pick the most likely entity name mentioned in the question."""
    stop = {
        "What", "Which", "Who", "When", "Where", "Why", "How", "Is", "Are", "Was",
        "Were", "Does", "Do", "Did", "The", "A", "An", "Tell", "Me", "Please",
        "Currently", "Now", "Previously", "MemoryMesh",
    }
    candidates = [
        c.strip()
        for c in _ENTITY.findall(question or "")
        if c.strip() not in stop and len(c.strip()) > 1
    ]
    known = {e.lower(): e for e in memory_repo.distinct_entities(user_id)}
    # Prefer a known entity mentioned in the question, longest match first.
    for c in sorted(candidates, key=len, reverse=True):
        if c.lower() in known:
            return known[c.lower()]
    for c in sorted(candidates, key=len, reverse=True):
        for k, orig in known.items():
            if k in c.lower() or c.lower() in k:
                return orig
    # Prefer the longest multi-word candidate (e.g. "Server A" over "Server").
    return max(candidates, key=len) if candidates else None


def answer_question(question: str, user_id: str, top_k: int = 8) -> SearchResponse:
    as_of, history = _parse_as_of(question)
    entity = _guess_entity(question, user_id)

    req = SearchRequest(
        query=question,
        entity=None,
        as_of=as_of,
        include_historical=history or as_of is not None,
        top_k=top_k,
        user_id=user_id,
    )
    results, total = retrieve(req)

    # Retry with the guessed entity if the plain query found nothing useful.
    if (not results or results[0].score < 0.25) and entity:
        req.entity = entity
        results, total = retrieve(req)

    if not results:
        # Last resort: include history so "what was X before" still answers.
        req.include_historical = True
        req.entity = entity
        results, total = retrieve(req)

    current = [r for r in results if r.temporal_state == CURRENT]
    historical = [r for r in results if r.temporal_state != CURRENT]

    evidence = group_evidence(results)
    conflicts = _open_conflicts(user_id, evidence)
    answer, uncertainty, status = _compose(
        current, historical, as_of, evidence, bool(conflicts)
    )

    head = evidence[0] if evidence else None
    return SearchResponse(
        query=question,
        as_of=as_of,
        results=results,
        answer=answer,
        uncertainty=uncertainty,
        used_llm=False,
        total_candidates=total,
        answer_status=status,
        answer_value=head.value if head else None,
        answer_entity=head.entity if head else None,
        answer_attribute=head.attribute if head else None,
        evidence=evidence,
        has_open_conflict=bool(conflicts),
        open_conflict_ids=conflicts,
    )


def fact_key_of(g: EvidenceGroup) -> tuple:
    """Fact identity of an evidence group, matching retrieval's dedup key."""
    return _norm(g.entity), _norm(g.attribute), _norm(g.value), _norm(g.context)


def group_evidence(results: list[RetrievedMemory]) -> list[EvidenceGroup]:
    """Collapse repeated records of the same fact into one evidence entry.

    Independent sources stay listed separately (they are genuinely different
    evidence); identical duplicates are counted, not repeated.
    """
    groups: dict[tuple, EvidenceGroup] = {}
    order: list[tuple] = []
    for r in results:
        m = r.memory
        k = fact_key(m)
        g = groups.get(k)
        if g is None:
            groups[k] = EvidenceGroup(
                entity=m.entity,
                attribute=m.attribute,
                value=m.value,
                context=m.context,
                status=m.status,
                temporal_state=r.temporal_state,
                last_decision=m.last_decision,
                score=r.score,
                sources=[m.source_name] if m.source_name else [],
                best_reliability=m.source_reliability,
                record_count=1,
                duplicate_records=max(0, r.duplicate_count - 1),
                memory_ids=[m.id],
                primary_memory_id=m.id,
            )
            order.append(k)
            continue
        g.record_count += 1
        g.duplicate_records += max(0, r.duplicate_count - 1)
        g.score = max(g.score, r.score)
        g.best_reliability = max(g.best_reliability, m.source_reliability)
        if m.source_name and m.source_name not in g.sources:
            g.sources.append(m.source_name)
        g.memory_ids.append(m.id)
        # Prefer an active record as the canonical one to link to.
        if m.status == "active" and g.status != "active":
            g.status = m.status
            g.primary_memory_id = m.id
            g.last_decision = m.last_decision
    return [groups[k] for k in order]


def _open_conflicts(user_id: str, evidence: list[EvidenceGroup]) -> list[str]:
    """Conflict ids relevant to the evidence being shown, for deep links."""
    if not evidence:
        return []
    wanted = {(g.entity.lower(), g.attribute.lower()) for g in evidence}
    ids: list[str] = []
    try:
        conflicts, _ = conflict_repo.list(user_id, status="open", page=1, page_size=50)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Conflict lookup failed for chat: %s", exc)
        return []
    for c in conflicts:
        if (c.entity.lower(), c.attribute.lower()) in wanted:
            ids.append(c.id)
    return ids


def _compose(current: list[RetrievedMemory],
             historical: list[RetrievedMemory],
             as_of: datetime | None,
             evidence: list[EvidenceGroup],
             has_open_conflict: bool = False,
             ) -> tuple[str | None, str | None, AnswerStatus]:
    if not evidence:
        return None, (
            "I could not find any stored memory relevant to this question. Nothing "
            "has been assumed or invented."
        ), AnswerStatus.NO_EVIDENCE

    # Current facts lead unless the question explicitly asked about a past instant.
    ordered = [g for g in evidence if g.temporal_state == CURRENT] or evidence
    if as_of is not None:
        ordered = evidence
    head = ordered[0]

    lines: list[str] = [f"{head.entity} {head.attribute}: {head.value}"]
    if head.context:
        lines[0] += f" (context: {head.context})"
    lines[0] += _source_suffix(head)

    # Mention genuinely different values once each - never a repeat of the same one.
    for g in [x for x in ordered[1:] if fact_key_of(x) != fact_key_of(head)][:2]:
        seg = f"{g.entity} {g.attribute}: {g.value}"
        if g.context:
            seg += f" (context: {g.context})"
        if g.temporal_state != CURRENT:
            seg += " (historical)"
        seg += _source_suffix(g)
        lines.append(seg)

    answer = "\n".join(lines)
    status = _status_for(head, ordered, as_of, has_open_conflict)

    uncertainty_parts: list[str] = []
    if as_of:
        uncertainty_parts.append(
            f"Answered for the valid-time instant {as_of.date()}."
        )
    if status is AnswerStatus.PENDING_VERIFICATION:
        reason = (
            f"'{head.value}' is awaiting human verification"
            if (head.status or "").lower() in _UNSETTLED
            else f"an unresolved conflict still covers "
                 f"'{head.entity} / {head.attribute}'"
        )
        uncertainty_parts.append(
            f"{reason}, so '{head.value}' is reported as the latest retrieved value "
            "rather than a confirmed fact."
        )
    if status is AnswerStatus.CONFLICTING:
        values = ", ".join(sorted({g.value for g in ordered[:3]}))
        uncertainty_parts.append(
            f"Active memories disagree on this slot ({values}); the strongest-supported "
            "value is shown first."
        )
    if status is AnswerStatus.HISTORICAL:
        uncertainty_parts.append(
            "No currently active memory matched; the values shown are historical."
        )
    if head.duplicate_records:
        uncertainty_parts.append(
            f"{head.duplicate_records} duplicate record(s) of this fact were grouped "
            "into a single entry."
        )
    low = [g for g in ordered[:3] if g.best_reliability < 0.5]
    if low:
        uncertainty_parts.append(
            f"{len(low)} of these come from low-reliability sources and are unverified."
        )
    return answer, (" ".join(uncertainty_parts) or None), status


def _source_suffix(g: EvidenceGroup) -> str:
    src = ", ".join(g.sources[:2]) or "unknown source"
    extra = f" ({g.best_reliability:.2f}"
    if g.record_count > 1:
        extra += f", {g.record_count} records"
    extra += ")"
    return f" — source: {src}{extra}"


def _status_for(head: EvidenceGroup, ordered: list[EvidenceGroup],
                as_of: datetime | None,
                has_open_conflict: bool = False) -> AnswerStatus:
    """Label how much the answer can be trusted.

    A pending claim is never reported as confirmed, even when it is the
    top-scoring hit - and neither is a value whose slot still has an
    unresolved conflict waiting in the Conflict Center.
    """
    if (head.status or "").lower() in _UNSETTLED:
        return AnswerStatus.PENDING_VERIFICATION

    settled_current = [
        g for g in ordered
        if g.temporal_state == CURRENT
        and (g.status or "").lower() not in _UNSETTLED
    ]
    if len({g.value for g in settled_current}) > 1:
        return AnswerStatus.CONFLICTING
    # A single surviving value is still not settled while the Conflict Center
    # holds the slot open.
    if has_open_conflict:
        return AnswerStatus.PENDING_VERIFICATION

    if as_of is not None or all(g.temporal_state != CURRENT for g in ordered):
        return AnswerStatus.HISTORICAL

    if (head.status or "").lower() == "active":
        return AnswerStatus.CONFIRMED
    return AnswerStatus.HISTORICAL
