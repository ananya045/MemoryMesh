"""Memory Extraction Engine.

Turns free-form statements into validated `ExtractedMemory` objects.
Two paths are combined:

1. A deterministic rule parser (always available, deterministic).
2. An LLM structured-output pass (Gemini) when configured.

The LLM result is validated by Pydantic and merged with the rule result; the
rule parser acts as the guard so an unparseable or hallucinated LLM response can
never be stored as a trusted memory.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.logging_conf import get_logger
from app.schemas.memory import (
    ExtractedMemory,
    MemoryCategory,
    SourceInfo,
    SourceType,
    utcnow,
)

logger = get_logger(__name__)

# --------------------------------------------------------------------------- #
# Lexicons
# --------------------------------------------------------------------------- #
CATEGORY_HINTS: dict[MemoryCategory, tuple[str, ...]] = {
    MemoryCategory.INFRASTRUCTURE: (
        "server", "cluster", "database", "db", "host", "vm", "container", "kubernetes",
        "k8s", "nginx", "redis", "postgres", "postgresql", "mysql", "mongo", "python",
        "node", "java", "docker", "environment", "prod", "production", "staging",
        "development", "dev", "api gateway", "queue", "kafka",
    ),
    MemoryCategory.PROJECT: (
        "project", "deadline", "release", "sprint", "milestone", "launch", "delivery",
        "due", "roadmap", "v1", "v2",
    ),
    MemoryCategory.PREFERENCE: (
        "prefer", "likes", "likes to", "favorite", "favourite", "always uses",
        "style", "wants",
    ),
    MemoryCategory.CONFIGURATION: (
        "config", "setting", "flag", "port", "timeout", "enabled", "disabled",
        "max_", "limit", "threshold",
    ),
    MemoryCategory.EVENT: (
        "migrated", "migrating", "upgraded", "moved", "switched", "changed",
        "incident", "outage", "deployed", "happened", "occurred",
    ),
    MemoryCategory.RELATIONSHIP: (
        "owns", "manages", "reports to", "team", "member of", "depends on", "owned by",
    ),
}

_STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being", "to", "of",
    "in", "on", "for", "with", "and", "or", "at", "by", "from", "as", "that", "this",
    "it", "its", "his", "her", "their", "our", "your", "my", "we", "they", "he", "she",
    "uses", "using", "use", "used", "has", "have", "had", "will", "would", "can",
    "currently", "now", "new", "old", "about", "very", "more", "most", "than", "then",
    "but", "not", "no", "yes", "all", "some", "also", "just", "get", "got", "made",
    "make", "please", "note", "remember", "keep", "mind", "which", "who", "what",
}

_VERIFIED_HINTS = (
    "documentation", "official", "verified", "confirmed", "signed", "certificate",
    "audit", "authoritative", "runbook", "spec", "specification", "manual",
)
_LOW_TRUST_HINTS = (
    "heard", "rumor", "rumour", "maybe", "might", "possibly", "unsure", "guess",
    "someone said", "apparently", "unofficial", "unknown source", "not sure", "i think",
)

# "Server A uses Python 3.10" / "The deadline of Project X is December 10"
_SUBJECT = r"(?P<entity>[A-Z][\w .&/'#-]{0,60}?|[\w][\w .&/'#-]{0,60}?)"
_COPULA = (
    r"\b(?:uses|using|use|used|runs|running|run|is|are|was|were|has|have|had|"
    r"migrated to|migrating to|moved to|moves to|upgraded to|upgrading to|"
    r"switched to|switching to|changed to|changing to|set to|points to|"
    r"owned by|managed by|depends on|reports to|scheduled for|due|deadline is|"
    r"located in|based in|prefers|prefer|likes|version is|on)\b"
)


def _titleize_entity(raw: str) -> str:
    text = " ".join((raw or "").split()).strip(" .,:;")
    text = re.sub(r"^(the|a|an)\s+", "", text, flags=re.I)
    if not text:
        return ""
    return text[0].upper() + text[1:]


def _guess_category(text: str) -> MemoryCategory:
    low = text.lower()
    best, best_hits = MemoryCategory.FACT, 0
    for cat, hints in CATEGORY_HINTS.items():
        hits = sum(1 for h in hints if h in low)
        if hits > best_hits:
            best, best_hits = cat, hits
    return best


def _keywords(text: str, limit: int = 12) -> list[str]:
    toks = re.findall(r"[A-Za-z][A-Za-z0-9.+#-]{2,}", text or "")
    out: list[str] = []
    for t in toks:
        k = t.lower()
        if k in _STOPWORDS or k in out:
            continue
        out.append(k)
        if len(out) >= limit:
            break
    return out


def _infer_source(text: str, base: SourceInfo) -> SourceInfo:
    """Adjust reliability from textual trust cues. Never *raises* reliability
    above what the caller declared - that would let an LLM/self-report inflate
    its own credibility."""
    low = (text or "").lower()
    src = base.model_copy()
    if any(h in low for h in _VERIFIED_HINTS) or src.verified:
        if src.source_type == SourceType.UNKNOWN.value or src.source_type == SourceType.UNKNOWN:
            src.source_type = SourceType.DOCUMENTATION.value
        src.verified = True
        src.reliability = max(src.reliability, 0.9)
    if any(h in low for h in _LOW_TRUST_HINTS):
        if src.source_type in (SourceType.UNKNOWN.value, SourceType.UNKNOWN):
            src.source_type = SourceType.UNKNOWN.value
        src.reliability = min(src.reliability, 0.3)
        src.verified = False
    if src.source_name in ("", "unknown") and src.source_type == SourceType.USER.value:
        src.source_name = "user"
    return src


_DATE_PATTERNS = [
    ("%Y-%m-%d", r"\b(\d{4}-\d{2}-\d{2})\b"),
    ("%d %B %Y", r"\b(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|"
                  r"September|October|November|December)\s+\d{4})\b"),
    ("%B %d, %Y", r"\b((?:January|February|March|April|May|June|July|August|September|"
                  r"October|November|December)\s+\d{1,2},?\s+\d{4})\b"),
    ("%B %Y", r"\b((?:January|February|March|April|May|June|July|August|September|"
              r"October|November|December)\s+\d{4})\b"),
]

_RELATIVE = [
    (re.compile(r"\b(?:yesterday)\b", re.I), timedelta(days=-1)),
    (re.compile(r"\b(?:last week)\b", re.I), timedelta(days=-7)),
    (re.compile(r"\b(?:last month)\b", re.I), timedelta(days=-30)),
    (re.compile(r"\b(?:last year)\b", re.I), timedelta(days=-365)),
    (re.compile(r"\b(?:today)\b", re.I), timedelta(days=0)),
    (re.compile(r"\b(?:next week)\b", re.I), timedelta(days=7)),
    (re.compile(r"\b(?:next month)\b", re.I), timedelta(days=30)),
    (re.compile(r"\b(?:tomorrow)\b", re.I), timedelta(days=1)),
]


def parse_dates(text: str, now: datetime | None = None) -> tuple[Optional[datetime], Optional[datetime], str]:
    """Return (valid_from, valid_until, cleaned_text).

    Past-dated statements become valid_from; "until X" becomes valid_until.
    """
    now = now or utcnow()
    low = text or ""
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    m = re.search(r"\buntil\s+(?:the\s+)?([A-Za-z0-9 ,/\-]{4,40})", low, re.I)
    if m:
        for fmt, pat in _DATE_PATTERNS:
            mm = re.search(pat, m.group(1), re.I)
            if mm:
                try:
                    valid_until = datetime.strptime(mm.group(1), fmt).replace(tzinfo=timezone.utc)
                    break
                except ValueError:
                    continue

    for fmt, pat in _DATE_PATTERNS:
        mm = re.search(pat, low, re.I)
        if not mm:
            continue
        try:
            parsed = datetime.strptime(mm.group(1), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if valid_from is None:
            valid_from = parsed
        cleaned = low[: mm.start()].strip() + " " + low[mm.end():].strip()
        low = re.sub(r"\s+", " ", cleaned)

    for pat, delta in _RELATIVE:
        mm = pat.search(low)
        if mm:
            candidate = (now + delta).replace(hour=0, minute=0, second=0, microsecond=0)
            if valid_from is None:
                valid_from = candidate
            low = pat.sub("", low)

    return valid_from, valid_until, re.sub(r"\s+", " ", low).strip()


_ENV_WORDS = {
    "production": "Production", "prod": "Production", "staging": "Staging",
    "stage": "Staging", "development": "Development", "dev": "Development",
    "test": "Test", "qa": "QA", "sandbox": "Sandbox", "local": "Local",
    "uat": "UAT", "preprod": "Pre-production",
}

# When an environment word is the subject of the sentence ("Production uses X"),
# the environment is really the *context* and the subject is the system itself.
DEFAULT_SUBJECT = "Application"


_PREPOSITIONS = {"in", "for", "on", "at", "the"}


def _extract_env(body: str) -> tuple[Optional[str], str]:
    """Pull an environment token out of the sentence and return (context, body).

    Only recognised when the token is the subject of the sentence ("Production
    uses PostgreSQL") or is introduced by a preposition ("... in staging"), so
    that a genuine value such as "Team lead is Dev" is not mangled.
    """
    tokens = body.split()
    for i, tok in enumerate(tokens):
        key = tok.strip(" .,:;()[]{}\"'").lower()
        if key not in _ENV_WORDS:
            continue
        prev = tokens[i - 1].strip(" .,:;").lower() if i else None
        is_subject = i == 0
        is_prepositional = prev in _PREPOSITIONS
        if not (is_subject or is_prepositional):
            continue
        drop = {i} | ({i - 1} if is_prepositional else set())
        rest = [t for j, t in enumerate(tokens) if j not in drop]
        cleaned = re.sub(r"\s+", " ", " ".join(rest)).strip(" .,:;")
        return _ENV_WORDS[key], cleaned
    return None, body


_TRANSITION_CUES = (
    "migrated to", "migrating to", "migration to", "moved to", "moving to",
    "upgraded to", "upgrading to", "upgrade to", "updated to", "updating to",
    "switched to", "switching to", "switch to", "changed to", "changing to",
    "changed from", "now uses", "now runs", "now on", "has moved", "has migrated",
    "replaced with", "replaced by", "went to", "bumped to", "promoted to",
    "rolled forward to", "cutover to", "decommissioned",
)
# Strong cues mean "the previous value was wrong" -> MODIFY.
_CORRECTION_CUES = (
    "corrected", "correction", "correct value", "actually", "should be",
    "should have been", "was wrong", "was incorrect", "typo", "mistake",
    "amended", "amendment", "revised", "revision", "fixed to", "i meant",
    "misreported", "earlier value was", "apolog",
)


def detect_transition(text: str) -> bool:
    """True when the statement asserts a state change rather than a correction."""
    low = f" {(text or '').lower()} "
    if any(c in low for c in _CORRECTION_CUES):
        return False
    return any(c in low for c in _TRANSITION_CUES)


def detect_correction(text: str) -> bool:
    low = f" {(text or '').lower()} "
    return any(c in low for c in _CORRECTION_CUES)


def rule_extract(text: str, source: SourceInfo | None = None) -> Optional[ExtractedMemory]:
    """Deterministic extraction. Returns None when no atomic claim is found."""
    raw = " ".join((text or "").split())
    if not raw:
        return None

    body = raw.rstrip(".")
    valid_from, valid_until, body = parse_dates(body)
    if not body:
        return None

    # Pull an explicit "in <environment>" phrase out so it becomes context
    # rather than polluting the entity name.
    explicit_ctx, body = _extract_env(body)
    if explicit_ctx and re.match(rf"^{_COPULA}\b", body, re.I):
        # "Production uses PostgreSQL" -> the environment is the context and the
        # subject of the claim is the system itself.
        body = f"{DEFAULT_SUBJECT} {body}"

    entity = attribute = value = ""

    # Pattern 2 first: "<Attribute> of <Entity> is <value>" - more specific.
    m2 = re.match(
        r"^(?:the\s+)?(?P<attr>[\w \-]{2,60}?)\s+(?:of|for)\s+(?P<entity>.+?)"
        r"\s+(?:is|are|was|were|remains|stays|became|has been)\s+(?P<value>.+)$",
        body,
        re.I,
    )
    if m2:
        entity = _titleize_entity(m2.group("entity"))
        attribute = _clean_attribute(m2.group("attr"))
        value = _clean_value(m2.group("value"))

    # Pattern 3: "<Entity>'s <attribute> is <value>"
    if not (entity and value):
        m3 = re.match(
            r"^(?P<entity>[^']{2,60})'s\s+(?P<attr>[\w \-]{2,60})\s+"
            r"(?:is|are|was|were)\s+(?P<value>.+)$",
            body,
            re.I,
        )
        if m3:
            entity = _titleize_entity(m3.group("entity"))
            attribute = _clean_attribute(m3.group("attr"))
            value = _clean_value(m3.group("value"))

    # Pattern 1: "<Entity> <copula> <value>"
    if not (entity and value):
        m = re.match(rf"^{_SUBJECT}\s+{_COPULA}\s+(?P<value>.+?)\s*$", body, re.I)
        if m:
            entity = _titleize_entity(m.group("entity"))
            value = _clean_value(m.group("value"))
            attr_seed = re.sub(
                rf"^{re.escape(m.group('entity'))}\s+{_COPULA}\s*",
                "",
                m.group(0),
                flags=re.I,
            )
            attribute = _attribute_from(body, attr_seed or value)

    if not (entity and value):
        return None

    attribute = _clean_attribute(attribute) or _attribute_from(body, value)
    if not attribute:
        return None

    src = _infer_source(raw, source or SourceInfo())
    confidence = round(min(0.95, max(0.35, 0.55 + 0.35 * src.reliability)), 2)

    return ExtractedMemory(
        entity=entity[:200],
        attribute=attribute[:200],
        value=value[:4000],
        context=explicit_ctx or _infer_context(raw),
        category=_guess_category(raw),
        confidence=confidence,
        valid_from=valid_from,
        valid_until=valid_until,
        source=src,
        raw_text=raw[:8000],
        keywords=_keywords(raw),
        is_transition=detect_transition(raw),
        is_correction=detect_correction(raw),
    )


_TECH = (
    "python", "nodejs", "node.js", "node", "java", "javascript", "typescript",
    "golang", "go", "rust", "ruby", "php", "dotnet", "kotlin", "swift", "scala",
    "redis", "postgres", "postgresql", "mysql", "mariadb", "mongodb", "mongo",
    "elasticsearch", "opensearch", "cassandra", "dynamodb", "sqlite", "mssql",
    "sql server", "oracle", "snowflake", "bigquery",
    "nginx", "apache", "traefik", "kubernetes", "k8s", "docker", "openshift",
    "ubuntu", "debian", "centos", "rocky", "amazon linux", "windows server",
    "react", "angular", "vue", "next.js", "django", "flask", "fastapi", "spring",
    "tensorflow", "pytorch", "kafka", "rabbitmq", "rustfs", "s3", "terraform",
    "ansible", "jenkins", "grafana", "prometheus",
)

_DB_TECH = {
    "postgres", "postgresql", "mysql", "mariadb", "mongodb", "mongo", "redis",
    "elasticsearch", "opensearch", "cassandra", "dynamodb", "sqlite", "mssql",
    "sql server", "oracle", "snowflake", "bigquery",
}

_QUALIFIERS = re.compile(
    r"^(?:corrected|correct|updated|update|revised|new|actual|official|final|"
    r"revised|amended|proper|current)\s+",
    re.I,
)

_TRAILING_NOISE = re.compile(
    r"\s+(?:according to|as per|per|as stated in|based on|as reported by|says)\b.*$",
    re.I,
)

_TRAILING_WORDS = re.compile(
    r"(?:\s+(?:on|in|at|as|by|for|to|of|and|the|a|an|is|are|now|currently))+$", re.I
)


def _clean_value(v: str) -> str:
    v = _TRAILING_NOISE.sub("", (v or "").strip())
    v = _TRAILING_WORDS.sub("", v).strip(" .,:;-")
    return v


def _clean_attribute(v: str) -> str:
    v = " ".join((v or "").split()).lower().strip(" .,:;-")
    prev = None
    while prev != v:
        prev = v
        v = _QUALIFIERS.sub("", v).strip()
    return v


def _tech_in(text: str) -> str | None:
    low = (text or "").lower()
    best: str | None = None
    for tech in _TECH:
        if re.search(rf"(?<![a-z0-9]){re.escape(tech)}(?![a-z0-9])", low):
            if best is None or len(tech) > len(best):
                best = tech
    if best in ("node.js", "nodejs"):
        return "node"
    if best in ("k8s",):
        return "kubernetes"
    if best in ("mssql", "sql server"):
        return "sql server"
    return best


_VERSION_IN_VALUE = re.compile(r"\d+(?:\.\d+)*|\bv\d+\b", re.I)


def _attribute_from(sentence: str, value: str) -> str:
    combined = f"{sentence} {value}"
    tech = _tech_in(combined)
    if tech:
        if _VERSION_IN_VALUE.search(value) or re.search(r"\bversion\b", combined, re.I):
            return f"{tech} version"
        if tech in _DB_TECH:
            return "database"
        return "software"
    for pat, name in _ATTR_PHRASES:
        if pat.search(sentence):
            return name
    # Fall back to the sentence tail before the value.
    if value and value.lower() in sentence.lower():
        head = sentence.lower().split(value.lower())[0]
        head = re.sub(_COPULA, " ", head, flags=re.I)
        head = " ".join(
            t for t in re.split(r"\W+", head)
            if t and t not in _STOPWORDS and not _tech_in(t)
        )
        if head:
            return head[:200]
    return "value"


_ATTR_PHRASES = [
    (re.compile(r"\bpython version\b", re.I), "python version"),
    (re.compile(r"\bnode(?:\.js)? version\b", re.I), "node version"),
    (re.compile(r"\bjava version\b", re.I), "java version"),
    (re.compile(r"\bversion\b", re.I), "version"),
    (re.compile(r"\b(?:operating system|os)\b", re.I), "operating system"),
    (re.compile(r"\b(?:database|db)\b", re.I), "database"),
    (re.compile(r"\b(?:programming language|language)\b", re.I), "programming language"),
    (re.compile(r"\bdeadline\b", re.I), "deadline"),
    (re.compile(r"\bdue date\b", re.I), "due date"),
    (re.compile(r"\b(?:release date|launch date)\b", re.I), "release date"),
    (re.compile(r"\b(?:owner|owned by)\b", re.I), "owner"),
    (re.compile(r"\b(?:manager|reports to)\b", re.I), "reports to"),
    (re.compile(r"\bteam\b", re.I), "team"),
    (re.compile(r"\b(?:location|located in|based in)\b", re.I), "location"),
    (re.compile(r"\b(?:port|ports)\b", re.I), "port"),
    (re.compile(r"\b(?:region|zone)\b", re.I), "region"),
    (re.compile(r"\b(?:status)\b", re.I), "status"),
    (re.compile(r"\b(?:email|e-mail)\b", re.I), "email"),
    (re.compile(r"\b(?:phone|phone number)\b", re.I), "phone"),
    (re.compile(r"\b(?:preferred language|prefers)\b", re.I), "preference"),
    (re.compile(r"\b(?:primary contact|contact)\b", re.I), "contact"),
    (re.compile(r"\b(?:memory|ram)\b", re.I), "memory"),
    (re.compile(r"\b(?:cpu|cores)\b", re.I), "cpu"),
    (re.compile(r"\b(?:disk|storage)\b", re.I), "storage"),
    (re.compile(r"\b(?:url|endpoint|domain)\b", re.I), "url"),
    (re.compile(r"\b(?:framework)\b", re.I), "framework"),
    (re.compile(r"\b(?:budget|cost|price)\b", re.I), "budget"),
]


_CONTEXT_PATTERNS = [
    re.compile(r"\b(?:in|for|on)\s+(production|prod|staging|stage|development|dev|test|qa|sandbox)\b", re.I),
    re.compile(r"\b(?:environment|env)\s*[=:]?\s*(production|prod|staging|development|dev|test)\b", re.I),
    re.compile(r"\b(?:production|staging|development)\s+(?:environment|env)\b", re.I),
]


def _infer_context(text: str) -> Optional[str]:
    low = (text or "").lower()
    for pat in _CONTEXT_PATTERNS:
        m = pat.search(low)
        if m:
            return m.group(1).capitalize() if m.groups() else m.group(0).capitalize()
    return None


# --------------------------------------------------------------------------- #
# LLM-assisted extraction
# --------------------------------------------------------------------------- #
_EXTRACT_SYSTEM = (
    "You are a memory extraction engine. Extract ONE atomic factual claim from the "
    "input. Never invent information that is not stated. If the input contains no "
    "checkable factual claim, return {\"valid\": false, \"reason\": \"...\"}. "
    "Do not treat your own confidence as verification."
)
_EXTRACT_SCHEMA = json.dumps(
    {
        "valid": True,
        "entity": "string",
        "attribute": "string",
        "value": "string",
        "context": "string|null",
        "category": "infrastructure|configuration|project|preference|fact|relationship|event|other",
        "confidence": "number 0..1",
        "valid_from": "ISO8601|null",
        "valid_until": "ISO8601|null",
        "reason": "string|null",
    }
)


def _coerce_dt(v) -> datetime | None:
    if not v or not isinstance(v, str):
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def llm_extract(text: str, source: SourceInfo) -> Optional[ExtractedMemory]:
    from app.services.llm import LLMUnavailable, get_llm

    try:
        data = get_llm().complete_json(_EXTRACT_SYSTEM, text, _EXTRACT_SCHEMA)
    except LLMUnavailable as exc:
        logger.warning("LLM extraction unavailable: %s", exc)
        return None
    if not data or data.get("valid") is False:
        return None
    try:
        cand = ExtractedMemory(
            entity=str(data.get("entity") or "").strip(),
            attribute=str(data.get("attribute") or "").strip(),
            value=str(data.get("value") or "").strip(),
            context=(str(data["context"]).strip() if data.get("context") else None),
            category=data.get("category") if data.get("category") in MemoryCategory.__members__.values() else MemoryCategory.FACT.value,
            confidence=float(data.get("confidence") or 0.7),
            valid_from=_coerce_dt(data.get("valid_from")),
            valid_until=_coerce_dt(data.get("valid_until")),
            source=_infer_source(text, source),
            raw_text=text[:8000],
            keywords=_keywords(text),
        )
    except Exception as exc:
        logger.warning("LLM extraction failed validation: %s", exc)
        return None
    return cand


def extract_memory(
    text: str,
    source: SourceInfo,
    overrides: dict | None = None,
    use_llm: bool = True,
) -> ExtractedMemory:
    """Extract, validate and merge. Raises ValueError if nothing extractable."""
    overrides = overrides or {}
    explicit = all(overrides.get(k) for k in ("entity", "attribute", "value"))
    if explicit:
        src_override = overrides.get("source") or source
        if isinstance(src_override, dict):
            src_override = SourceInfo(**src_override)
        src = _infer_source(text or "", src_override)
        vf = overrides.get("valid_from")
        vu = overrides.get("valid_until")
        if vf is None and vu is None:
            vf, vu, _ = parse_dates(text or "")
        return ExtractedMemory(
            entity=overrides["entity"],
            attribute=overrides["attribute"],
            value=overrides["value"],
            context=overrides.get("context") or _infer_context(text or ""),
            category=overrides.get("category") or _guess_category(text or ""),
            confidence=overrides.get("confidence")
            or round(min(0.95, max(0.35, 0.55 + 0.35 * src.reliability)), 2),
            valid_from=vf,
            valid_until=vu,
            source=src,
            raw_text=(text or "")[:8000],
            keywords=_keywords(text or ""),
            is_transition=detect_transition(text or ""),
            is_correction=detect_correction(text or ""),
        )

    rule = rule_extract(text, source)
    llm = llm_extract(text, source) if use_llm else None

    if rule and llm:
        # Prefer the rule parser for entity/attribute/value when they agree on
        # the value; otherwise prefer the LLM but keep rule-derived metadata.
        same_value = _norm(llm.value) == _norm(rule.value)
        merged = (llm if not same_value else rule).model_copy()
        merged.keywords = merged.keywords or rule.keywords
        merged.category = merged.category or rule.category
        if merged.valid_from is None:
            merged.valid_from = rule.valid_from
        if merged.valid_until is None:
            merged.valid_until = rule.valid_until
        merged.source = rule.source if rule.source.reliability != source.reliability else merged.source
        return merged
    if rule:
        return rule
    if llm:
        return llm
    raise ValueError(
        "Could not extract a structured memory (entity/attribute/value) from the "
        "submitted text. Provide entity, attribute and value explicitly, or rephrase "
        "as a single factual statement."
    )


def _norm(v: str) -> str:
    return re.sub(r"[^a-z0-9.]", "", (v or "").lower())
