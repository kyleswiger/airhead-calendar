"""The job that reads a shared calendar (docs/IMPORT-CONTRACT.md § Worker).

`handler` is the asynchronous Lambda entry point; `run_job` is the job itself with
everything it touches passed in. The job only ever writes drafts: nothing it does can
reach the calendar without a person approving it.

What the extractor returns came out of a model that read an untrusted document, so it is
tidied here before it is stored. Log lines carry ids, counts and exception *types*: an
exception message may quote the document.
"""

from __future__ import annotations

import logging
import unicodedata
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from airhead.domain import Event, Tier, Visibility
from airhead.imports.types import (
    MAX_DRAFTS,
    Confidence,
    DraftEvent,
    ExtractionRequest,
    ExtractionResult,
    Extractor,
    ImportErrorCode,
    ImportJob,
    ImportSource,
    ImportStatus,
    LoadedSource,
    SourceKindIn,
)
from airhead.imports.uploads import FileStore, prefix_for
from airhead.recurrence import expand
from airhead.repo.base import AgendaQuery, EventRepo, MemberRepo
from airhead.repo.imports import ImportRepo, stored_size

log = logging.getLogger("airhead.imports.worker")

MAX_DRAFT_TEXT = 200
MAX_SUMMARY = 600
# An import is one DynamoDB item, which stops at 400 KB. The rest is room for the event ids
# that `apply` adds later.
MAX_STORED_BYTES = 330_000
# Kept back from the Lambda's own deadline for marking duplicates, saving and cleaning up.
SAVE_MARGIN_SECONDS = 45.0
MIN_TIME_BUDGET_SECONDS = 30.0
# Without a Lambda context there is no deadline to respect, only patience.
DEFAULT_TIME_BUDGET_SECONDS = 600.0
# A date further away than this is a misread year, and one near year 9999 would overflow
# the date arithmetic behind it.
MAX_YEARS_AWAY = 5

GENERIC_FAILURE = "Something went wrong while reading the calendar. Please try again."
NOTHING_FOUND = "No events were found. Try a direct link to the calendar, a PDF or a clear photo."


def handler(event: dict[str, Any], context: Any) -> None:
    # Lambda leaves the root logger at WARNING, which would drop the job's one summary line.
    logging.getLogger("airhead").setLevel(logging.INFO)

    # Imported here: `deps` brings FastAPI along, and `run_job` has no use for it.
    from airhead.api import deps

    files = deps.get_import_files()
    if files is None:
        raise RuntimeError("AIRHEAD_IMPORT_BUCKET is not set")
    run_job(
        event["householdId"],
        event["importId"],
        imports=deps.get_import_repo(),
        events=deps.get_event_repo(),
        members=deps.get_member_repo(),
        files=files,
        extractor=BedrockExtractor(lambda: time_budget(context)),
        clock=deps.get_clock(),
        tz=deps.get_tz(),
    )


def time_budget(context: Any) -> float:
    """Seconds the extractor may take. A job the Lambda kills cannot say what went wrong, so
    reading has to give up while there is still time to store an answer."""
    if context is None:
        return DEFAULT_TIME_BUDGET_SECONDS
    remaining = context.get_remaining_time_in_millis() / 1000
    return max(remaining - SAVE_MARGIN_SECONDS, MIN_TIME_BUDGET_SECONDS)


class BedrockExtractor:
    """The real extractor, built when the job reaches it: a missing setting or a failed
    import then fails the import like any other error, instead of leaving it `queued`.

    The budget is a callable for the same reason: it is asked for when reading starts, after
    the uploads were fetched."""

    def __init__(self, budget: Callable[[], float]) -> None:
        self._budget = budget

    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        from airhead.api import deps
        from airhead.imports.extract import build_extractor

        settings = deps.get_settings()
        extractor = build_extractor(
            client=deps._anthropic_client(),
            model=settings.import_model,
            effort=settings.import_effort,
            max_tokens=settings.import_max_tokens,
            time_budget=self._budget(),
        )
        return extractor.extract(request)


