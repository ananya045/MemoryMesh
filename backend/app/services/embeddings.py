"""Embedding providers.

`auto` prefers sentence-transformers (real semantic embeddings, runs offline
once the model is cached) and transparently falls back to a deterministic
hashing embedding so the platform works with no heavy dependencies installed.
The active provider is reported by /api/health so results are never ambiguous.
"""
from __future__ import annotations

import hashlib
import math
import re
from functools import lru_cache

from app.config import settings
from app.logging_conf import get_logger

logger = get_logger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_HASH_DIM = 384


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _hash_embed(text: str, dim: int = _HASH_DIM) -> list[float]:
    """Deterministic hashed bag-of-words embedding with L2 normalisation.

    Uses signed hashing (feature hashing), which gives cosine similarities that
    behave sensibly for short factual sentences without any model download.
    """
    vec = [0.0] * dim
    tokens = _tokenize(text)
    if not tokens:
        return vec
    for token in tokens:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "big")
        idx = h % dim
        sign = 1.0 if (h >> 63) & 1 == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        return vec
    return [v / norm for v in vec]


class _SentenceTransformerProvider:
    name = "sentence-transformers"

    def __init__(self) -> None:
        from sentence_transformers import SentenceTransformer  # heavy import, lazy

        self._model = SentenceTransformer(
            settings.embedding_model, token=settings.hf_api_key or None
        )
        self.dim = int(self._model.get_sentence_embedding_dimension())

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vecs = self._model.encode(
            texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False
        )
        return [[float(x) for x in row] for row in vecs]


class _HashingProvider:
    name = "hashing"
    dim = _HASH_DIM

    def encode(self, texts: list[str]) -> list[list[float]]:
        return [_hash_embed(t, self.dim) for t in texts]


@lru_cache(maxsize=1)
def _provider():
    wanted = settings.embedding_provider
    if wanted in ("auto", "sentence-transformers"):
        try:
            provider = _SentenceTransformerProvider()
            logger.info(
                "Embeddings using sentence-transformers",
                extra={"event": "embedding_init", "node": provider.name},
            )
            return provider
        except Exception as exc:
            if wanted == "sentence-transformers":
                raise
            logger.warning(
                "sentence-transformers unavailable (%s); using deterministic "
                "hashing embeddings" % exc,
                extra={"event": "embedding_fallback"},
            )
    return _HashingProvider()


def active_provider_name() -> str:
    try:
        return _provider().name
    except Exception:
        return _HashingProvider.name


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    try:
        return _provider().encode(texts)
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("Embedding failed (%s); using hashing fallback", exc)
        return _HashingProvider().encode(texts)


def embed_one(text: str) -> list[float]:
    return embed_texts([text])[0]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)
