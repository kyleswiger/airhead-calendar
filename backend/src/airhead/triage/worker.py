"""The sweep that turns notes into outbox records (docs/FEEDBACK-TRIAGE-CONTRACT.md § Worker).

`handler` is the Lambda entry point; `run_sweep` is the job with everything it touches
passed in. The event is ignored: a new note, the daily schedule and a manual invoke all mean
"look for notes nobody has triaged", so a lost trigger only delays a note.

A note is private and the outbox is not. When anything about a paraphrase is off, nothing is
published; the maintainer still has the email and `python -m airhead.admin list-feedback`.

Log lines carry ids, statuses, counts and exception *types*: an exception message may quote
the note.
"""

from __future__ import annotations

import logging
import math
import os
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from airhead.repo.base import MemberRepo
from airhead.repo.feedback import UNTRIAGED_LIMIT, Feedback, FeedbackRepo
from airhead.triage.outbox import DynamoOutboxRepo, OutboxRecord, OutboxRepo, device_class
from airhead.triage.paraphrase import ModelParaphraser, Paraphrase, ParaphraseError, Paraphraser
from airhead.triage.scrub import Scrubbed, ScrubRejected, scrub

log = logging.getLogger("airhead.triage.worker")

# Stored in `triageStatus`.
PUBLISHED = "published"
NOTED = "noted"
PRIVATE = "private"
HELD = "held"
MANUAL = "manual"

# Only reported, never stored: the note stays untriaged and a later sweep takes it.
RETRY = "retry"
ERROR = "error"  # the model could not be asked: nothing the note did, so not an attempt
STORE_ERROR = "store_error"

MAX_ATTEMPTS = 2
DEFAULT_MAX_TOKENS = 600
# Without a Lambda context there is no deadline to read.
DEFAULT_BUDGET_SECONDS = 90.0
# A note started with less than this could outlive the Lambda.
MIN_NOTE_SECONDS = 30.0
# Kept back from a model call for writing down how it went.
SAVE_MARGIN_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class NoteResult:
    feedback_id: str
    status: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SweepResult:
    results: tuple[NoteResult, ...] = ()
    # Notes this sweep picked up and had no time for. There may be more behind them when
    # the sweep was full (`UNTRIAGED_LIMIT`).
    left: int = 0

    def counts(self) -> dict[str, int]:
        return {**Counter(r.status for r in self.results), "left": self.left}


def handler(event: Any, context: Any) -> dict[str, int]:
    # Lambda leaves the root logger at WARNING, which would drop the sweep's summary line.
    level = os.environ.get("AIRHEAD_LOG_LEVEL", "INFO").upper()
    logging.getLogger("airhead").setLevel(
        level if level in logging.getLevelNamesMapping() else logging.INFO
    )

    # Imported here: `deps` brings FastAPI along, and `run_sweep` has no use for it.
    from airhead.api import deps

    settings = deps.get_settings()
    if settings.family_household_id is None:
        log.info("triage_off")
        return SweepResult().counts()
    if settings.backend == "sqlite":
        # The outbox exists for CI to read; with a local database there is nowhere to put it,
        # and marking notes published would lose them.
        raise RuntimeError("feedback triage needs the DynamoDB backend")
    return run_sweep(
        settings.family_household_id,
        notes=deps.get_feedback_repo(),
        members=deps.get_member_repo(),
        outbox=DynamoOutboxRepo(settings.table_name),
        paraphrase=build_paraphraser(),
        clock=deps.get_clock(),
        tz=settings.tz,
        time_left=deadline(context),
    ).counts()


def deadline(context: Any) -> Callable[[], float]:
    """Seconds until the sweep has to be over, asked again before every note."""
    if context is not None:
        return lambda: context.get_remaining_time_in_millis() / 1000
    end = time.monotonic() + DEFAULT_BUDGET_SECONDS
    return lambda: end - time.monotonic()


def build_paraphraser() -> Paraphraser:
    from airhead.api import deps

    return ModelParaphraser(
        client=deps._anthropic_client(),
        model=os.environ.get("AIRHEAD_TRIAGE_MODEL") or deps.get_settings().agent_model,
        max_tokens=deps._env_int("AIRHEAD_TRIAGE_MAX_TOKENS", DEFAULT_MAX_TOKENS)
        or DEFAULT_MAX_TOKENS,
    )


