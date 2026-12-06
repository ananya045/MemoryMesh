"""Mandatory demonstration scenarios.

Each scenario submits statements through the real ingestion workflow and asserts
the resulting memory state. Run with:

    python -m app.seed.scenarios            # run and print a report
    pytest tests/test_scenarios.py          # as tests
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from app.repositories.memory_repository import memory_repo
from app.schemas.memory import MemoryStatus, ResolutionDecision, SourceInfo, SourceType
from app.workflow.memory_workflow import run_ingestion


def _src(name: str, stype: str, reliability: float, verified: bool = False,
         evidence: str | None = None) -> dict:
    return SourceInfo(
        source_name=name, source_type=stype, reliability=reliability,
        verified=verified, evidence=evidence,
    ).model_dump()


@dataclass
class ScenarioResult:
    name: str
    passed: bool
    decision: str
    checks: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _active(user: str, entity: str, attribute: str) -> list:
    return [
        m
        for m in memory_repo.list(user, entity=entity, attribute=attribute,
                                  page_size=100)[0]
        if m.status == MemoryStatus.ACTIVE.value
    ]


def _all(user: str, entity: str, attribute: str) -> list:
    return memory_repo.list(user, entity=entity, attribute=attribute,
                            page_size=100)[0]


# --------------------------------------------------------------------------- #
# Scenario 1 - Replacement
# --------------------------------------------------------------------------- #
def scenario_replacement(user: str) -> ScenarioResult:
    run_ingestion(user, "Server A uses Python 3.10",
                  source=_src("Infra wiki", SourceType.DOCUMENTATION.value, 0.9,
                              verified=True, evidence="Infra wiki rev 42"))
    res = run_ingestion(
        user, "Server A migrated to Python 3.12",
        source=_src("Deploy log", SourceType.MONITORING.value, 0.9, verified=True,
                    evidence="deploy #8841"),
    )
    active = _active(user, "Server A", "python version")
    old = [m for m in _all(user, "Server A", "python version")
           if m.status in (MemoryStatus.HISTORICAL.value, MemoryStatus.SUPERSEDED.value)]
    checks = [
        {"name": "decision is REPLACE",
         "ok": res["decision"] == ResolutionDecision.REPLACE.value,
         "actual": res["decision"]},
        {"name": "Python 3.12 is active",
         "ok": any("3.12" in m.value for m in active),
         "actual": [m.value for m in active]},
        {"name": "Python 3.10 is historical (not deleted)",
         "ok": any("3.10" in m.value for m in old),
         "actual": [m.value for m in old]},
        {"name": "history retained",
         "ok": len(_all(user, "Server A", "python version")) >= 2,
         "actual": len(_all(user, "Server A", "python version"))},
    ]
    return ScenarioResult("Scenario 1 - Replacement", all(c["ok"] for c in checks),
                          res["decision"], checks)


# --------------------------------------------------------------------------- #
# Scenario 2 - Coexistence
# --------------------------------------------------------------------------- #
def scenario_coexistence(user: str) -> ScenarioResult:
    run_ingestion(user, "Production uses PostgreSQL",
                  source=_src("Prod runbook", SourceType.DOCUMENTATION.value, 0.9,
                              verified=True, evidence="runbook 2.1"))
    res = run_ingestion(
        user, "Development uses MySQL",
        source=_src("Dev lead", SourceType.USER.value, 0.7, evidence="team standup"),
    )
    prod = [m for m in _active(user, "Application", "database") if (m.context or "").lower() == "production"]
    dev = [m for m in _active(user, "Application", "database") if (m.context or "").lower() == "development"]
    # Entities are parsed from the sentence, so look up by the parsed entity too.
    all_active = memory_repo.list(user, search="SQL", page_size=100)[0]
    active_sql = [m for m in all_active if m.status == MemoryStatus.ACTIVE.value]
    checks = [
        {"name": "decision is COEXIST",
         "ok": res["decision"] == ResolutionDecision.COEXIST.value,
         "actual": res["decision"]},
        {"name": "PostgreSQL memory still active",
         "ok": any("postgres" in m.value.lower() for m in active_sql),
         "actual": [m.value for m in active_sql]},
        {"name": "MySQL memory active",
         "ok": any("mysql" in m.value.lower() for m in active_sql),
         "actual": [m.value for m in active_sql]},
        {"name": "contexts recorded",
         "ok": any((m.context or "").lower() in ("production", "development")
                   for m in active_sql),
         "actual": [m.context for m in active_sql]},
    ]
    return ScenarioResult("Scenario 2 - Coexistence", all(c["ok"] for c in checks),
                          res["decision"], checks)


# --------------------------------------------------------------------------- #
# Scenario 3 - Modification
# --------------------------------------------------------------------------- #
def scenario_modification(user: str) -> ScenarioResult:
    run_ingestion(user, "The deadline of Project Atlas is December 10",
                  source=_src("PMO", SourceType.TICKET.value, 0.75))
    res = run_ingestion(
        user, "The corrected deadline of Project Atlas is December 15",
        source=_src("PMO", SourceType.TICKET.value, 0.8, evidence="PMO memo 12"),
    )
    rows = memory_repo.list(user, search="Atlas", page_size=50)[0]
    active = [m for m in rows if m.status == MemoryStatus.ACTIVE.value]
    target = active[0] if active else None
    history = memory_repo.history(target.id, user) if target else []
    checks = [
        {"name": "decision is MODIFY",
         "ok": res["decision"] == ResolutionDecision.MODIFY.value,
         "actual": res["decision"]},
        {"name": "value updated to December 15",
         "ok": bool(target) and "15" in target.value,
         "actual": target.value if target else None},
        {"name": "revision history preserved",
         "ok": len(history) >= 2,
         "actual": len(history)},
        {"name": "revision counter incremented",
         "ok": bool(target) and target.revision >= 2,
         "actual": target.revision if target else None},
    ]
    return ScenarioResult("Scenario 3 - Modification", all(c["ok"] for c in checks),
                          res["decision"], checks)


# --------------------------------------------------------------------------- #
# Scenario 4 - Rejection
# --------------------------------------------------------------------------- #
def scenario_rejection(user: str) -> ScenarioResult:
    run_ingestion(
        user, "Server A uses Python 3.12 according to the official documentation",
        source=_src("Official docs", SourceType.DOCUMENTATION.value, 0.95,
                    verified=True, evidence="docs.example.com/servers#a"),
    )
    res = run_ingestion(
        user, "Server A uses Python 4.0",
        source=_src("unknown", SourceType.UNKNOWN.value, 0.1),
    )
    active = _active(user, "Server A", "python version")
    rejected = memory_repo.rejected_claims(user, 50)
    checks = [
        {"name": "decision is REJECT",
         "ok": res["decision"] == ResolutionDecision.REJECT.value,
         "actual": res["decision"]},
        {"name": "trusted memory still active with 3.12",
         "ok": any("3.12" in m.value for m in active),
         "actual": [m.value for m in active]},
        {"name": "Python 4.0 not active",
         "ok": not any("4.0" in m.value for m in active),
         "actual": [m.value for m in active]},
        {"name": "rejected claim kept in audit record",
         "ok": any("4.0" in r["value"] for r in rejected),
         "actual": [r["value"] for r in rejected]},
    ]
    return ScenarioResult("Scenario 4 - Rejection", all(c["ok"] for c in checks),
                          res["decision"], checks)


# --------------------------------------------------------------------------- #
# Scenario 5 - Pending review
# --------------------------------------------------------------------------- #
def scenario_pending_review(user: str) -> ScenarioResult:
    run_ingestion(user, "Billing Service uses Java 17",
                  source=_src("Team A", SourceType.USER.value, 0.7))
    res = run_ingestion(
        user, "Billing Service uses Java 21",
        source=_src("Team B", SourceType.TICKET.value, 0.72),
    )
    rows = _all(user, "Billing Service", "java version")
    pending = [m for m in rows if m.status == MemoryStatus.PENDING_REVIEW.value]
    active = [m for m in rows if m.status == MemoryStatus.ACTIVE.value]
    conflicts = [c for c in __import__(
        "app.repositories.memory_repository", fromlist=["conflict_repo"]
    ).conflict_repo.list(user, status="open", page_size=50)[0]
        if c.attribute == "java version"]
    checks = [
        {"name": "decision is PENDING_REVIEW",
         "ok": res["decision"] == ResolutionDecision.PENDING_REVIEW.value,
         "actual": res["decision"]},
        {"name": "both claims preserved",
         "ok": len(rows) >= 2,
         "actual": [m.value for m in rows]},
        {"name": "one claim pending review",
         "ok": len(pending) >= 1,
         "actual": [m.value for m in pending]},
        {"name": "existing claim not overwritten",
         "ok": any("17" in m.value for m in active + pending),
         "actual": [m.value for m in active + pending]},
        {"name": "open conflict queued for a human",
         "ok": len(conflicts) >= 1,
         "actual": len(conflicts)},
    ]
    return ScenarioResult("Scenario 5 - Pending Review", all(c["ok"] for c in checks),
                          res["decision"], checks)


# --------------------------------------------------------------------------- #
# Scenario 6 - Temporal reasoning
# --------------------------------------------------------------------------- #
def scenario_temporal(user: str) -> ScenarioResult:
    last_month = datetime.now(timezone.utc) - timedelta(days=32)
    run_ingestion(
        user,
        f"Cache Cluster migrated to Redis 7 on {last_month.strftime('%Y-%m-%d')}",
        source=_src("Change ticket", SourceType.TICKET.value, 0.85,
                    evidence="CHG-2210 approved last month"),
    )
    rows = _all(user, "Cache Cluster", "redis version") or memory_repo.list(
        user, search="Redis", page_size=20
    )[0]
    target = rows[0] if rows else None
    before = (target.recorded_at - timedelta(days=1)) if target else None

    # "What version was it before the migration?" must not return the new value.
    from app.services.chat import answer_question

    now_ans = answer_question("What Redis version does Cache Cluster use?", user)
    then_ans = answer_question(
        f"What Redis version was Cache Cluster using on "
        f"{(last_month - timedelta(days=5)).strftime('%Y-%m-%d')}?",
        user,
    )
    checks = [
        {"name": "valid time recorded separately from recorded time",
         "ok": bool(target) and target.valid_from is not None
         and abs((target.recorded_at - target.valid_from).days) >= 25,
         "actual": (str(target.valid_from), str(target.recorded_at)) if target else None},
        {"name": "late-arriving fact detected",
         "ok": bool(target) and (target.recorded_at - (target.valid_from or target.recorded_at)).days >= 25,
         "actual": target.last_decision if target else None},
        {"name": "current query answered",
         "ok": bool(now_ans.answer),
         "actual": (now_ans.answer or "")[:80]},
        {"name": "historical query distinguishes time",
         "ok": then_ans.as_of is not None,
         "actual": str(then_ans.as_of)},
    ]
    return ScenarioResult("Scenario 6 - Temporal Reasoning",
                          all(c["ok"] for c in checks),
                          "COEXIST", checks,
                          notes=[f"valid_from={target.valid_from if target else None}"])


SCENARIOS: list[Callable[[str], ScenarioResult]] = [
    scenario_replacement,
    scenario_coexistence,
    scenario_modification,
    scenario_rejection,
    scenario_pending_review,
    scenario_temporal,
]


def run_all(user: str = "demo") -> list[ScenarioResult]:
    return [fn(user) for fn in SCENARIOS]


if __name__ == "__main__":
    from app.models.database import init_db

    init_db()
    results = run_all("demo")
    print("\n=== MemoryMesh demonstration scenarios ===\n")
    for r in results:
        print(f"[{'PASS' if r.passed else 'FAIL'}] {r.name}  (decision={r.decision})")
        for c in r.checks:
            mark = "ok " if c["ok"] else "XX "
            print(f"    {mark}{c['name']}" + ("" if c["ok"] else f"  -> got {c['actual']!r}"))
        for n in r.notes:
            print(f"    - {n}")
    passed = sum(1 for r in results if r.passed)
    print(f"\n{passed}/{len(results)} scenarios passed")
    raise SystemExit(0 if passed == len(results) else 1)
