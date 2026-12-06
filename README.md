# MemoryMesh

**Conflict-aware long-term memory for AI agents.**

> **Project Author:** Ananya

MemoryMesh doesn't just store facts — it notices when new facts contradict old ones,
decides what to believe based on *where the claim came from*, keeps the full history,
and asks a human when it genuinely can't tell. Ask it a question and it tells you not
only the answer, but how confident it is and which sources are behind it.

```
"Server A runs Python 3.10."        →  stored
"Server A runs Python 3.12."        →  contradiction detected
                                      official docs say 3.12, deploy log says 3.12
                                      → 3.10 becomes historical, 3.12 is current
                                      → 3.10 is never deleted

Q: "What Python version does Server A use?"
A: Python 3.12            [Pending verification]
   2 unique facts · Official docs, Deploy log (0.95)
```

---

## What makes it different

| | Typical RAG memory | MemoryMesh |
|---|---|---|
| Contradictions | Newest wins silently | Detected, scored, and either auto-resolved or queued for review |
| Old facts | Overwritten or lost | Kept as `HISTORICAL`, queryable with *"as of <date>"* |
| Provenance | Ignored | Every claim carries source + reliability; drives the decision |
| Uncertainty | Confident hallucination | Explicit `AnswerStatus`: confirmed / pending / conflicting / historical |
| Auditability | None | Revisions, events, rejected-claim log, decision explanations |

---

## Quick start

### 1. Backend

```powershell
cd backend
python -m venv myenv
.\myenv\Scripts\Activate.ps1
pip install -r requirements.txt

Copy-Item .env.example .env       # optional — works with no keys at all
.\myenv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

Open <http://127.0.0.1:8000/docs> for the interactive API.

### 2. Frontend

```powershell
cd frontend
npm install
npm run dev
```

Open <http://localhost:5173>. Vite proxies `/api` to the backend, so no CORS setup
is needed in development.

### 3. Load the demo data

```powershell
cd backend
.\myenv\Scripts\python.exe -m app.seed.scenarios
```

Runs six scenarios (replacement, coexistence, modification, rejection, pending review,
temporal) and prints a pass/fail check for each. This is what populates the Conflict
Center and Memory Chat with something worth looking at.

> **No API keys required.** With an empty `.env` MemoryMesh runs fully offline using a
> deterministic mock LLM, hashing embeddings, SQLite and an embedded property graph.
> Add keys to upgrade quality — see [Providers](#providers).

---

## Providers

Everything is pluggable and degrades gracefully. `auto` picks the best available.

| Concern | Default | To enable | Env vars |
|---|---|---|---|
| LLM | mock (offline) | Gemini | `GEMINI_API_KEY`, `MM_GEMINI_MODEL` |
| Embeddings | hashing | sentence-transformers | `MM_EMBEDDING_PROVIDER=sentence-transformers`, optional `HF_API_KEY` |
| Vector store | ChromaDB (local) | — | `MM_CHROMA_ENABLED` |
| Graph | embedded | Neo4j | `MM_NEO4J_URI`, `MM_NEO4J_USER`, `MM_NEO4J_PASSWORD` |
| Database | SQLite | PostgreSQL | `MM_DATABASE_URL` |

`GET /api/health` reports which provider is actually active for each layer — check it
after changing `.env`.

For Neo4j (e.g. Aura) you need a **URI plus username and password**, not a single API
key:

```ini
MM_NEO4J_URI=neo4j+s://xxxxxxxx.databases.neo4j.io
MM_NEO4J_USER=neo4j
MM_NEO4J_PASSWORD=your-password
```

---

## How ingestion works

Every new fact runs through a LangGraph pipeline. Nothing is written until it has been
checked against what MemoryMesh already believes.

```mermaid
flowchart TD
    A[extract_memory] --> B[validate_memory]
    B -->|invalid| X[reject]
    B -->|valid| C[retrieve_related_memories]
    C --> D[detect_conflicts]
    D --> E[evaluate_temporal_validity]
    E --> F[evaluate_provenance]
    F --> G[resolve_conflict]
    G -->|needs a person| H[human_review]
    G -->|decided| I[update_memory_graph]
    H --> I
    I --> J[persist_memory]
    J --> K[index_memory]
    K --> L([done])
