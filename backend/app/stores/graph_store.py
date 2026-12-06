"""Memory graph store.

Uses Neo4j when configured and reachable; otherwise an embedded property graph
held in the relational database. Both expose the same API and the same
relationship vocabulary:

    BELONGS_TO, HAS_ATTRIBUTE, SUPERSEDED_BY, CONTRADICTS,
    SUPPORTED_BY, DEPENDS_ON, DERIVED_FROM
"""
from __future__ import annotations

import threading
from typing import Any

from sqlalchemy import select

from app.config import settings
from app.logging_conf import get_logger
from app.models.database import session_scope
from app.models.db import GraphEdgeRow
from app.schemas.memory import GraphEdge, GraphNode

logger = get_logger(__name__)

EDGE_TYPES = (
    "BELONGS_TO",
    "HAS_ATTRIBUTE",
    "SUPERSEDED_BY",
    "CONTRADICTS",
    "SUPPORTED_BY",
    "DEPENDS_ON",
    "DERIVED_FROM",
)


class EmbeddedGraphStore:
    backend = "embedded"

    def __init__(self) -> None:
        self._lock = threading.RLock()

    # -- writes -----------------------------------------------------------
    def add_edge(
        self,
        user_id: str,
        source_id: str,
        source_label: str,
        target_id: str,
        target_label: str,
        edge_type: str,
        properties: dict[str, Any] | None = None,
        active: bool = True,
    ) -> None:
        if edge_type not in EDGE_TYPES:
            raise ValueError(f"Unsupported edge type {edge_type!r}")
        props = properties or {}
        with self._lock, session_scope() as s:
            existing = s.execute(
                select(GraphEdgeRow).where(
                    GraphEdgeRow.user_id == user_id,
                    GraphEdgeRow.source_id == source_id,
                    GraphEdgeRow.target_id == target_id,
                    GraphEdgeRow.edge_type == edge_type,
                )
            ).scalars().all()
            for row in existing:
                if (row.properties or {}) == props:
                    if not row.active and active:
                        row.active = True
                    return
            s.add(
                GraphEdgeRow(
                    user_id=user_id,
                    source_id=source_id,
                    source_label=source_label,
                    target_id=target_id,
                    target_label=target_label,
                    edge_type=edge_type,
                    properties=props,
                    active=active,
                )
            )

    def deactivate(
        self, user_id: str, source_id: str, edge_type: str, target_id: str | None = None
    ) -> None:
        with self._lock, session_scope() as s:
            stmt = select(GraphEdgeRow).where(
                GraphEdgeRow.user_id == user_id,
                GraphEdgeRow.source_id == source_id,
                GraphEdgeRow.edge_type == edge_type,
            )
            if target_id:
                stmt = stmt.where(GraphEdgeRow.target_id == target_id)
            for row in s.execute(stmt).scalars().all():
                row.active = False

    def delete_for_memory(self, user_id: str, memory_id: str) -> None:
        with self._lock, session_scope() as s:
            for row in s.execute(
                select(GraphEdgeRow).where(
                    GraphEdgeRow.user_id == user_id,
                    (GraphEdgeRow.source_id == memory_id)
                    | (GraphEdgeRow.target_id == memory_id),
                )
            ).scalars().all():
                s.delete(row)

    # -- reads ------------------------------------------------------------
    def related_memories(
        self, user_id: str, entity_id: str, attribute: str | None = None
    ) -> list[str]:
        """Memory ids linked to an entity via HAS_ATTRIBUTE / BELONGS_TO."""
        with session_scope() as s:
            rows = s.execute(
                select(GraphEdgeRow).where(
                    GraphEdgeRow.user_id == user_id,
                    GraphEdgeRow.active.is_(True),
                    GraphEdgeRow.edge_type.in_(("HAS_ATTRIBUTE", "BELONGS_TO")),
                )
            ).scalars().all()
        ids: list[str] = []
        for r in rows:
            for node in (r.source_id, r.target_id):
                if node.startswith("mem_") and node not in ids:
                    ids.append(node)
        return ids

    def export(self, user_id: str | None = None, limit: int = 400) -> tuple[list[GraphNode], list[GraphEdge]]:
        with session_scope() as s:
            stmt = select(GraphEdgeRow).where(GraphEdgeRow.active.is_(True))
            if user_id:
                stmt = stmt.where(GraphEdgeRow.user_id == user_id)
            rows = s.execute(stmt.order_by(GraphEdgeRow.id.desc()).limit(limit)).scalars().all()

        nodes: dict[str, GraphNode] = {}
        edges: list[GraphEdge] = []

        def touch(node_id: str, label: str) -> None:
            if node_id in nodes:
                return
            kind = "Memory" if node_id.startswith("mem_") else (
                "Attribute" if node_id.startswith("attr_") else "Entity"
            )
            nodes[node_id] = GraphNode(
                id=node_id,
                label=node_id.split("_", 1)[-1] if "_" in node_id else node_id,
                type=kind,
                properties={"graph_label": label},
            )

        for r in rows:
            touch(r.source_id, r.source_label)
            touch(r.target_id, r.target_label)
            edges.append(
                GraphEdge(
                    id=f"{r.source_id}-{r.edge_type}-{r.target_id}",
                    source=r.source_id,
                    target=r.target_id,
                    type=r.edge_type,
                    properties=r.properties or {},
                )
            )
        return list(nodes.values()), edges

    def ping(self) -> dict:
        try:
            with session_scope() as s:
                n = len(s.execute(select(GraphEdgeRow.id).limit(1)).all())
            return {"ok": True, "backend": "embedded", "detail": f"reachable (sample {n})"}
        except Exception as exc:
            return {"ok": False, "backend": "embedded", "detail": str(exc)[:200]}