def run_job(
    household_id: str,
    import_id: str,
    *,
    imports: ImportRepo,
    events: EventRepo,
    members: MemberRepo,
    files: FileStore,
    extractor: Extractor,
    clock: Callable[[], datetime],
    tz: str,
) -> ImportStatus | None:
    """Read one queued import. Returns how it ended, or None when it was not ours to run."""
    if not imports.claim(household_id, import_id, at=clock()):
        log.info("import_not_claimed", extra={"import_id": import_id})
        return None
    try:
        job = imports.get(household_id, import_id)
        if job is None:
            return None
        try:
            done = _read(
                job,
                events=events,
                members=members,
                files=files,
                extractor=extractor,
                today=clock().astimezone(ZoneInfo(tz)).date(),
                tz=tz,
            )
            saved = _finish(imports, done, read_at=job.updated_at, clock=clock)
        except Exception as exc:
            log.error(
                "import_failed",
                extra={"import_id": import_id, "error_type": type(exc).__name__},
            )
            done = replace(
                job,
                status=ImportStatus.FAILED,
                error_code=ImportErrorCode.MODEL_ERROR,
                error_message=GENERIC_FAILURE,
            )
            saved = _finish(imports, done, read_at=job.updated_at, clock=clock)
        log.info(
            "import_read" if saved else "import_superseded",
            extra={
                "import_id": import_id,
                "status": done.status.value,
                "error_code": done.error_code.value if done.error_code else None,
                "drafts": len(done.drafts),
                "duplicates": sum(1 for d in done.drafts if d.duplicate_of_event_id),
            },
        )
        return done.status if saved else None
    finally:
        _delete_uploads(files, household_id, import_id)


def _finish(
    imports: ImportRepo, job: ImportJob, *, read_at: datetime, clock: Callable[[], datetime]
) -> bool:
    # Refused when the import was given up on (timed out, then discarded) in the meantime:
    # a late result must not bring it back.
    job.updated_at = max(clock(), read_at + timedelta(microseconds=1))
    return imports.save(job, read_at=read_at)


def _delete_uploads(files: FileStore, household_id: str, import_id: str) -> None:
    try:
        files.delete_all(prefix_for(household_id, import_id))
    except Exception as exc:  # The bucket's one-day expiry is the backstop.
        log.warning(
            "import_uploads_not_deleted",
            extra={"import_id": import_id, "error_type": type(exc).__name__},
        )


def _read(
    job: ImportJob,
    *,
    events: EventRepo,
    members: MemberRepo,
    files: FileStore,
    extractor: Extractor,
    today: date,
    tz: str,
) -> ImportJob:
    """The job's finished state. Leaves `job` as it was, for the failure path."""
    roster = members.list(job.household_id)
    result = extractor.extract(
        ExtractionRequest(
            note=job.note,
            sources=[_load_source(s, files) for s in job.sources],
            roster=roster,
            for_member_id=job.for_member_id,
            today=today,
            tz=tz,
        )
    )
    log.info(
        "import_extracted",
        extra={
            "import_id": job.import_id,
            "sources": len(result.sources),
            "found": len(result.drafts),
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
        },
    )
    drafts = _tidy(result.drafts, known={m.member_id for m in roster}, today=today)
    done = replace(
        job,
        summary=_short(result.summary, MAX_SUMMARY),
        sources=_merge_sources(job.sources, result),
    )
    if not drafts:
        done.status = ImportStatus.FAILED
        done.error_code = result.error_code or ImportErrorCode.NO_EVENTS_FOUND
        done.error_message = result.error_message or NOTHING_FOUND
        return done
    _mark_duplicates(drafts, events, household_id=job.household_id, tz=tz)
    done.status = ImportStatus.READY
    done.drafts = drafts
    _fit(done)
    return done


def _fit(job: ImportJob) -> None:
    """Drop the latest drafts until the import can be stored, and say so in the summary."""
    ordered = sorted(job.drafts, key=lambda d: (d.start_date, d.start_time or time.min))
    fits = bisect_right(
        range(1, min(len(ordered), MAX_DRAFTS) + 1),
        MAX_STORED_BYTES,
        key=lambda n: stored_size(replace(job, drafts=ordered[:n])),
    )
    job.drafts = ordered[:fits]
    dropped = len(ordered) - fits
    if dropped:
        log.warning("import_drafts_dropped", extra={"import_id": job.import_id, "dropped": dropped})
        what = "1 later event was" if dropped == 1 else f"{dropped} later events were"
        note = (
            f"{what} left out: too many to store at once. Import a shorter range to get the rest."
        )
        job.summary = f"{job.summary} {note}" if job.summary else note


def _load_source(source: ImportSource, files: FileStore) -> LoadedSource:
    if source.kind is SourceKindIn.URL:
        return LoadedSource(kind=source.kind, label=source.label, url=source.url)
    return LoadedSource(
        kind=source.kind,
        label=source.label,
        data=files.read(source.object_key or ""),
        content_type=source.content_type,
    )


