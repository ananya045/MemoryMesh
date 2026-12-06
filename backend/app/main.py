"""MemoryMesh FastAPI application."""
from __future__ import annotations

import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.logging_conf import configure_logging, get_logger
from app.models.database import init_db
from app.routes import memories, system

configure_logging(settings.debug)
logger = get_logger("memorymesh")

app = FastAPI(
    title="MemoryMesh API",
    description=(
        "Conflict-aware long-term AI memory. Memories are extracted, validated, "
        "retrieved, conflict-checked, temporally reasoned about, and resolved as "
        "REPLACE / MODIFY / COEXIST / REJECT / PENDING_REVIEW."
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_origin_regex=settings.cors_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_logging(request: Request, call_next):
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            "Unhandled error", extra={"event": "http_error", "node": request.url.path}
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error. Check server logs for details."},
        )
    elapsed = (time.perf_counter() - start) * 1000
    if request.url.path.startswith("/api"):
        logger.info(
            "%s %s -> %s (%.1fms)",
            request.method,
            request.url.path,
            response.status_code,
            elapsed,
            extra={"event": "http"},
        )
    return response


@app.on_event("startup")
def _startup() -> None:
    init_db()
    from app.services.embeddings import active_provider_name
    from app.services.llm import active_llm_name
    from app.stores.graph_store import get_graph_store
    from app.stores.vector_store import get_vector_store

    get_graph_store()
    get_vector_store()
    try:
        llm = active_llm_name()
    except Exception as exc:
        llm = f"unavailable ({exc})"
    logger.info(
        "MemoryMesh ready",
        extra={
            "event": "startup",
            "node": (
                f"llm={llm} embeddings={active_provider_name()} "
                f"vector={get_vector_store().backend} graph={get_graph_store().backend}"
            ),
        },
    )


app.include_router(memories.router)
app.include_router(system.router)


@app.get("/", include_in_schema=False)
def root() -> dict:
    return {
        "name": settings.app_name,
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/api/health",
    }
