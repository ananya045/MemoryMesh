"""LLM abstraction.

Providers: Gemini and a deterministic Mock provider used when no API key is
configured (or MM_LLM_PROVIDER=mock). Every provider returns *validated*
Pydantic objects - raw LLM text is never trusted or stored directly.

The mock provider is rule-based and deterministic so the whole platform,
including all six demonstration scenarios and the evaluation suite, runs and is
testable without network access.
"""
from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Any, Optional

from app.config import settings
from app.logging_conf import get_logger
from app.schemas.memory import (
    ConflictSignal,
    ConflictType,
    ExtractedMemory,
    Memory,
    ResolutionDecision,
    SourceInfo,
    SourceType,
)

logger = get_logger(__name__)


class LLMUnavailable(RuntimeError):
    pass


class BaseLLM(ABC):
    name: str = "base"

    @abstractmethod
    def complete_json(self, system: str, user: str, schema_hint: str) -> dict:
        """Return a JSON object parsed from the model output."""

    # ---- high level tasks (default implementations use complete_json) ----
    def extract(self, text: str, default_source: SourceInfo) -> Optional[ExtractedMemory]:
        return None

    def classify_conflict(
        self, new: ExtractedMemory, existing: Memory
    ) -> tuple[list[ConflictSignal], str]:
        return [], ""

    def decide(
        self, new: ExtractedMemory, candidates: list[Memory], signals: list[ConflictSignal]
    ) -> tuple[Optional[ResolutionDecision], str]:
        return None, ""

    def answer(self, question: str, context: list[Memory]) -> tuple[str, str]:
        return "", ""


# --------------------------------------------------------------------------- #
# Real providers
# --------------------------------------------------------------------------- #
class GeminiLLM(BaseLLM):
    name = "gemini"

    def __init__(self) -> None:
        import google.generativeai as genai

        genai.configure(api_key=settings.gemini_api_key)
        self._model = genai.GenerativeModel(
            settings.gemini_model,
            generation_config=genai.GenerationConfig(
                response_mime_type="application/json", temperature=0.1
            ),
        )

    def complete_json(self, system: str, user: str, schema_hint: str) -> dict:
        try:
            resp = self._model.generate_content(
                f"{system}\n\nReturn JSON matching this schema:\n{schema_hint}\n\nInput:\n{user}",
                request_options={"timeout": settings.llm_timeout_seconds},
            )
            return _parse_json(resp.text)
        except Exception as exc:
            raise LLMUnavailable(f"gemini: {exc}") from exc


def _parse_json(raw: str) -> dict:
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            raise LLMUnavailable("model returned no JSON")
        data = json.loads(m.group(0))
    if not isinstance(data, dict):
        raise LLMUnavailable("model did not return a JSON object")
    return data


# --------------------------------------------------------------------------- #
# Deterministic mock provider
# --------------------------------------------------------------------------- #
_VALUE_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:uses?|using|running|on|version|set to|is)\s+([A-Za-z][\w.+-]*)", re.I), "value"),
]

_CONNECTOR = re.compile(
    r"\b(?:uses|using|use|running|runs|is|are|migrated to|moved to|upgraded to|"
    r"switched to|changed to|migrating to|set to|has|was|will be|scheduled for|deadline is|due)\b",
    re.I,
)


class MockLLM(BaseLLM):
    """Rule-based, fully deterministic. Never fabricates a decision it cannot
    justify from the structured inputs it was given."""

    name = "mock"

    def complete_json(self, system: str, user: str, schema_hint: str) -> dict:
        """Deterministic JSON responses derived only from the input text.

        The mock never invents facts: it mirrors the rule parser for extraction
        and declines (valid=false) when nothing checkable is present.
        """
        from app.services.extraction import rule_extract

        claim = rule_extract(user or "", SourceInfo())
        if claim is None:
            return {"valid": False, "reason": "no checkable factual claim in input"}
        return {
            "valid": True,
            "entity": claim.entity,
            "attribute": claim.attribute,
            "value": claim.value,
            "context": claim.context,
            "category": claim.category,
            "confidence": claim.confidence,
            "valid_from": claim.valid_from.isoformat() if claim.valid_from else None,
            "valid_until": claim.valid_until.isoformat() if claim.valid_until else None,
            "reason": None,
        }

    # -- extraction -------------------------------------------------------
    def extract(self, text: str, default_source: SourceInfo) -> Optional[ExtractedMemory]:
        from app.services.extraction import rule_extract

        return rule_extract(text, default_source)

    # -- conflict classification -----------------------------------------
    def classify_conflict(
        self, new: ExtractedMemory, existing: Memory
    ) -> tuple[list[ConflictSignal], str]:
        return [], ""

    def decide(
        self, new: ExtractedMemory, candidates: list[Memory], signals: list[ConflictSignal]
    ) -> tuple[Optional[ResolutionDecision], str]:
        return None, ""

    def answer(self, question: str, context: list[Memory]) -> tuple[str, str]:
        if not context:
            return "", "No stored memory matches this question."
        top = context[0]
        parts = [f"{top.entity} {top.attribute}: {top.value}"]
        if top.context:
            parts.append(f"(context: {top.context})")
        parts.append(f"[source: {top.source_name}, reliability {top.source_reliability:.2f}]")
        if len(context) > 1:
            return " | ".join(parts), (
                f"{len(context) - 1} other related memories were retrieved; "
                "review them if this answer seems incomplete."
            )
        return " ".join(parts), None


# --------------------------------------------------------------------------- #
# Provider selection
# --------------------------------------------------------------------------- #
_llm: BaseLLM | None = None
_llm_name: str = ""


def _build() -> BaseLLM:
    wanted = settings.llm_provider
    if wanted in ("auto", "gemini") and settings.gemini_api_key:
        try:
            return GeminiLLM()
        except Exception as exc:
            if wanted == "gemini":
                raise
            logger.warning("Gemini init failed (%s); falling back to mock", exc)
    if wanted == "gemini":
        raise LLMUnavailable(
            "LLM provider 'gemini' was requested but no API key is configured. "
            "Set GEMINI_API_KEY in backend/.env, or set MM_LLM_PROVIDER=mock for "
            "deterministic offline mode."
        )
    return MockLLM()


def get_llm() -> BaseLLM:
    global _llm, _llm_name
    if _llm is None:
        _llm = _build()
        _llm_name = _llm.name
        logger.info(
            "LLM provider active",
            extra={"event": "llm_init", "node": _llm.name},
        )
    return _llm


def active_llm_name() -> str:
    get_llm()
    return _llm_name


def reset_llm() -> None:
    """Used by tests to force provider re-selection."""
    global _llm, _llm_name
    _llm, _llm_name = None, ""