```

### Decision policy

`resolve()` compares the **credibility** of the new claim vs the existing memory —
source reliability, verification status, recency, corroboration.

| Situation | Decision | Effect |
|---|---|---|
| Same entity/attribute/value already live | `COEXIST` (duplicate) | Nothing stored |
| New claim clearly more credible | `REPLACE` | Old → `HISTORICAL`, new → `ACTIVE` |
| Existing memory is stale | `MODIFY` | Value corrected, revision bumped |
| Both can be true | `COEXIST` | Both `ACTIVE` |
| New claim is wrong | `REJECT` | Kept in audit log only |
| Credibility gap < `MM_CREDIBILITY_TIE_MARGIN` | `PENDING_REVIEW` | Queued for a human |

The tie margin is the honest part: when two sources are too close to call, MemoryMesh
refuses to guess and escalates instead of picking a winner.

---

## How retrieval works

`POST /api/memories/search` blends five explainable signals — every weight is a named
constant in [`retrieval.py`](backend/app/services/retrieval.py):

| Signal | Weight |
|---|---|
| Semantic similarity (vector) | 0.40 |
| Entity/attribute **slot** match | 0.28 |
| Exact entity agreement with the question | 0.25 |
| Keyword overlap | 0.12 |
| Source reliability | 0.10 |

Plus two guards: candidates about a *different* entity than the one asked about are
penalised ×0.40, and anything below `MIN_SCORE` is dropped rather than padding the list.
Duplicate records (same entity/attribute/value/context **and** same source) are
collapsed into one, with a count of how many were grouped.

### Answer status

The response carries a status so the UI never has to guess:

| Status | Meaning |
|---|---|
| `confirmed` | An active memory answers the slot; no competing value, no open conflict |
| `pending_verification` | Top claim is awaiting review, **or** that slot is still open in the Conflict Center |
| `conflicting` | Two or more settled memories disagree |
| `historical` | Only historical records matched, or an explicit *as of* query |
| `no_evidence` | Nothing relevant found — said plainly, never invented |

A claim awaiting human review is **never** presented as a confirmed fact, even when it
is the top hit.

---

## The app

| Page | What it's for |
|---|---|
| **Overview** | Memory/conflict counts, status mix, recent activity, things needing a decision |
| **Memory Explorer** | Filter and inspect every memory, its provenance and revisions |
| **Memory Graph** | Entity relationship graph with superseded chains |
| **Conflict Center** | Review contradictions and decide — see below |
| **Timeline** | Chronological change events |
| **Memory Chat** | Ask questions; get answers with status, evidence and reasoning |
| **Add Memory** | Ingest a fact and watch the full decision trail |
| **Settings** | API base, user, health |

### Resolving a conflict

**Conflict Center → Open → click a row →** the right panel shows both claims side by
side with reliability, source, verification and the resolution rationale. Then choose:

- **Replace with new** — accept the new claim; the old one becomes historical
- **Correct existing** — edit the existing memory to the new value
- **Keep both** — both claims are valid, keep them active
- **Reject new claim** — keep the existing memory; the claim stays in the audit record

Add a reviewer note (recorded for audit) and confirm. Historical records are never
deleted.

---

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/memories` | Add a memory and run conflict resolution |
| `GET` | `/api/memories` | List with filters |
| `GET` | `/api/memories/{id}` | Memory details |
| `GET` | `/api/memories/{id}/history` | Historical revisions |
| `GET` | `/api/memories/entities` | Distinct entity names |
| `GET` | `/api/memories/timeline` | Chronological change events |
| `GET` | `/api/memories/rejected` | Audit record of rejected claims |
| `POST` | `/api/memories/search` | Context-aware retrieval + answer |
| `GET` | `/api/conflicts` | List conflicts |
| `GET` | `/api/conflicts/{id}` | Conflict details |
| `POST` | `/api/conflicts/{id}/resolve` | Record a human decision |
| `GET` | `/api/graph` | Memory graph |
| `GET` | `/api/analytics` | Statistics |
| `GET` | `/api/health` | Provider + service health |
| `POST` | `/api/reconcile` | Repair secondary indexes after a partial failure |

