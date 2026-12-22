"""A stand-in for the model, for `dev_server.py` (AIRHEAD_IMPORT_FAKE=1).

The same few school-calendar entries every time, dated from the household's today, so the
whole flow - links in, review, apply, undo - runs with no AWS, no model and no network.
Placeholder data only: this repository is public.
"""

from __future__ import annotations

import hashlib
import time as clock
from datetime import date, time, timedelta

from airhead.imports.types import (
    Confidence,
    DraftEvent,
    ExtractionRequest,
    ExtractionResult,
    SourceOutcome,
    SourceStatus,
)


class FakeExtractor:
    def __init__(self, *, delay_seconds: float = 0) -> None:
        self._delay = delay_seconds

    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        clock.sleep(self._delay)  # So the phone has a `reading` state to show.
        label = request.sources[0].label if request.sources else None
        who = [request.for_member_id] if request.for_member_id else []
        monday = request.today + timedelta(days=7 - request.today.weekday())

        def draft(title: str, start: date, **fields: object) -> DraftEvent:
            digest = hashlib.sha256(f"{title}|{start}".encode()).hexdigest()[:10]
            values: dict[str, object] = {
                "all_day": "start_time" not in fields,
                "involves": list(who),
                "source_label": label,
                **fields,
            }
            return DraftEvent(draft_id=f"d_{digest}", title=title, start_date=start, **values)  # type: ignore[arg-type]

        return ExtractionResult(
            drafts=[
                draft("No school - teacher workday", monday, tier="T1"),
                draft(
                    "Fall break",
                    monday + timedelta(days=14),
                    end_date=monday + timedelta(days=18),
                    tier="T1",
                ),
                draft(
                    "Orchestra concert",
                    monday + timedelta(days=10),
                    start_time=time(18, 30),
                    end_time=time(20, 0),
                    location="School auditorium",
                    tier="T1",
                ),
                draft(
                    "Chess club practice",
                    monday + timedelta(days=3),
                    start_time=time(15, 45),
                    end_time=time(17, 0),
                    location="Music room",
                ),
                draft("Report cards go home", monday + timedelta(days=11), tier="T3"),
                draft(
                    "Spirit week",
                    monday + timedelta(days=21),
                    end_date=monday + timedelta(days=25),
                    confidence=Confidence.LOW,
                    note="The dates are hard to read on the page.",
                ),
            ],
            summary="Sample events: school days off, one concert and a rehearsal. "
            "Sports and meetings were left out.",
            sources=[
                SourceOutcome(label=s.label, kind=s.kind, status=SourceStatus.OK)
                for s in request.sources
            ],
        )
