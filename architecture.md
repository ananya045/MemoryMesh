# MemoryMesh — Architecture

Conflict-aware long-term AI memory platform. Memories are extracted from natural
language, validated, retrieved, conflict-checked, temporally reasoned about, and
resolved as **REPLACE / MODIFY / COEXIST / REJECT / PENDING_REVIEW**.

- Monorepo: [`backend/`](../backend) (FastAPI) + [`frontend/`](../frontend) (React + Vite)
- Runs **fully offline** by default — deterministic mock LLM, embedded graph store, SQLite, ChromaDB.
- Real databases (PostgreSQL, Neo4j) and the real LLM (Gemini) are used automatically when configured.

---

## 1. High-level view

```mermaid
flowchart LR
    subgraph FE["Frontend — React 18 + Vite (port 5173)"]
        P[Pages: Overview, Explorer, Graph,<br/>Conflicts, Timeline, Chat, Add, Settings]
        C["api/client.ts<br/>X-User-Id header + API base"]
        P --> C
    end

    subgraph BE["Backend — FastAPI (port 8000)"]
        R["Routes<br/>/api/memories, /api/*"]
        W["LangGraph ingestion workflow<br/>workflow/memory_workflow.py"]
        S["Services<br/>extraction, validation, retrieval,<br/>conflict detection/resolution,<br/>temporal, provenance, chat"]
        LLM["LLM provider<br/>gemini / mock"]
        EMB["Embeddings<br/>sentence-transformers / hashing"]
        REPO["Repositories<br/>memory_repo, conflict_repo"]
    end

    subgraph ST["Storage"]
        DB[("SQLite / PostgreSQL<br/>SQLAlchemy")]
        VS[("ChromaDB<br/>vector store")]
        GS[("Embedded graph / Neo4j")]
    end

    C -->|"/api proxy (Vite) or VITE_API_BASE"| R
    R --> W --> S
    S --> LLM
    S --> EMB
    S --> REPO
    REPO --> DB
    S --> VS
    S --> GS
```

During development the Vite dev server proxies `/api` to `http://127.0.0.1:8000`
(see [`vite.config.ts`](../frontend/vite.config.ts)), so requests are same-origin and
CORS is not involved. `VITE_API_BASE` (or the Settings page) overrides the base URL.

---

## 2. Backend layout

```
backend/
  app/
    main.py              FastAPI app, CORS, request-logging middleware, startup wiring
    config.py            Settings (pydantic-settings, env prefix MM_, reads .env)
    deps.py              Auth (optional API key) + X-User-Id resolution
    logging_conf.py      JSON log formatter
    routes/
      memories.py        /api/memories — ingest, list, detail, history, search, timeline, rejected, entities
      system.py          /api — conflicts (+resolve), graph, analytics, health, reconcile
    workflow/
      memory_workflow.py LangGraph state machine for ingestion (the core pipeline)
    services/
      extraction.py      NL text -> ExtractedMemory (rules first, LLM assist)
      validation.py      Schema/semantic sanity checks before anything is stored
      retrieval.py       Vector + lexical candidate retrieval, conflict candidate lookup
      conflict_detection.py  Find competing claims, classify contradiction kind
      temporal.py        Valid time vs. transaction time, overlap/lateness comparison
      provenance.py      Source reliability + credibility scoring and comparison
      conflict_resolution.py  Decide REPLACE/MODIFY/COEXIST/REJECT/PENDING_REVIEW + apply
      graph_update.py    Index/supersede/contradict/derive/support edges
      chat.py            Question answering over memory ("as of" parsing, composition)
      embeddings.py      sentence-transformers (HF token optional) with hashing fallback
      llm/provider.py    BaseLLM + GeminiLLM / MockLLM, auto selection
    stores/
      vector_store.py    ChromaDB wrapper (with in-memory fallback behaviour)
      graph_store.py     EmbeddedGraphStore and Neo4jGraphStore
    models/
      database.py        Engine/session factory, init_db, ping_database
      db.py              ORM tables
    repositories/
      memory_repository.py  MemoryRepository + ConflictRepository (all DB access)
    schemas/
      memory.py          Pydantic models + enums (single source of API contract)
    seed/
      scenarios.py       6 demonstration scenarios (REPLACE/COEXIST/MODIFY/REJECT/PENDING_REVIEW/temporal)
  tests/
  requirements.txt
```