class Neo4jGraphStore:
    backend = "neo4j"

    def __init__(self, driver, embedded: EmbeddedGraphStore) -> None:
        self._driver = driver
        self._embedded = embedded

    @classmethod
    def try_connect(cls, embedded: EmbeddedGraphStore) -> "Neo4jGraphStore | None":
        if not settings.use_neo4j:
            return None
        try:
            from neo4j import GraphDatabase

            driver = GraphDatabase.driver(
                settings.neo4j_uri,
                auth=(settings.neo4j_user, settings.neo4j_password),
                connection_timeout=5,
            )
            driver.verify_connectivity()
            store = cls(driver, embedded)
            store._ensure_constraints()
            logger.info(
                "Connected to Neo4j", extra={"event": "graph_init", "node": "neo4j"}
            )
            return store
        except Exception as exc:
            logger.warning(
                "Neo4j unavailable (%s); using embedded property graph", exc,
                extra={"event": "graph_fallback"},
            )
            return None

    def _ensure_constraints(self) -> None:
        with self._driver.session(database=settings.neo4j_database) as sess:
            sess.run(
                "CREATE CONSTRAINT entity_key IF NOT EXISTS "
                "FOR (e:Entity) REQUIRE (e.user_id, e.entity_id) IS UNIQUE"
            )
            sess.run(
                "CREATE CONSTRAINT memory_key IF NOT EXISTS "
                "FOR (m:Memory) REQUIRE m.memory_id IS UNIQUE"
            )

    def _run(self, query: str, **params) -> None:
        with self._driver.session(database=settings.neo4j_database) as sess:
            sess.run(query, **params)

    def add_edge(self, user_id, source_id, source_label, target_id, target_label,
                 edge_type, properties=None, active=True) -> None:
        if edge_type not in EDGE_TYPES:
            raise ValueError(f"Unsupported edge type {edge_type!r}")
        if not active:
            return
        props = properties or {}
        # Mirror locally so the UI works even if Neo4j drops the write.
        self._embedded.add_edge(
            user_id, source_id, source_label, target_id, target_label,
            edge_type, props, active,
        )
        try:
            self._run(
                f"""
                MERGE (a:{source_label} {{user_id: $user_id, node_id: $source_id}})
                MERGE (b:{target_label} {{user_id: $user_id, node_id: $target_id}})
                MERGE (a)-[r:{edge_type}]->(b)
                SET r += $props
                """,
                user_id=user_id, source_id=source_id, target_id=target_id, props=props,
            )
        except Exception as exc:  # pragma: no cover
            logger.error("Neo4j write failed: %s", exc)

    def deactivate(self, user_id, source_id, edge_type, target_id=None) -> None:
        self._embedded.deactivate(user_id, source_id, edge_type, target_id)
        try:
            where = "r.active = false"
            params = {"user_id": user_id, "source_id": source_id}
            if target_id:
                params["target_id"] = target_id
                where = "r.active = false AND b.node_id = $target_id"
            self._run(
                f"MATCH (a {{user_id: $user_id, node_id: $source_id}})"
                f"-[r:{edge_type}]->(b) SET {where}",
                **params,
            )
        except Exception as exc:  # pragma: no cover
            logger.error("Neo4j deactivate failed: %s", exc)

    def delete_for_memory(self, user_id, memory_id) -> None:
        self._embedded.delete_for_memory(user_id, memory_id)
        try:
            self._run(
                "MATCH ({{user_id: $user_id}})-[r]-({{user_id: $user_id, node_id: $mid}}) DELETE r",
                user_id=user_id, mid=memory_id,
            )
        except Exception as exc:  # pragma: no cover
            logger.error("Neo4j delete failed: %s", exc)

    def related_memories(self, user_id, entity_id, attribute=None) -> list[str]:
        return self._embedded.related_memories(user_id, entity_id, attribute)

    def export(self, user_id=None, limit=400):
        return self._embedded.export(user_id, limit)

    def ping(self) -> dict:
        try:
            with self._driver.session(database=settings.neo4j_database) as sess:
                rec = sess.run("MATCH (n) RETURN count(n) AS c").single()
            return {"ok": True, "backend": "neo4j", "detail": f"{rec['c']} nodes"}
        except Exception as exc:
            base = self._embedded.ping()
            base["detail"] = f"neo4j down ({str(exc)[:120]}); {base['detail']}"
            return base


_graph_store: EmbeddedGraphStore | Neo4jGraphStore | None = None


def get_graph_store() -> EmbeddedGraphStore | Neo4jGraphStore:
    global _graph_store
    if _graph_store is None:
        embedded = EmbeddedGraphStore()
        _graph_store = Neo4jGraphStore.try_connect(embedded) or embedded
    return _graph_store
