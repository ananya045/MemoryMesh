from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.routes import memories
from app.schemas.memory import Memory, MemoryIngestionResult, NewMemoryRequest
from app.workflow import memory_workflow


def _memory(memory_id: str, user_id: str = "user-1") -> Memory:
    return Memory(
        id=memory_id,
        user_id=user_id,
        entity="Service A",
        entity_id="ent_service-a",
        attribute="runtime",
        value="Python 3.12",
    )


def test_dependency_ids_are_validated_and_forwarded(monkeypatch: pytest.MonkeyPatch) -> None:
    dependency = _memory("mem_dependency")
    monkeypatch.setattr(
        memories.memory_repo,
        "get",
        lambda memory_id, user_id: dependency
        if memory_id == dependency.id and user_id == dependency.user_id
        else None,
    )
    captured: dict = {}

    def fake_run_ingestion(**kwargs):
        captured.update(kwargs)
        return {
            "request_id": "ing_test",
            "decision": "COEXIST",
            "explanation": "Stored",
        }

    monkeypatch.setattr(memories, "run_ingestion", fake_run_ingestion)
    request = NewMemoryRequest(
        entity="Service B",
        attribute="runtime",
        value="Python 3.12",
        depends_on=[dependency.id],
    )

    result = memories.create_memory(request, "user-1")

    assert isinstance(result, MemoryIngestionResult)
    assert captured["depends_on"] == [dependency.id]
    assert captured["user_id"] == "user-1"


def test_dependency_ids_must_belong_to_requesting_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(memories.memory_repo, "get", lambda _memory_id, _user_id: None)
    monkeypatch.setattr(
        memories,
        "run_ingestion",
        lambda **_kwargs: pytest.fail("ingestion must not run for an invalid dependency"),
    )
    request = NewMemoryRequest(
        entity="Service B",
        attribute="runtime",
        value="Python 3.12",
        depends_on=["mem_other_user"],
    )

    with pytest.raises(HTTPException) as exc_info:
        memories.create_memory(request, "user-1")

    assert exc_info.value.status_code == 422


def test_index_node_passes_dependencies_to_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict = {}

    def fake_index_memory(memory: Memory, **kwargs) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(memory_workflow.graph_update, "index_memory", fake_index_memory)
    state: memory_workflow.IngestionState = {
        "user_id": "user-1",
        "memory": _memory("mem_new").model_dump(),
        "depends_on": ["mem_dependency"],
        "resolution": {},
        "conflicts": [],
    }

    memory_workflow.node_index_memory(state)

    assert captured["depends_on"] == ["mem_dependency"]
