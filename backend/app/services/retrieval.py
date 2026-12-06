"""Memory Retrieval Engine + Context-Aware Retrieval.

Combines three signals rather than relying on embeddings alone:
  1. semantic similarity (ChromaDB / embedded vector scan)
  2. exact entity + attribute slot matching
  3. keyword overlap
plus context, temporal validity and source reliability.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.config import settings
from app.logging_conf import get_logger
from app.repositories.memory_repository import memory_repo, entity_id_of
from app.schemas.memory import Memory, RetrievedMemory, SearchRequest
from app.services.embeddings import cosine, embed_one, embed_texts
from app.services.provenance import aggregate
from app.services.temporal import is_visible_at, temporal_state

logger = get_logger(__name__)

SEMANTIC_W = 0.40
SLOT_W = 0.28
KEYWORD_W = 0.12
RELIABILITY_W = 0.10
# Exact entity agreement is the strongest relevance signal: without it a
# semantically similar memory about an unrelated entity can outrank the fact
# the question actually asked about.
ENTITY_W = 0.25
# Candidates scoring below this are noise; keeping them made answers unreadable.
MIN_SCORE = 0.12
# Demotion applied to memories about a different entity than the one asked about.
OFF_ENTITY_PENALTY = 0.40

_VALUE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+#_-]*")


def _norm(v: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (v or "").lower())


def fact_key(m: Memory) -> tuple[str, str, str, str]:
    """Identity of a *fact*, ignoring where it came from.

    Used to group evidence: the same value reported by two independent sources
    is one fact supported by two records, not two facts.
    """
    return (
        m.entity_id or _norm(m.entity),
        _norm(m.attribute),
        _norm(m.value),
        _norm(m.context),
    )


def duplicate_key(m: Memory) -> tuple[str, str, str, str, str]:
    """Identity of a *record*: a fact plus the source that reported it.

    Two rows sharing this are the same statement ingested twice and are true
    duplicates. A second source for the same fact is corroboration and is kept.
    """
    return fact_key(m) + (_norm(m.source_name),)


@dataclass
class Candidate:
    memory: Memory
    reasons: list[str]
    semantic: float = 0.0
    slot: float = 0.0
    keyword: float = 0.0
    reliability: float = 0.0
    score: float = 0.0

    @property
    def memory_id(self) -> str:
        return self.memory.id


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _VALUE_TOKEN.findall(text or "") if len(t) > 1}


def build_embedding_text(entity: str, attribute: str, value: str,
                         context: str | None = None) -> str:
    parts = [f"{entity}", attribute, value]
    if context:
        parts.append(f"[{context}]")
    return " ".join(p for p in parts if p)


def retrieve(request: SearchRequest) -> tuple[list[RetrievedMemory], int]:
    """Context-aware retrieval used by POST /api/memories/search and the chat."""
    query_vec = embed_one(request.query)
    candidates = _gather(request, query_vec)
    scored: list[RetrievedMemory] = []

    # Which entity the question is about. Exact agreement is rewarded, anything
    # else is pushed down so unrelated entities stop crowding out the answer.
    target_eid = entity_id_of(request.entity) if request.entity else None
    if target_eid is None:
        target_eid = _best_mentioned_entity(request.query, candidates)

    for c in candidates:
        m = c.memory
        if not is_visible_at(m, request.as_of, request.include_historical):
            continue
        if request.entity and m.entity_id != entity_id_of(request.entity):
            continue
        if request.attribute and m.attribute.lower() != request.attribute.lower():
            continue
        if request.category and m.category != request.category:
            continue
        if request.context and (m.context or "").lower() != request.context.lower():
            continue
        prov = aggregate(m)
        c.reliability = prov.credibility

        entity_match = 1.0 if (target_eid and m.entity_id == target_eid) else 0.0
        c.score = (
            SEMANTIC_W * c.semantic
            + SLOT_W * c.slot
            + KEYWORD_W * c.keyword
            + RELIABILITY_W * c.reliability
            + ENTITY_W * entity_match
        )
        if entity_match:
            c.reasons.append("entity matches question")
        elif target_eid:
            c.score *= OFF_ENTITY_PENALTY
            c.reasons.append("different entity than asked about")
        if request.attribute and _norm(m.attribute) == _norm(request.attribute):
            c.score += 0.06
            c.reasons.append("attribute matches question")
        if request.context and (m.context or "").lower() == request.context.lower():
            c.score += 0.08
            c.reasons.append("context matches request")
        state = temporal_state(m, request.as_of)
        if state == "current":
            c.score += 0.05
        c.reasons.append(f"temporal state: {state}")
        if prov.reasons:
            c.reasons.extend(prov.reasons[:2])
        if c.score < MIN_SCORE:
            continue
        scored.append(
            RetrievedMemory(
                memory=m,
                score=round(c.score, 4),
                reason="; ".join(dict.fromkeys(c.reasons)),
                temporal_state=state,
            )
        )

    scored.sort(key=lambda r: r.score, reverse=True)
    scored = _drop_duplicate_facts(scored)
    return scored[: request.top_k], len(candidates)


def _best_mentioned_entity(query: str, candidates: list[Candidate]) -> str | None:
    """Entity named outright in the question, preferred over a mere semantic hit."""
    q = (query or "").lower()
    named = [
        c.memory.entity_id
        for c in candidates
        if c.memory.entity and c.memory.entity.lower() in q
    ]
    if not named:
        return None
    # Most frequent mention wins; ties resolved by the strongest slot signal.
    best = max(named, key=named.count)
    return best


def _drop_duplicate_facts(scored: list[RetrievedMemory]) -> list[RetrievedMemory]:
    """Keep the single best-scoring record per (fact, source).

    Two rows carrying the same entity/attribute/value/context *from the same
    source* are one statement ingested twice; showing both made answers repeat
    themselves. The strongest copy is kept so nothing is lost, and it records
    how many copies existed so the UI can say "duplicate records grouped".
    A second source reporting the same fact is corroboration and is kept.
    """
    best: dict[tuple, RetrievedMemory] = {}
    counts: dict[tuple, int] = {}
    for r in scored:
        k = duplicate_key(r.memory)
        counts[k] = counts.get(k, 0) + 1
        cur = best.get(k)
        if cur is None or r.score > cur.score:
            best[k] = r
    out: list[RetrievedMemory] = []
    for r in scored:
        k = duplicate_key(r.memory)
        if best[k] is not r:
            continue
        if counts[k] > 1:
            r.duplicate_count = counts[k]
            r.reason = f"{r.reason}; {counts[k]} duplicate records grouped"
        out.append(r)
    out.sort(key=lambda r: r.score, reverse=True)
    return out


def _gather(request: SearchRequest, query_vec: list[float]) -> list[Candidate]:
    """Union of semantic, slot and keyword candidates, deduplicated."""
    pool: dict[str, Candidate] = {}

    def put(m: Memory) -> Candidate:
        if m.id not in pool:
            pool[m.id] = Candidate(memory=m, reasons=[])
        return pool[m.id]

    # 1. semantic
    for m, emb in memory_repo.vector_candidates(request.user_id, query_vec, request.top_k * 3):
        c = put(m)
        c.semantic = max(c.semantic, cosine(query_vec, emb) if emb else 0.0)
        if c.semantic > settings.similarity_threshold:
            c.reasons.append(f"semantic similarity {c.semantic:.2f}")

    # 2. explicit slot
    if request.entity:
        for m in memory_repo.find_slot(
            request.user_id,
            entity_id_of(request.entity),
            request.attribute or "",
        ) if request.attribute else memory_repo.list(
            request.user_id, entity=request.entity, page_size=50
        )[0]:
            c = put(m)
            c.slot = 1.0 if request.attribute else 0.8
            c.reasons.append("entity/attribute slot match")

    # 3. entity/attribute mentioned inside the query text
    q_tokens = _tokens(request.query)
    for m in memory_repo.keyword_candidates(request.user_id, list(q_tokens), 40):
        c = put(m)
        m_tokens = _tokens(f"{m.entity} {m.attribute} {m.value}")
        overlap = len(q_tokens & m_tokens) / max(1, len(q_tokens | m_tokens))
        c.keyword = max(c.keyword, overlap)
        if overlap > 0.15:
            c.reasons.append(f"keyword overlap {overlap:.2f}")
        if m.entity.lower() in (request.query or "").lower():
            c.slot = max(c.slot, 0.9)
            c.reasons.append("entity named in query")

    # 4. same-slot memories for the best semantic hit (catches "current vs old")
    best = max(pool.values(), key=lambda c: c.semantic, default=None)
    if best and best.semantic >= settings.similarity_threshold:
        for m in memory_repo.find_slot(
            request.user_id, best.memory.entity_id, best.memory.attribute
        ):
            c = put(m)
            c.slot = max(c.slot, 0.85)
            c.reasons.append("same entity+attribute slot")

    # Fallback: if nothing semantic matched, score everything.
    if not pool:
        for m in memory_repo.list(request.user_id, page_size=200)[0]:
            c = put(m)
            c.semantic = cosine(query_vec, m.embedding or [])
            c.keyword = len(q_tokens & _tokens(m.text)) / max(1, len(q_tokens))
            c.reasons.append("broad scan")
    return list(pool.values())


# --------------------------------------------------------------------------- #
# Candidate gathering for conflict detection (pre-write)
# --------------------------------------------------------------------------- #
def candidates_for_conflict(
    user_id: str,
    entity: str,
    attribute: str,
    value: str,
    context: str | None,
    embedding_text: str,
) -> list[Memory]:
    """Everything that could possibly conflict with this new claim."""
    out: dict[str, Memory] = {}
    eid = entity_id_of(entity)

    # Same entity + same attribute: the strongest signal.
    for m in memory_repo.find_slot(user_id, eid, attribute):
        out[m.id] = m

    # Same entity, any attribute (catches attribute renames).
    for m in memory_repo.list(user_id, entity=entity, page_size=60)[0]:
        out.setdefault(m.id, m)

    # Semantic neighbours.
    vec = embed_one(embedding_text)
    for m, emb in memory_repo.vector_candidates(user_id, vec, settings.retrieval_top_k):
        sim = cosine(vec, emb) if emb else 0.0
        if sim >= settings.similarity_threshold:
            out.setdefault(m.id, m)

    # Keyword neighbours on the value.
    for m in memory_repo.keyword_candidates(user_id, list(_tokens(value)), 25):
        if m.entity_id == eid:
            out.setdefault(m.id, m)

    # Graph-linked memories.
    from app.stores.graph_store import get_graph_store

    for mid in get_graph_store().related_memories(user_id, eid, attribute)[:40]:
        if mid not in out:
            m = memory_repo.get(mid, user_id)
            if m:
                out[mid] = m

    return list(out.values())


def similarity(new_text: str, memory: Memory) -> float:
    a, b = embed_texts([new_text, memory.embedding_text or memory.text])
    return cosine(a, b)