Requests are scoped by the `X-User-Id` header. Set `MM_REQUIRE_AUTH=true` and a strong
`MM_API_KEY` before exposing anything beyond localhost.

---

## Project layout

```
backend/
  app/
    routes/        FastAPI endpoints (memories, conflicts, graph, health)
    workflow/      LangGraph ingestion pipeline
    services/      retrieval, chat, conflict detection & resolution, LLM, embeddings
    repositories/  persistence layer
    models/        SQLAlchemy tables
    schemas/       Pydantic API contracts
    stores/        vector + graph stores
    seed/          demo scenarios
  tests/           pytest suite
frontend/
  src/
    pages/         eight dashboard pages
    components/    shared UI
    api/           typed client + API contracts
docs/
  architecture.md  deeper design notes (gitignored)
```

---

## Development

```powershell
# backend
cd backend
.\myenv\Scripts\python.exe -m pytest tests -q

# frontend
cd frontend
npm run typecheck     # tsc --noEmit
npm run build         # typecheck + production build
```

The test suite runs offline against the mock LLM and hashing embeddings, so it needs
no keys and no network.

---

## Configuration reference

Set in `backend/.env` (see [`.env.example`](backend/.env.example)).

| Variable | Default | Meaning |
|---|---|---|
| `MM_DATA_DIR` | `./.memorymesh` | Where SQLite + ChromaDB data live |
| `MM_LLM_PROVIDER` | `auto` | `auto` \| `mock` \| `gemini` |
| `MM_EMBEDDING_PROVIDER` | `auto` | `auto` \| `sentence-transformers` \| `hashing` |
| `MM_EMBEDDING_MODEL` | `all-MiniLM-L6-v2` | HF model for embeddings |
| `MM_SIMILARITY_THRESHOLD` | `0.55` | Below this, candidates are ignored |
| `MM_RETRIEVAL_TOP_K` | `12` | Candidate pool size |
| `MM_MIN_SOURCE_RELIABILITY` | `0.35` | Sources below this are not trusted |
| `MM_CREDIBILITY_TIE_MARGIN` | `0.15` | Below this gap → human review |
| `MM_REQUIRE_AUTH` | `false` | Require `MM_API_KEY` |
| `MM_CORS_ORIGINS` | localhost dev origins | Allowed browser origins |

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `graph=embedded` but you configured Neo4j | You need URI + user + password, not an API key. Check `GET /api/health` |
| `llm=mock` but you set a Gemini key | `MM_LLM_PROVIDER` must be `auto` or `gemini`; restart to pick up `.env` |
| Frontend shows "Failed to fetch" | Backend not on 8000, or set `VITE_API_TARGET` / override the API base in Settings |
| Port 8000 already in use | `Get-NetTCPConnection -State Listen -LocalPort 8000` then `Stop-Process -Id <pid>` |
| ChromaDB PostHog telemetry error at startup | Harmless — telemetry upload failing in a restricted network; storage still works |
| Empty dashboard | Run `python -m app.seed.scenarios` |

---

## Design notes

- **Nothing is deleted.** Superseded facts become `HISTORICAL`; rejected claims go to a
  separate audit record. The past stays queryable.
- **Explainable by default.** Every decision stores an explanation, every retrieved
  memory carries a reason, and the Chat UI can show the raw retrieval trace.
- **Two identity keys, on purpose.** Evidence is grouped by
  (entity, attribute, value, context); duplicates additionally require the same
  *source*. Two sources agreeing on one fact is corroboration, not a duplicate.
- **Honest uncertainty.** A low credibility gap escalates to a human rather than
  inventing confidence.

See [`docs/architecture.md`](docs/architecture.md) for the full layering, data model
and state-machine detail.
