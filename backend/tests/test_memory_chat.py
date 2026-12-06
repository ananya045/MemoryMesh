"""Regression tests for chat retrieval, deduplication and answer labelling.

Covers the four defects this change set addresses:
  * identical memories repeated in an answer,
  * a pending-review claim presented as a confirmed fact,
  * unrelated entities crowding out the fact actually asked about,
  * historical queries losing their historical framing.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.schemas.memory import (
    AnswerStatus,
    ExtractedMemory,
    Memory,
    RetrievedMemory,
    SourceInfo,
)
from app.repositories.memory_repository import entity_id_of
from app.services import chat as chat_mod
from app.services import retrieval as retrieval_mod
from app.services.conflict_detection import ConflictAnalysis, ConflictSignal
from app.services.conflict_resolution import resolve
from app.services.provenance import score_source
from app.services.retrieval import _drop_duplicate_facts, _norm, fact_key
from app.schemas.memory import ConflictType, MemoryStatus, ResolutionDecision


def _memory(
    memory_id: str,
    *,
    entity: str = "Server A",
    attribute: str = "python version",
    value: str = "Python 3.12",
    context: str | None = None,
    status: str = MemoryStatus.ACTIVE.value,
    source_name: str = "Deploy log",
    source_reliability: float = 0.9,
    recorded_at: datetime | None = None,
    last_decision: str | None = "REPLACE",
) -> Memory:
    return Memory(
        id=memory_id,
        user_id="user-1",
        entity=entity,
        entity_id=entity_id_of(entity),
        attribute=attribute,
        value=value,
        context=context,
        status=status,
        source_name=source_name,
        source_reliability=source_reliability,
        recorded_at=recorded_at or datetime.now(timezone.utc),
        last_decision=last_decision,
    )


def _hit(m: Memory, score: float = 0.8, state: str = "current",
         duplicate_count: int = 1) -> RetrievedMemory:
    return RetrievedMemory(
        memory=m, score=score, reason="test", temporal_state=state,
        duplicate_count=duplicate_count,
    )


# --------------------------------------------------------------------------- #
# 1. Duplicate memories
# --------------------------------------------------------------------------- #
def test_identical_memories_collapse_to_one_fact() -> None:
    """Two byte-identical rows are one fact, not two supporting records."""
    a = _memory("mem_a", source_name="Deploy log")
    b = _memory("mem_b", source_name="Deploy log")
    assert fact_key(a) == fact_key(b)

    kept = _drop_duplicate_facts([_hit(a, 0.8), _hit(b, 0.6)])

    assert [r.memory.id for r in kept] == ["mem_a"]
    assert kept[0].duplicate_count == 2
    assert "duplicate records grouped" in kept[0].reason


def test_independent_sources_are_not_deduplicated() -> None:
    """Same fact from two different sources is genuine corroboration and stays."""
    a = _memory("mem_a", source_name="Deploy log")
    b = _memory("mem_b", source_name="Official docs", source_reliability=0.95)

    kept = _drop_duplicate_facts([_hit(a, 0.8), _hit(b, 0.9)])

    assert {r.memory.id for r in kept} == {"mem_a", "mem_b"}


def test_evidence_groups_merge_duplicate_records() -> None:
    a = _memory("mem_a", source_name="Deploy log")
    b = _memory("mem_b", source_name="Deploy log")

    groups = chat_mod.group_evidence([_hit(a, 0.8, duplicate_count=2)])

    assert len(groups) == 1
    assert groups[0].value == "Python 3.12"
    assert groups[0].duplicate_records == 1
    assert groups[0].record_count == 1


def test_answer_states_a_repeated_fact_only_once() -> None:
    """The reported defect: 'Python 3.12' appeared three times in one answer."""
    dup_a = _memory("mem_a")
    dup_b = _memory("mem_b")
    dup_c = _memory("mem_c")

    results = [
        _hit(dup_a, 0.9), _hit(dup_b, 0.8), _hit(dup_c, 0.7),
    ]
    evidence = chat_mod.group_evidence(results)
    answer, _, _ = chat_mod._compose(
        results, [], None, evidence
    )

    assert answer is not None
    assert answer.count("Python 3.12") == 1


# --------------------------------------------------------------------------- #
# 2. Status-aware answers
# --------------------------------------------------------------------------- #
def test_pending_claim_is_never_reported_as_confirmed() -> None:
    pending = _memory("mem_p", status=MemoryStatus.PENDING_REVIEW.value,
                      source_name="Official docs", source_reliability=0.95)

    evidence = chat_mod.group_evidence([_hit(pending, 0.9)])
    _, _, status = chat_mod._compose([_hit(pending, 0.9)], [], None, evidence)

    assert status is AnswerStatus.PENDING_VERIFICATION


def test_active_and_pending_copies_of_one_fact_report_the_active_status() -> None:
    """The same fact can exist as active and pending_review; the canonical
    (active) record wins so the answer is not needlessly downgraded."""
    active = _memory("mem_active", status=MemoryStatus.ACTIVE.value)
    pending = _memory("mem_pending", status=MemoryStatus.PENDING_REVIEW.value)

    evidence = chat_mod.group_evidence([_hit(pending, 0.9), _hit(active, 0.8)])

    assert len(evidence) == 1
    assert evidence[0].status == MemoryStatus.ACTIVE.value
    assert evidence[0].primary_memory_id == "mem_active"


def test_active_value_with_an_unresolved_conflict_is_not_confirmed() -> None:
    """An active winner is still an overclaim while the Conflict Center has the
    same slot open - it must be reported as pending verification."""
    winner = _memory("mem_win", value="Python 3.12")

    results = [_hit(winner, 0.9)]
    evidence = chat_mod.group_evidence(results)
    _, uncertainty, status = chat_mod._compose(results, [], None, evidence, True)

    assert status is AnswerStatus.PENDING_VERIFICATION
    assert uncertainty and "conflict" in uncertainty.lower()


def test_genuinely_competing_active_values_are_flagged_conflicting() -> None:
    a = _memory("mem_a", value="Python 3.12", source_name="Deploy log")
    b = _memory("mem_b", value="Python 3.10", source_name="Infra wiki")

    results = [_hit(a, 0.9), _hit(b, 0.7)]
    evidence = chat_mod.group_evidence(results)
    _, _, status = chat_mod._compose(results, [], None, evidence)

    assert status is AnswerStatus.CONFLICTING


# --------------------------------------------------------------------------- #
# 3. Retrieval ranking
# --------------------------------------------------------------------------- #
def test_off_entity_candidates_are_penalised(monkeypatch) -> None:
    """A semantically similar memory about another entity must not outrank the
    fact the question actually asked about."""
    asked = _memory("mem_asked", entity="Server A", value="Python 3.12")
    unrelated = _memory("mem_other", entity="Cache Cluster",
                        attribute="redis version", value="Redis 7",
                        last_decision="COEXIST")

    monkeypatch.setattr(
        retrieval_mod, "_gather",
        lambda request, query_vec: [
            retrieval_mod.Candidate(memory=unrelated, reasons=[], semantic=0.95),
            retrieval_mod.Candidate(memory=asked, reasons=[], semantic=0.60),
        ],
    )
    monkeypatch.setattr(retrieval_mod, "embed_one", lambda _text: [0.0] * 8)

    results, _total = retrieval_mod.retrieve(
        retrieval_mod.SearchRequest(query="What Python version does Server A use?",
                                   user_id="user-1", top_k=8)
    )

    assert results[0].memory.id == "mem_asked"


def test_low_scoring_noise_is_dropped(monkeypatch) -> None:
    noise = _memory("mem_noise", entity="Project Atlas", attribute="deadline",
                    value="December 15", last_decision="MODIFY",
                    source_name="Rumour", source_reliability=0.2)

    monkeypatch.setattr(
        retrieval_mod, "_gather",
        lambda request, query_vec: [
            retrieval_mod.Candidate(memory=noise, reasons=[], semantic=0.0),
        ],
    )
    monkeypatch.setattr(retrieval_mod, "embed_one", lambda _text: [0.0] * 8)

    results, _total = retrieval_mod.retrieve(
        retrieval_mod.SearchRequest(query="unrelated question", user_id="user-1",
                                    top_k=8)
    )

    assert results == []


# --------------------------------------------------------------------------- #
# 4. Historical queries
# --------------------------------------------------------------------------- #
def test_as_of_query_is_labelled_historical() -> None:
    old = _memory("mem_old", value="Python 3.10",
                  status=MemoryStatus.HISTORICAL.value, last_decision="REPLACE")

    as_of = datetime.now(timezone.utc) - timedelta(days=30)
    results = [_hit(old, 0.8, state="historical")]
    evidence = chat_mod.group_evidence(results)
    _, uncertainty, status = chat_mod._compose([], results, as_of, evidence)

    assert status is AnswerStatus.HISTORICAL
    assert uncertainty and "historical" in uncertainty.lower()


def test_no_evidence_is_stated_instead_of_inventing_an_answer() -> None:
    answer, uncertainty, status = chat_mod._compose([], [], None, [])

    assert answer is None
    assert status is AnswerStatus.NO_EVIDENCE
    assert uncertainty and "could not find" in uncertainty.lower()


# --------------------------------------------------------------------------- #
# 5. Duplicate ingestion
# --------------------------------------------------------------------------- #
def _extracted(value: str = "Python 3.12") -> ExtractedMemory:
    return ExtractedMemory(
        entity="Server A", attribute="python version", value=value,
        source=SourceInfo(source_name="Deploy log", source_type="monitoring",
                          reliability=0.9, verified=False),
    )


def _analysis(existing: Memory, *, duplicate: bool, similarity: float = 0.95,
              status: str | None = None) -> ConflictAnalysis:
    mem = existing.model_copy(update={"status": status or existing.status})
    an = ConflictAnalysis(
        existing=mem,
        similarity=similarity,
        same_entity=True,
        same_attribute=True,
        same_context=True,
        value_equal=duplicate,
    )
    an.signals = [
        ConflictSignal(
            conflict_type=ConflictType.DUPLICATE if duplicate
            else ConflictType.DIRECT_CONTRADICTION,
            severity=0.9 if duplicate else 0.95,
            detail="test signal",
        )
    ]
    # detect() always populates provenance; mirror that so the resolver can read it.
    an.new_provenance = score_source(_extracted().source, 0.9)
    an.existing_provenance = score_source(
        SourceInfo(source_name=mem.source_name, source_type="monitoring",
                   reliability=mem.source_reliability, verified=False),
        0.9,
    )
    return an


def test_restatement_of_a_live_fact_is_a_duplicate_even_with_historical_noise() -> None:
    """Regression: a second identical row was created because a historical
    memory in the same slot made `all(is_duplicate)` false."""
    live = _memory("mem_live", status=MemoryStatus.ACTIVE.value)
    historical = _memory("mem_hist", value="Python 3.10",
                         status=MemoryStatus.HISTORICAL.value)

    res = resolve(
        _extracted(),
        [_analysis(historical, duplicate=False), _analysis(live, duplicate=True)],
        "user-1",
        use_llm=False,
    )

    assert res.decision is ResolutionDecision.COEXIST
    assert res.duplicate is True
    assert res.store_new is False


def test_exact_duplicate_short_circuit_prevents_a_second_row() -> None:
    live = _memory("mem_live", status=MemoryStatus.ACTIVE.value)

    res = resolve(
        _extracted(),
        [],  # nothing surfaced as a candidate at all
        "user-1",
        use_llm=False,
        exact_duplicate=live,
    )

    assert res.duplicate is True
    assert res.store_new is False
    assert res.target_memory is not None
    assert res.target_memory.id == "mem_live"
    assert "already records" in res.explanation


def test_genuine_contradiction_still_resolves_normally() -> None:
    """The duplicate guard must not swallow real conflicts."""
    existing = _memory("mem_old", value="Python 3.10")

    res = resolve(
        _extracted("Python 4.0"),
        [_analysis(existing, duplicate=False)],
        "user-1",
        use_llm=False,
    )

    assert res.decision in {
        ResolutionDecision.REPLACE,
        ResolutionDecision.MODIFY,
        ResolutionDecision.PENDING_REVIEW,
        ResolutionDecision.REJECT,
    }
    assert res.duplicate is False
