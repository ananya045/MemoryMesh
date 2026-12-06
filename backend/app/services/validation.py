"""Memory Validation Engine.

Structural + policy validation that runs *before* anything is written. Pydantic
already guarantees types; this layer enforces the domain rules that keep the
store trustworthy (no anonymous high-credibility claims, no empty slots, no
self-contradictory validity windows).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.config import settings
from app.schemas.memory import ExtractedMemory, SourceType


@dataclass
class ValidationResult:
    valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks: dict[str, bool] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "valid": self.valid,
            "errors": self.errors,
            "warnings": self.warnings,
            "checks": self.checks,
        }


def validate_memory(extracted: ExtractedMemory) -> ValidationResult:
    res = ValidationResult(valid=True)

    def check(name: str, ok: bool, error: str | None = None, warning: str | None = None,
              fatal: bool = True) -> bool:
        res.checks[name] = ok
        if not ok:
            if error and fatal:
                res.errors.append(error)
                res.valid = False
            elif warning:
                res.warnings.append(warning)
        return ok

    check("entity_present", bool(extracted.entity and extracted.entity.strip()),
          "Extracted memory has no entity.")
    check("attribute_present", bool(extracted.attribute and extracted.attribute.strip()),
          "Extracted memory has no attribute.")
    check("value_present", bool(extracted.value and extracted.value.strip()),
          "Extracted memory has no value.")
    check("value_not_placeholder",
          _norm(extracted.value) not in {"unknown", "n/a", "na", "none", "tbd", "null", "-"},
          "Value is a placeholder rather than a fact.",
          warning="Value looks like a placeholder.")

    # A claim must be attributable to something.
    src = extracted.source
    anonymous = (
        src.source_name in ("", "unknown", "anonymous")
        and src.source_type in (SourceType.UNKNOWN.value, SourceType.UNKNOWN)
    )
    check(
        "source_identified",
        not anonymous,
        warning=(
            "Source is unidentified; reliability is capped and the claim cannot "
            "overwrite a trusted memory."
        ),
        fatal=False,
    )
    if anonymous:
        src.reliability = min(src.reliability, settings.min_source_reliability - 0.01)
        src.verified = False

    # LLM-generated confidence must never masquerade as verification.
    if src.source_type in (SourceType.LLM.value, SourceType.LLM) and src.verified:
        src.verified = False
        res.warnings.append(
            "LLM-reported verification was reset: model self-assessment is not "
            "independent evidence."
        )
    if extracted.confidence > 0.95 and not src.verified:
        res.warnings.append(
            "High confidence without verified provenance was downgraded."
        )
        extracted.confidence = 0.9

    check(
        "reliability_within_policy",
        src.reliability >= settings.min_source_reliability or not src.verified,
        warning=(
            f"Source reliability {src.reliability:.2f} is below the policy floor "
            f"({settings.min_source_reliability:.2f}); the claim will be treated as "
            "low trust."
        ),
        fatal=False,
    )

    if extracted.valid_from and extracted.valid_until:
        check(
            "validity_window",
            extracted.valid_until >= extracted.valid_from,
            "valid_until precedes valid_from.",
        )

    check(
        "not_self_referential",
        _norm(extracted.value) != _norm(extracted.attribute),
        warning="Value repeats the attribute name and carries no information.",
        fatal=False,
    )
    return res


def _norm(v: str) -> str:
    return "".join(ch for ch in (v or "").lower() if ch.isalnum())
