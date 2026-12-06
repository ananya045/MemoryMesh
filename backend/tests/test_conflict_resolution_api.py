"""Regression tests for POST /api/conflicts/{id}/resolve.

The endpoint used to compare ``req.decision`` with ``ResolutionDecision.X`` using
``is``. Because ``ConflictResolutionRequest`` sets ``use_enum_values=True`` the field
arrives as a plain ``str``, so no branch ever matched: every human decision fell
through to the final "remains open" return and crashed on ``decision.value`` with a
500. These tests call the endpoint function with the *string* the request model
actually produces.
"""
from __future__ import annotations

import pytest

from app.routes import system
from app.schemas.memory import (
    Conflict,
    ConflictResolutionRequest,
    Memory,
    MemoryStatus,
    ResolutionDecision,
    ReviewStatus,
)


def _conflict() -> Conflict:
    return Conflict(
        id="cfl_test",
        user_id="demo",
        existing_memory_id="mem_old",
        new_value="Python 3.12",
        existing_value="Python 3.10",
        entity="Server A",
        attribute="python version",
        review_status=ReviewStatus.OPEN,
    )


def _memory(memory_id: str = "mem_old", value: str = "Python 3.10") -> Memory:
    return Memory(
        id=memory_id,
        user_id="demo",
        entity="Server A",
        entity_id="ent_server-a",
        attribute="python version",
        value=value,
        status=MemoryStatus.ACTIVE,
        source_name="Official docs",
        source_type="docs",
        source_reliability=0.95,
    )


class _Recorder:
    """Collects repository calls so tests can assert which branch executed."""

    def __init__(self) -> None:
        self.updates: list[dict] = []
        self.statuses: list[tuple[str, str]] = []
        self.revisions: list[tuple[str, str]] = []
        self.events: list[tuple[str, str]] = []
        self.rejected: list[str] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(system.memory_repo, "update",
                            lambda memory_id, **f: self.updates.append({"id": memory_id, **f}))
        monkeypatch.setattr(
            system.memory_repo, "set_status",
            lambda memory_id, status, **f: self.statuses.append((memory_id, status.value)))
        monkeypatch.setattr(
            system.memory_repo, "add_revision",
            lambda memory_id, user_id, action, decision, note, snapshot, actor=None:
            self.revisions.append((memory_id, action)))
        monkeypatch.setattr(
            system.memory_repo, "add_event",
            lambda user_id, event_type, summary, **f: self.events.append((event_type, summary)))
        monkeypatch.setattr(
            system.memory_repo, "record_rejected_claim",
            lambda user_id, extracted, **f: self.rejected.append(extracted.value))
        monkeypatch.setattr(system.conflict_repo, "update",
                            lambda conflict_id, **f: self.updates.append({"conflict": conflict_id, **f}))


@pytest.fixture()
def harness(monkeypatch: pytest.MonkeyPatch):
    """Wire the endpoint to fakes; returns (recorder, conflict)."""
    conflict = _conflict()
    rec = _Recorder()
    rec.install(monkeypatch)

    monkeypatch.setattr(system.conflict_repo, "get", lambda cid, user_id: conflict)
    monkeypatch.setattr(system.memory_repo, "get",
                        lambda mid, user_id=None: _memory(mid) if mid == "mem_old" else None)
    # A pending claim exists for the slot, so REPLACE/COEXIST need no re-ingestion.
    monkeypatch.setattr(system, "_pending_claim_id", lambda user_id, c: "mem_pending")
    monkeypatch.setattr(system, "run_ingestion",
                        lambda **kw: pytest.fail("run_ingestion should not run here"))
    from app.services import graph_update

    monkeypatch.setattr(graph_update, "mark_superseded", lambda *a, **k: None)
    return rec, conflict


def _resolve(decision: str):
    return system.resolve_conflict(
        "cfl_test",
        ConflictResolutionRequest(decision=decision, resolved_by="reviewer", note="ok"),
        user_id="demo",
    )


def test_request_model_gives_a_plain_string():
    """Documents the trap: the field is a str, not an enum instance."""
    req = ConflictResolutionRequest(decision="REPLACE")
    assert isinstance(req.decision, str)
    assert not isinstance(req.decision, ResolutionDecision)


@pytest.mark.parametrize("decision", ["REPLACE", "MODIFY", "COEXIST", "REJECT"])
def test_no_decision_falls_through_to_open(harness, decision):
    """The bug: an unmatched branch returned 'remains open' and then crashed."""
    out = _resolve(decision)
    assert out["decision"] == decision
    assert "remains open" not in out["explanation"]


def test_reject_keeps_existing_and_records_audit(harness):
    rec, _ = harness
    out = _resolve("REJECT")

    assert out["explanation"] == "New claim rejected; existing memory retained."
    # The claim is kept only in the audit record...
    assert rec.rejected == ["Python 3.12"]
    # ...and the pending row is rejected, never activated.
    pending = [u for u in rec.updates if u.get("id") == "mem_pending"]
    assert pending and pending[0]["status"] == MemoryStatus.REJECTED.value
    assert any(u.get("conflict") == "cfl_test" and
               u.get("review_status") == ReviewStatus.REJECTED.value for u in rec.updates)
    assert any(et == "conflict_rejected" for et, _ in rec.events)


def test_replace_makes_previous_memory_historical(harness):
    rec, _ = harness
    out = _resolve("REPLACE")

    assert out["memory_id"] == "mem_pending"
    assert ("mem_old", MemoryStatus.HISTORICAL.value) in rec.statuses
    assert ("mem_old", "superseded") in rec.revisions
    assert any(u.get("review_status") == ReviewStatus.APPROVED.value for u in rec.updates)


def test_coexist_activates_pending_claim(harness):
    rec, _ = harness
    out = _resolve("COEXIST")

    assert out["explanation"] == "Both claims are now active."
    activated = [u for u in rec.updates if u.get("id") == "mem_pending"]
    assert activated and activated[0]["status"] == MemoryStatus.ACTIVE.value


def test_modify_corrects_existing_value(harness):
    rec, _ = harness
    out = _resolve("MODIFY")

    assert "Python 3.12" in out["explanation"]
    corrected = [u for u in rec.updates if u.get("id") == "mem_old" and "value" in u]
    assert corrected and corrected[0]["value"] == "Python 3.12"
    assert corrected[0]["revision"] == 2  # existing.revision (1) + 1
    assert ("mem_old", "modified") in rec.revisions


def test_unknown_decision_is_rejected_by_validation():
    with pytest.raises(Exception):
        ConflictResolutionRequest(decision="NOT_A_DECISION")
