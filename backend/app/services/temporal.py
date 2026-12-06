"""Temporal Reasoning Engine (bitemporal).

Two independent timelines per memory:
  * valid time       - when the fact held in the real world (valid_from/valid_until)
  * transaction time - when the system learned it (recorded_at)

`temporal_state(memory, as_of)` classifies a memory relative to a query instant
so the retrieval layer can answer "what is it now?" and "what was it on <date>?"
without ever deleting history.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from app.schemas.memory import Memory, utcnow

CURRENT = "current"
HISTORICAL = "historical"
FUTURE = "future"
EXPIRED = "expired"
LEARNED_LATER = "learned_later"


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def temporal_state(memory: Memory, as_of: datetime | None = None) -> str:
    """Classify a memory for a valid-time instant."""
    now = _aware(as_of) or utcnow()
    vf = _aware(memory.valid_from)
    vu = _aware(memory.valid_until)
    rec = _aware(memory.recorded_at) or now

    if vf and now < vf:
        return FUTURE
    if vu and now > vu:
        return EXPIRED
    if rec > now:
        # The system only learned this after the queried instant.
        return LEARNED_LATER
    if memory.status in ("historical", "superseded", "rejected"):
        return HISTORICAL
    if vu and now >= vu:
        return HISTORICAL
    return CURRENT


def is_visible_at(memory: Memory, as_of: datetime | None,
                  include_historical: bool = False) -> bool:
    """Should this memory be returned for a query at `as_of`?"""
    now = _aware(as_of) or utcnow()
    rec = _aware(memory.recorded_at) or now
    if rec > now:
        # Knowledge the system did not yet have at the queried instant.
        return False
    state = temporal_state(memory, now)
    if state in (CURRENT,):
        return True
    if state in (HISTORICAL, EXPIRED, LEARNED_LATER):
        return include_historical
    return False  # FUTURE facts are not true yet


def overlaps(a_from: datetime | None, a_until: datetime | None,
             b_from: datetime | None, b_until: datetime | None) -> bool:
    """Do two valid-time intervals overlap (open ends treated as unbounded)?"""
    af, au = _aware(a_from), _aware(a_until)
    bf, bu = _aware(b_from), _aware(b_until)
    if au and bf and au < bf:
        return False
    if bu and af and bu < af:
        return False
    return True


def was_learned_later(memory: Memory) -> bool:
    """True when the fact became true materially before the system recorded it."""
    vf, rec = _aware(memory.valid_from), _aware(memory.recorded_at)
    if not vf or not rec:
        return False
    return (rec - vf).total_seconds() > 86_400


@dataclass
class TemporalVerdict:
    relationship: str
    explanation: str
    new_supersedes_old: bool = False
    coexist_in_time: bool = False
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    def as_dict(self) -> dict:
        return {
            "relationship": self.relationship,
            "explanation": self.explanation,
            "new_supersedes_old": self.new_supersedes_old,
            "coexist_in_time": self.coexist_in_time,
        }


def compare(new: Memory | None, existing: Memory) -> TemporalVerdict:
    """Decide the temporal relationship between a new claim and an existing one."""
    nvf = _aware(new.valid_from) if new else None
    nvu = _aware(new.valid_until) if new else None
    evf = _aware(existing.valid_from)
    evu = _aware(existing.valid_until)
    now = utcnow()

    if not overlaps(nvf, nvu, evf, evu):
        if nvf and evu and nvf >= evu:
            return TemporalVerdict(
                "supersedes_by_time",
                "The new claim's validity window begins after the existing claim's "
                f"window closed ({evu.date()}), so it is a later state of the same fact.",
                new_supersedes_old=True,
                valid_from=nvf,
                valid_until=nvu,
            )
        if nvu and evf and nvu <= evf:
            return TemporalVerdict(
                "earlier_window",
                "The new claim describes an earlier period than the existing claim; "
                "both can be retained as history.",
                coexist_in_time=True,
                valid_from=nvf,
                valid_until=nvu,
            )
        return TemporalVerdict(
            "disjoint_windows",
            "The two claims apply to non-overlapping time windows and can both be kept.",
            coexist_in_time=True,
        )

    if nvf and evf and nvf > evf and not (nvf < now and evf > now):
        if nvf > evf:
            return TemporalVerdict(
                "later_valid_from",
                "Both claims overlap, but the new one starts later "
                f"({nvf.date()} vs {evf.date()}), so it represents the more recent state.",
                new_supersedes_old=True,
                valid_from=nvf,
                valid_until=nvu,
            )

    if was_learned_later(existing):
        return TemporalVerdict(
            "late_arriving_fact",
            "The existing record was learned long after it became true; valid time is "
            "authoritative over transaction time when ordering facts.",
            coexist_in_time=True,
        )

    return TemporalVerdict(
        "same_window",
        "Both claims describe the same time window, so they genuinely compete.",
    )