### Layering rules

| Layer | May depend on | Never depends on |
|---|---|---|
| `routes` | `schemas`, `deps`, `workflow`, `repositories`, `services` | `models.db` directly |
| `workflow` | `services`, `repositories`, `stores` | `routes`, FastAPI |
| `services` | `schemas`, `repositories`, `stores`, other services | `routes` |
| `repositories` | `models/db.py`, `models/database.py`, `schemas` | `routes`, `services` |

Persistence is only touched through [`memory_repository.py`](../backend/app/repositories/memory_repository.py),
which keeps the workflow testable against SQLite.

---

## 3. Data model

Tables in [`models/db.py`](../backend/app/models/db.py):

| Table | Purpose |
|---|---|
| `MemoryRow` | The memory itself: entity, attribute, value, context, category, status, confidence, valid_from/valid_until, recorded time, source, embedding reference, revision counter |
| `MemoryRevisionRow` | Immutable revision history — superseded values are never deleted |
| `ConflictRow` | Detected contradiction between a new claim and an existing memory, with review status |
| `RejectedClaimRow` | Audit trail of claims that were rejected |
| `IngestionRow` | One row per ingestion request; supports idempotency keys and stage tracing |
| `GraphEdgeRow` | Property-graph edges when running on the embedded store |
| `EventRow` | Append-only change log powering the Timeline view |

Two clocks are stored separately on every memory:

- **valid time** — `valid_from` / `valid_until`: when the fact was true in the world
- **transaction time** — recorded/created timestamps: when the system learned it

This split is what makes "what did we believe on <date>?" queries possible
([`services/temporal.py`](../backend/app/services/temporal.py)).

Every row is scoped by `user_id`, so a single deployment serves isolated workspaces.

---

## 4. Ingestion pipeline (the heart of the system)

[`workflow/memory_workflow.py`](../backend/app/workflow/memory_workflow.py) compiles a
LangGraph `StateGraph` over an `IngestionState` dict. `run_ingestion()` is the single
entry point used by `POST /api/memories` and by the conflict-resolution re-runs.

```mermaid
stateDiagram-v2
    [*] --> extract_memory
    extract_memory --> validate_memory
    validate_memory --> retrieve_related_memories: valid
    validate_memory --> persist_memory: abort
    retrieve_related_memories --> detect_conflicts
    detect_conflicts --> evaluate_temporal_validity
    evaluate_temporal_validity --> evaluate_provenance
    evaluate_provenance --> resolve_conflict
    resolve_conflict --> human_review: ambiguous
    resolve_conflict --> update_memory_graph: decided
    resolve_conflict --> persist_memory: abort
    human_review --> update_memory_graph
    update_memory_graph --> persist_memory
    persist_memory --> index_memory
    index_memory --> [*]
```

| Node | Responsibility |
|---|---|
| `extract_memory` | Text → `ExtractedMemory`. Rule-based extractor first; LLM used when available/enabled. Explicit request `overrides` win. |
| `validate_memory` | Reject malformed/empty claims early (`route_after_validate` → abort). |
| `retrieve_related_memories` | Vector + lexical candidates for the same fact slot (entity/attribute/context). |
| `detect_conflicts` | Compare against candidates, classify kind (version change, boolean flip, numeric change, partial correction, different values). |
| `evaluate_temporal_validity` | Decide whether claims can coexist by time; detect late-arriving facts. |
| `evaluate_provenance` | Score source reliability and credibility of both sides. |
| `resolve_conflict` | Apply the decision policy; ambiguous credibility → `PENDING_REVIEW`. |
| `human_review` | Queue a conflict for a human in the Conflict Center. |
| `update_memory_graph` | Write/supersede/contradict/derive/support edges. |
| `persist_memory` | Commit memories, revisions, conflicts, rejected claims, events. |
| `index_memory` | Upsert embeddings into the vector store. |

`stages` are recorded at every node, which is what the Add Memory page streams back
as a step-by-step trace.

### Decision policy

