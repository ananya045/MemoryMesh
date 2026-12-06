"""Vector store: ChromaDB when available, otherwise an embedded ANN-free index.

Both backends are kept in sync by the repository layer. The embedded backend
stores vectors in the relational database (JSON column) and is scanned
exhaustively - correct, deterministic and dependency-free.
"""
from __future__ import annotations

import threading
from typing import Any

from app.config import settings
from app.logging_conf import get_logger
from app.services.embeddings import cosine

logger = get_logger(__name__)


class VectorStore:
    """Thread-safe facade over the active vector backend."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._client = None
        self._collection = None
        self._backend = "embedded"
        self._init_chroma()

    # -- backend setup ----------------------------------------------------
    def _init_chroma(self) -> None:
        if not settings.chroma_enabled:
            logger.info("ChromaDB disabled by config; using embedded index")
            return
        try:
            import os

            os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
            os.environ.setdefault("CHROMA_TELEMETRY_IMPL", "none")

            import chromadb
            from pathlib import Path

            persist = Path(settings.data_dir).resolve() / "chroma"
            persist.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(path=str(persist))
            self._collection = self._client.get_or_create_collection(
                name="memories",
                metadata={"hnsw:space": "cosine"},
                embedding_function=None,
            )
            self._backend = "chromadb"
            logger.info(
                "ChromaDB vector store ready",
                extra={"event": "vector_init", "node": "chromadb"},
            )
        except Exception as exc:
            self._client = None
            self._collection = None
            self._backend = "embedded"
            logger.warning(
                "ChromaDB unavailable (%s); using embedded vector index", exc,
                extra={"event": "vector_fallback"},
            )

    # -- writes -----------------------------------------------------------
    def upsert(
        self,
        memory_id: str,
        user_id: str,
        vector: list[float],
        document: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if self._collection is None:
            return
        with self._lock:
            try:
                meta = {"user_id": user_id}
                for k, v in (metadata or {}).items():
                    if isinstance(v, (str, int, float, bool)) and v is not None:
                        meta[k] = v
                self._collection.upsert(
                    ids=[memory_id],
                    embeddings=[vector],
                    documents=[document or ""],
                    metadatas=[meta],
                )
            except Exception as exc:  # pragma: no cover
                logger.error("Chroma upsert failed for %s: %s", memory_id, exc)

    def delete(self, memory_id: str) -> None:
        if self._collection is None:
            return
        with self._lock:
            try:
                self._collection.delete(ids=[memory_id])
            except Exception as exc:  # pragma: no cover
                logger.error("Chroma delete failed for %s: %s", memory_id, exc)

    # -- reads ------------------------------------------------------------
    def query(
        self,
        vector: list[float],
        user_id: str,
        top_k: int = 12,
        where: dict[str, Any] | None = None,
    ) -> list[tuple[str, float]]:
        """Return [(memory_id, similarity)] ordered by descending similarity."""
        if self._collection is None:
            return []
        with self._lock:
            try:
                meta = {"user_id": user_id}
                if where:
                    meta.update(where)
                res = self._collection.query(
                    query_embeddings=[vector],
                    n_results=min(max(top_k, 1), max(1, self._collection.count() or 1)),
                    where=meta,
                    include=["distances"],
                )
                ids = (res.get("ids") or [[]])[0]
                dists = (res.get("distances") or [[]])[0]
                return [(i, max(0.0, 1.0 - float(d))) for i, d in zip(ids, dists)]
            except Exception as exc:  # pragma: no cover
                logger.error("Chroma query failed: %s", exc)
                return []

    def count(self, user_id: str | None = None) -> int:
        if self._collection is None:
            return -1
        with self._lock:
            try:
                if user_id is None:
                    return int(self._collection.count())
                return int(self._collection.get(where={"user_id": user_id}, include=[]).get("ids", []).__len__())
            except Exception:
                return -1

    @property
    def backend(self) -> str:
        return self._backend

    def ping(self) -> dict:
        if self._collection is None:
            return {"ok": True, "backend": "embedded", "detail": "in-database vector scan"}
        try:
            with self._lock:
                n = int(self._collection.count())
            return {"ok": True, "backend": "chromadb", "detail": f"{n} vectors"}
        except Exception as exc:
            return {"ok": False, "backend": "chromadb", "detail": str(exc)[:200]}


_vector_store: VectorStore | None = None


def get_vector_store() -> VectorStore:
    global _vector_store
    if _vector_store is None:
        _vector_store = VectorStore()
    return _vector_store
