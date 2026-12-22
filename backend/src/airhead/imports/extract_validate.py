"""From what the model said to drafts a person can be shown.

Strict tools guarantee the shape of a call, not that February has 30 days. Anything that
does not hold up is dropped and counted, one event at a time: a bad row must not cost the
person the other forty.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from typing import Any

from airhead.imports.types import MAX_DRAFTS, Confidence, DraftEvent

MAX_TITLE_CHARS = 200
MAX_LOCATION_CHARS = 200
MAX_NOTE_CHARS = 200
KEEP_PAST = timedelta(days=31)
KEEP_AHEAD = timedelta(days=3 * 366)

_TIERS = ("T1", "T2", "T3")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::\d{2})?", re.ASCII)


class _Invalid(ValueError):
    """One proposed event that cannot be a draft."""


@dataclass(slots=True)
class DraftCollector:
    member_ids: Collection[str]
    today: date
    invalid: int = 0
    out_of_window: int = 0
    duplicates: int = 0
    over_limit: int = 0
    _drafts: dict[str, DraftEvent] = field(default_factory=dict)

    @property
    def drafts(self) -> list[DraftEvent]:
        return sorted(
            self._drafts.values(),
            key=lambda d: (d.start_date, d.start_time or time.min, d.title, d.draft_id),
        )

    def __len__(self) -> int:
        return len(self._drafts)

    def add_all(self, events: object, labels: Mapping[int, str]) -> int:
        """Validate one batch; how many of it are now drafts."""
        if not isinstance(events, list):
            self.invalid += 1
            return 0
        return sum(self._add(raw, labels) for raw in events)

    def _add(self, raw: object, labels: Mapping[int, str]) -> bool:
        try:
            draft = self._draft(raw, labels)
        except _Invalid:
            self.invalid += 1
            return False
        last = draft.end_date or draft.start_date
        if last < self.today - KEEP_PAST or draft.start_date > self.today + KEEP_AHEAD:
            self.out_of_window += 1
            return False
        if (known := self._drafts.get(draft.draft_id)) is not None:
            known.involves += [m for m in draft.involves if m not in known.involves]
            self.duplicates += 1
            return False
        if len(self._drafts) >= MAX_DRAFTS:
            self.over_limit += 1
            return False
        self._drafts[draft.draft_id] = draft
        return True

    def _draft(self, raw: object, labels: Mapping[int, str]) -> DraftEvent:
        if not isinstance(raw, dict):
            raise _Invalid
        title = _text(raw.get("title"), MAX_TITLE_CHARS)
        if not title:
            raise _Invalid
        start_date = _date(raw.get("start_date"))
        end_date = _date(raw["end_date"]) if raw.get("end_date") else None
        if end_date is not None and end_date < start_date:
            raise _Invalid
        if end_date == start_date:
            end_date = None

        start_time = end_time = None
        if raw.get("all_day") is not True:
            start_time = _time(raw["start_time"]) if raw.get("start_time") else None
            end_time = _time(raw["end_time"]) if raw.get("end_time") else None
        # No start time means the document gave none; a day is what is known, so say a day.
        all_day = start_time is None
        if all_day or (end_time == start_time and end_date is None):
            end_time = None
        if end_time is not None and end_date is None and end_time < start_time:
            raise _Invalid

        confidence = _confidence(raw.get("confidence"))
        note = _text(raw.get("note"), MAX_NOTE_CHARS)
        number = raw.get("document")
        label = labels.get(number) if type(number) is int else None
        if label is None:
            # Not tied to anything that was read, so nobody can check it against a source.
            confidence = Confidence.LOW
            note = note or "It is not clear which document this came from."

        involves = raw.get("involves")
        members = [m for m in involves if isinstance(m, str)] if isinstance(involves, list) else []
        tier = raw.get("tier")
        return DraftEvent(
            draft_id=draft_id(title, all_day, start_date, end_date, start_time, end_time),
            title=title,
            all_day=all_day,
            start_date=start_date,
            end_date=end_date,
            start_time=start_time,
            end_time=end_time,
            location=_text(raw.get("location"), MAX_LOCATION_CHARS) or None,
            involves=[m for m in dict.fromkeys(members) if m in self.member_ids],
            # PRD risk R6: an unclear tier leans to the one that is never collapsed.
            tier=tier if tier in _TIERS else "T1",
            source_label=label,
            confidence=confidence,
            note=note or None,
            selected_by_default=confidence is not Confidence.LOW,
        )


def draft_id(
    title: str,
    all_day: bool,
    start_date: date,
    end_date: date | None,
    start_time: time | None,
    end_time: time | None,
) -> str:
    content: list[Any] = [
        title,
        all_day,
        *(v.isoformat() if v else None for v in (start_date, end_date, start_time, end_time)),
    ]
    digest = hashlib.sha256(json.dumps(content, ensure_ascii=False).encode()).hexdigest()
    return f"d_{digest[:10]}"


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    printable = "".join(c if c.isprintable() else " " for c in value)
    return " ".join(printable.split())[:limit].rstrip()


def _date(value: object) -> date:
    # The pattern first: `fromisoformat` also accepts week dates and "20260901".
    if not isinstance(value, str) or not _DATE.fullmatch(value.strip()):
        raise _Invalid
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise _Invalid from None


def _time(value: object) -> time:
    match = _TIME.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None:
        raise _Invalid
    try:
        return time(int(match.group(1)), int(match.group(2)))
    except ValueError:
        raise _Invalid from None


def _confidence(value: object) -> Confidence:
    try:
        return Confidence(value)
    except ValueError:
        return Confidence.LOW
