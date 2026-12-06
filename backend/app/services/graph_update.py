"""Memory Graph maintenance.

Keeps the property graph consistent with memory lifecycle events. Every
creation, modification, supersession and rejection updates nodes and edges.
"""
from __future__ import annotations

from app.logging_conf import get_logger
from app.schemas.memory import Memory
from app.services.retrieval import build_embedding_text
from app.stores.graph_store import get_graph_store

logger = get_logger(__name__)


def _attr_id(entity_id: str, attribute: str) -> str:
    return f"attr_{entity_id}__{attribute.lower().replace(' ', '-')}"


def index_memory(memory: Memory, supersedes_id: str | None = None,
                 derived_from_id: str | None = None,
                 contradicts_ids: list[str] | None = None,
                 supported_by_ids: list[str] | None = None,
                 depends_on: list[str] | None = None) -> None:
    graph = get_graph_store()
    uid = memory.user_id
    attr = _attr_id(memory.entity_id, memory.attribute)

    graph.add_edge(uid, memory.entity_id, "Entity", attr, "Attribute", "HAS_ATTRIBUTE",
                   {"attribute": memory.attribute})
    graph.add_edge(uid, memory.id, "Memory", memory.entity_id, "Entity", "BELONGS_TO",
                   {"entity": memory.entity, "status": memory.status})
    graph.add_edge(uid, memory.id, "Memory", attr, "Attribute", "HAS_ATTRIBUTE",
                   {"attribute": memory.attribute, "value": memory.value[:200],
                    "status": memory.status})

    if supersedes_id:
        graph.add_edge(uid, supersedes_id, "Memory", memory.id, "Memory",
                       "SUPERSEDED_BY", {"attribute": memory.attribute,
                                         "decision": "REPLACE"})
    if derived_from_id:
        graph.add_edge(uid, memory.id, "Memory", derived_from_id, "Memory",
                       "DERIVED_FROM", {"revision_of": derived_from_id})
    for cid in contradicts_ids or []:
        graph.add_edge(uid, memory.id, "Memory", cid, "Memory", "CONTRADICTS",
                       {"attribute": memory.attribute})
    for sid in supported_by_ids or []:
        graph.add_edge(uid, memory.id, "Memory", sid, "Memory", "SUPPORTED_BY",
                       {"attribute": memory.attribute})
    for did in depends_on or []:
        graph.add_edge(uid, memory.id, "Memory", did, "Memory", "DEPENDS_ON", {})


def mark_superseded(user_id: str, old_id: str, new_id: str, attribute: str) -> None:
    if not old_id or not new_id or old_id == new_id:
        return
    graph = get_graph_store()
    graph.add_edge(user_id, old_id, "Memory", new_id, "Memory", "SUPERSEDED_BY",
                   {"attribute": attribute, "decision": "REPLACE"})


def mark_contradiction(user_id: str, a_id: str, b_id: str, attribute: str,
                       explanation: str = "") -> None:
    get_graph_store().add_edge(
        user_id, a_id, "Memory", b_id, "Memory", "CONTRADICTS",
        {"attribute": attribute, "explanation": explanation[:300]},
    )


def mark_derived(user_id: str, memory_id: str, source_id: str) -> None:
    if not memory_id or not source_id or memory_id == source_id:
        return
    get_graph_store().add_edge(
        user_id, memory_id, "Memory", source_id, "Memory", "DERIVED_FROM",
        {"revision_of": source_id},
    )


def mark_supported(user_id: str, a_id: str, b_id: str) -> None:
    get_graph_store().add_edge(user_id, a_id, "Memory", b_id, "Memory", "SUPPORTED_BY", {})


def forget(user_id: str, memory_id: str) -> None:
    get_graph_store().delete_for_memory(user_id, memory_id)