def run_sweep(
    household_id: str,
    *,
    notes: FeedbackRepo,
    members: MemberRepo,
    outbox: OutboxRepo,
    paraphrase: Paraphraser,
    clock: Callable[[], datetime],
    tz: str,
    time_left: Callable[[], float] = lambda: math.inf,
    dry_run: bool = False,
) -> SweepResult:
    """Triage the oldest untriaged notes, as many as there is time for."""
    waiting = notes.list_untriaged(household_id, limit=UNTRIAGED_LIMIT)
    names = [m.display_name for m in members.list(household_id)] if waiting else []
    if waiting and not names:
        # A family with notes has members. Without their names the scrub would pass them.
        raise RuntimeError("no roster to check paraphrases against")

    results: list[NoteResult] = []
    for note in waiting:
        if time_left() < MIN_NOTE_SECONDS:
            break
        result, said, text = _judge(note, names, paraphrase, time_left)
        if result.status == ERROR:
            log.error(
                "triage_model_failed",
                extra={"feedback_id": note.feedback_id, "error_type": result.reason},
            )
            results.append(result)
            if len(results) == 1:
                break  # An outage or a missing permission: the rest would fail the same way.
            continue
        if not dry_run:
            result = _store(
                note, result, said, text, notes=notes, outbox=outbox, clock=clock, tz=tz
            )
        log.info(
            "feedback_triaged",
            extra={
                "feedback_id": note.feedback_id,
                "triage_status": result.status,
                "reason": result.reason,
                "dry_run": dry_run,
            },
        )
        results.append(result)

    swept = SweepResult(tuple(results), left=len(waiting) - len(results))
    log.info("triage_sweep", extra={"counts": swept.counts(), "dry_run": dry_run})
    return swept


def _judge(
    note: Feedback, names: list[str], paraphrase: Paraphraser, time_left: Callable[[], float]
) -> tuple[NoteResult, Paraphrase | None, Scrubbed | None]:
    """What should happen to the note. Reads nothing and writes nothing."""
    try:
        said = paraphrase(note.text, time_left=time_left() - SAVE_MARGIN_SECONDS)
        text = scrub(said.title, said.summary, note=note.text, names=names)
    except (ParaphraseError, ScrubRejected) as exc:
        given_up = note.triage_attempts + 1 >= MAX_ATTEMPTS
        status = HELD if given_up else RETRY
        return NoteResult(note.feedback_id, status, exc.reason), None, None
    except Exception as exc:
        return NoteResult(note.feedback_id, ERROR, type(exc).__name__), None, None
    if not said.about_app:
        status = PRIVATE
    elif said.kind in ("praise", "other"):
        status = NOTED
    else:
        status = PUBLISHED
    return NoteResult(note.feedback_id, status), said, text


def _store(
    note: Feedback,
    result: NoteResult,
    said: Paraphrase | None,
    text: Scrubbed | None,
    *,
    notes: FeedbackRepo,
    outbox: OutboxRepo,
    clock: Callable[[], datetime],
    tz: str,
) -> NoteResult:
    try:
        # Outbox first: after a crash in between, the next sweep rewrites the same key.
        if result.status == PUBLISHED and said is not None and text is not None:
            outbox.put(_record(note, said, text, tz=tz))
        notes.mark_triage(
            note,
            status=None if result.status == RETRY else result.status,
            at=clock(),
            attempts=note.triage_attempts + (1 if result.status in (RETRY, HELD) else 0),
        )
    except Exception as exc:
        # One note's trouble (it expired just now, say) is not the next one's. It keeps its
        # attempts: the paraphrase was not what failed.
        log.error(
            "triage_not_stored",
            extra={"feedback_id": note.feedback_id, "error_type": type(exc).__name__},
        )
        return NoteResult(note.feedback_id, STORE_ERROR, type(exc).__name__)
    return result


def _record(note: Feedback, said: Paraphrase, text: Scrubbed, *, tz: str) -> OutboxRecord:
    return OutboxRecord(
        feedback_id=note.feedback_id,
        created_at=note.created_at,
        created_date=note.created_at.astimezone(ZoneInfo(tz)).date(),
        kind=said.kind,
        area=said.area,
        title=text.title,
        summary=text.summary,
        via=note.source,
        surface=note.surface,
        device_class=device_class(note.user_agent),
        ttl=note.expires_at(),
    )