```mermaid
flowchart TD
    A[New claim] --> B{Conflicting<br/>memory found?}
    B -- no --> C[Store as new active memory]
    B -- yes --> D{Different context<br/>or non-overlapping time?}
    D -- yes --> E[COEXIST<br/>both stay active]
    D -- no --> F{Numeric / partial<br/>correction?}
    F -- yes --> G[MODIFY<br/>update value, keep history]
    F -- no --> H{Credibility gap ><br/>tie margin?}
    H -- "new side clearly stronger" --> I[REPLACE<br/>old becomes historical]
    H -- "new side clearly weaker" --> J[REJECT<br/>audit the loser]
    H -- "too close to call" --> K[PENDING_REVIEW<br/>queue for human]
```

Key knobs live in [`config.py`](../backend/app/config.py): `MM_SIMILARITY_THRESHOLD`
(0.55) decides what counts as the same fact slot, `MM_CREDIBILITY_TIE_MARGIN` (0.15)
controls how reluctant the resolver is about picking a winner, and
`MM_MIN_SOURCE_RELIABILITY` (0.35) filters out untrustworthy sources.

Nothing is ever hard-deleted: `REPLACE` marks the old memory historical and appends a
revision, `REJECT` keeps the loser in `RejectedClaimRow`, and `PENDING_REVIEW` preserves
both claims until a human decides via `POST /api/conflicts/{id}/resolve`.

---

## 5. Retrieval & chat

[`services/retrieval.py`](../backend/app/services/retrieval.py) blends five signals —
semantic similarity (ChromaDB), entity/attribute **slot** match, keyword overlap,
source reliability, and **exact entity agreement with the question** — then filters by
temporal visibility. Ranking is deliberately explainable: every weight is a named
module constant, and each surviving candidate carries a human-readable `reason`.

Two guards keep the result set honest:

- `OFF_ENTITY_PENALTY` demotes memories about an entity other than the one asked
  about, so a semantically similar fact about `Cache Cluster` can no longer outrank
  the `Server A` fact the question actually wanted.
- `MIN_SCORE` drops noise instead of padding the list up to `top_k`.
- `_drop_duplicate_facts` collapses records that repeat the same
  entity/attribute/value/context **from the same source**. A second source for the
  same fact is corroboration and is deliberately kept.

[`services/chat.py`](../backend/app/services/chat.py) builds on it:

1. Parse an "as of <date>" phrase out of the question → switches to historical mode.
2. Guess the target entity from the question against known entities.
3. Retrieve visible memories (current or as-of).
4. `group_evidence` collapses repeated records into one `EvidenceGroup` per distinct
   fact, merging their sources and counting how many duplicates were grouped.
5. Compose an answer that states each distinct fact **exactly once**, grounded only in
   retrieved memories.
6. Label the answer with an `AnswerStatus`.

### Answer status

`AnswerStatus` is returned in the API payload so the UI labels certainty instead of
making the reader infer it from prose:

| Status | When |
|---|---|
| `confirmed` | An active memory answers the slot, no competing value, no open conflict |
| `pending_verification` | The top claim is `pending_review`, **or** the Conflict Center still holds that entity/attribute slot open |
| `conflicting` | Two or more settled current memories give different values |
| `historical` | Only historical records matched, or an explicit `as_of` query |
| `no_evidence` | Nothing relevant found — stated plainly, never invented |

The rule that matters: **a claim awaiting human review is never presented as a
confirmed fact**, even when it is the top-scoring hit.

`POST /api/memories/search` exposes this to the Memory Chat page, which renders the
status pill, the headline value, grouped evidence, and deep links to Memory History
and the Conflict Center.

---

## 6. Pluggable providers

| Concern | Default (offline) | Production option | Selected by |
|---|---|---|---|
| LLM | `MockLLM` — deterministic, used by tests | Gemini | `MM_LLM_PROVIDER=auto` picks Gemini if `GEMINI_API_KEY` is set, else mock |
| Embeddings | hashing fallback | `sentence-transformers` (`all-MiniLM-L6-v2`) | `MM_EMBEDDING_PROVIDER`; `HF_API_KEY` for gated/private models |
| Metadata DB | SQLite under `MM_DATA_DIR` | PostgreSQL | `MM_DATABASE_URL` |
| Graph | `EmbeddedGraphStore` (SQLite-backed edges) | Neo4j | `MM_NEO4J_URI` + user/password |
| Vectors | ChromaDB persistent client | — | `MM_CHROMA_ENABLED` |

