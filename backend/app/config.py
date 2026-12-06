"""Application settings loaded from environment variables / .env file."""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="MM_",
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = "MemoryMesh"
    environment: str = "development"
    debug: bool = False

    # ---- Storage -------------------------------------------------------
    # Leave DATABASE_URL empty to use the bundled SQLite database.
    database_url: str = Field(
        default="",
        validation_alias=AliasChoices("MM_DATABASE_URL", "DATABASE_URL"),
    )
    data_dir: str = "./.memorymesh"

    # Neo4j / PostgreSQL are optional. When unset (or unreachable) the
    # application transparently uses its embedded property graph store and
    # SQLite metadata database so the product is fully functional offline.
    neo4j_uri: str = ""
    neo4j_user: str = ""
    neo4j_password: str = ""
    neo4j_database: str = "neo4j"

    # ---- Vector / embeddings ------------------------------------------
    chroma_enabled: bool = True
    embedding_provider: Literal["auto", "sentence-transformers", "hashing"] = "auto"
    embedding_model: str = "all-MiniLM-L6-v2"
    # Optional Hugging Face token - only needed for gated/private embedding models.
    hf_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("MM_HF_API_KEY", "HF_API_KEY", "HF_TOKEN", "HG_API_KEY"),
    )

    # ---- LLM -----------------------------------------------------------
    llm_provider: Literal["auto", "mock", "gemini"] = Field(
        default="auto",
        validation_alias=AliasChoices("MM_LLM_PROVIDER", "LLM_PROVIDER"),
    )
    gemini_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("MM_GEMINI_API_KEY", "GEMINI_API_KEY"),
    )
    gemini_model: str = "gemini-2.0-flash"
    llm_timeout_seconds: int = 45
    llm_max_retries: int = 2

    # ---- Behaviour -----------------------------------------------------
    # Similarity threshold above which two memories are considered candidates
    # for the same "fact slot".
    similarity_threshold: float = Field(0.55, ge=0.0, le=1.0)
    retrieval_top_k: int = Field(12, ge=1, le=100)
    min_source_reliability: float = Field(0.35, ge=0.0, le=1.0)
    # When the gap between two competing claims' reliability scores is smaller
    # than this, the resolver refuses to pick a winner -> PENDING_REVIEW.
    credibility_tie_margin: float = Field(0.15, ge=0.0, le=1.0)

    # ---- Auth ----------------------------------------------------------
    # Static API key for machine access. When empty, auth is disabled
    # (single-user local mode) but user isolation via X-User-Id is enforced.
    api_key: str = ""
    require_auth: bool = False

    cors_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,"
        "http://localhost:5174,http://127.0.0.1:5174,"
        "http://localhost:5175,http://127.0.0.1:5175"
    )

    # Vite takes the next free port when 5173 is busy, so accept any local
    # dev-server origin by default. Set MM_CORS_ALLOW_LOCAL=false to lock down.
    cors_allow_local: bool = True

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def cors_origin_regex(self) -> str | None:
        if not self.cors_allow_local:
            return None
        return r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        from pathlib import Path

        path = Path(self.data_dir).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{(path / 'memorymesh.db').as_posix()}"

    @property
    def use_neo4j(self) -> bool:
        return bool(self.neo4j_uri)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