def _merge_sources(given: list[ImportSource], result: ExtractionResult) -> list[ImportSource]:
    """Outcomes come back one per input, in order, then one per linked document read."""
    merged = [
        replace(source, status=outcome.status, detail=_short(outcome.detail, MAX_DRAFT_TEXT))
        for source, outcome in zip(given, result.sources, strict=False)
    ]
    merged += given[len(merged) :]
    merged += [
        ImportSource(
            kind=o.kind,
            label=_short(o.label, MAX_DRAFT_TEXT) or "",
            status=o.status,
            detail=_short(o.detail, MAX_DRAFT_TEXT),
        )
        for o in result.sources[len(given) :]
    ]
    return merged


# --- drafts -------------------------------------------------------------------


def _tidy(drafts: list[DraftEvent], *, known: set[str], today: date) -> list[DraftEvent]:
    kept: dict[str, DraftEvent] = {}
    for draft in drafts:
        title = _short(draft.title, MAX_DRAFT_TEXT)
        if not title or abs(draft.start_date.year - today.year) > MAX_YEARS_AWAY:
            continue
        end_date = draft.end_date
        if end_date is not None and (
            end_date <= draft.start_date or end_date.year - today.year > MAX_YEARS_AWAY
        ):
            end_date = None
        all_day = draft.all_day or draft.start_time is None
        kept.setdefault(
            draft.draft_id,
            replace(
                draft,
                title=title,
                all_day=all_day,
                end_date=end_date,
                start_time=None if all_day else draft.start_time,
                end_time=None if all_day else draft.end_time,
                location=_short(draft.location, MAX_DRAFT_TEXT),
                note=_short(draft.note, MAX_DRAFT_TEXT),
                source_label=_short(draft.source_label, MAX_DRAFT_TEXT),
                involves=[m for m in dict.fromkeys(draft.involves) if m in known],
                tier=draft.tier if draft.tier in set(Tier) else Tier.PERSONAL.value,
                duplicate_of_event_id=None,
                event_id=None,
                selected_by_default=(
                    draft.selected_by_default and draft.confidence is not Confidence.LOW
                ),
            ),
        )
    return list(kept.values())


def _short(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    return " ".join(text.encode("utf-8", "replace").decode().split())[:limit].rstrip() or None


def _mark_duplicates(
    drafts: list[DraftEvent], events: EventRepo, *, household_id: str, tz: str
) -> None:
    """Untick what is already on the calendar: same local day, all-day flag and title."""
    zone = ZoneInfo(tz)
    first = min(d.start_date for d in drafts)
    last = max(d.start_date for d in drafts)
    # A day of slack on both sides, because timed events are stored in UTC.
    start = datetime.combine(first - timedelta(days=1), time.min, tzinfo=UTC)
    end = datetime.combine(last + timedelta(days=2), time.min, tzinfo=UTC)

    existing: dict[tuple[date, bool, str], str] = {}
    for event in _all_events(events, household_id, start, end):
        title = normalize_title(event.title)
        for instance in expand(event, start, end):
            local = instance.start_utc if instance.all_day else instance.start_utc.astimezone(zone)
            existing.setdefault((local.date(), instance.all_day, title), event.event_id)

    for draft in drafts:
        match = existing.get((draft.start_date, draft.all_day, normalize_title(draft.title)))
        if match is not None:
            draft.duplicate_of_event_id = match
            draft.selected_by_default = False


def _all_events(
    events: EventRepo, household_id: str, start: datetime, end: datetime
) -> list[Event]:
    # The widest scope: only adults import, and an unticked box is all this decides. The
    # route keeps the match from a minor who reads the import.
    query = AgendaQuery(
        household_id=household_id,
        start_utc=start,
        end_utc=end,
        visibility_scope=Visibility.ADULTS,
    )
    found: list[Event] = []
    cursor: str | None = None
    while True:
        page = events.list_range(query, cursor=cursor)
        found.extend(page.events)
        cursor = page.cursor
        if cursor is None:
            return found


def normalize_title(title: str) -> str:
    folded = unicodedata.normalize("NFKC", title).casefold()
    # An apostrophe sits inside a word ("Grandma's"); other punctuation separates two.
    folded = folded.replace("'", "").replace("\u2019", "")
    words = "".join(" " if unicodedata.category(c).startswith("P") else c for c in folded).split()
    # A title of nothing but punctuation would otherwise equal every other such title.
    return " ".join(words) or folded.strip()