`GET /api/health` reports the active choice for each plus live reachability, which the
frontend shows as the health dot in the header.

---

## 7. API surface

| Method & path | Purpose |
|---|---|
| `POST /api/memories` | Ingest a statement → runs the full workflow, returns decision + trace |
| `GET /api/memories` | Paginated list with entity/attribute/category/status/context/search filters |
| `GET /api/memories/{id}` | Single memory |
| `GET /api/memories/{id}/history` | Revision chain |
| `POST /api/memories/search` | Context-aware retrieval / chat answering |
| `GET /api/memories/entities` | Distinct entity names (autocomplete, graph seeding) |
| `GET /api/memories/timeline` | Chronological change events |
| `GET /api/memories/rejected` | Rejected-claim audit log |
| `GET /api/conflicts` · `GET /api/conflicts/{id}` | Open/resolved conflicts and detail |
| `POST /api/conflicts/{id}/resolve` | Human decision on a pending conflict |
| `GET /api/graph` | Nodes + edges for the Memory Graph page |
| `GET /api/analytics` | Counts and decision mix for Overview |
| `GET /api/health` | Service + storage health |
| `POST /api/reconcile` | Rebuild secondary indexes after a partial failure |

Auth: `X-User-Id` selects the workspace (always enforced). `MM_REQUIRE_AUTH=true` plus
`MM_API_KEY` adds a static machine key.

---

## 8. Frontend

React 18 + TypeScript + Vite, Tailwind CSS, `react-router-dom`, `reactflow` for the
graph, `recharts` for analytics.

```
frontend/src/
  App.tsx            Shell: sidebar nav, header, health dot, user switcher, theme toggle
  api/client.ts      Typed fetch wrapper; injects X-User-Id; API base from localStorage → VITE_API_BASE → /api
  api/types.ts       Mirrors backend Pydantic schemas
  lib/               hooks, formatting, graph layout, theme
  components/        ui primitives, icons
  pages/             Overview, MemoryExplorer, MemoryGraph, ConflictCenter, Timeline, Chat, AddMemory, Settings
```

The frontend holds no business logic — every decision comes from the backend workflow,
so the UI is a thin, honest view of what the resolver did and why.

---

## 9. Running it

```powershell
# Backend (http://127.0.0.1:8000, docs at /docs)
cd backend
.\myenv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# Frontend (http://localhost:5173)
cd frontend
npm install
npm run dev

# Tests / demo scenarios
cd backend
.\myenv\Scripts\python.exe -m pytest
```

`backend/seed/scenarios.py` exercises all six behaviours (replacement, coexistence,
modification, rejection, pending review, temporal reasoning) and is the quickest way to
sanity-check a change to the resolver.

---

## 10. Design notes & trade-offs

- **Rules before LLM.** Extraction works without any API key, so behaviour is
  deterministic and testable; the LLM only augments when available.
- **Explainability over cleverness.** Every ingestion returns the stage trace, the
  conflicting memory ids, and a human-readable explanation. Conflicts are first-class
  rows, not log lines.
- **Never destroy, always supersede.** History is retained so temporal queries and audit
  both work; storage cost is accepted deliberately.
- **Graceful degradation.** Neo4j/PostgreSQL/Chroma/real LLM are all optional; the app
  stays fully functional offline, which is why local dev needs no infrastructure.
- **Idempotency.** `idempotency_key` on ingestion prevents duplicate memories on client
  retries (`idempotent_replay` in the response).
- **Duplicates are refused, not stored.** `resolve()` short-circuits when a live memory
  already carries the exact entity/attribute/value/context. The earlier check required
  *every* candidate analysis to be a duplicate, so restating a fact always created a
  second row whenever any historical memory shared the slot — which is exactly how the
  demo data ended up with `Python 3.12` twice.
- **Known noise.** ChromaDB's PostHog telemetry logs a `capture() takes 1 positional
  argument` error at startup. It is harmless and unrelated to app behaviour.
