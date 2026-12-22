"""Calendar import, minus the reading (docs/IMPORT-CONTRACT.md).

`ImportService` is the one code path: the HTTP routes and the agent's `start_import` tool
both call it, so limits, permissions and the daily cap cannot differ between them. Every
refusal is an `ImportRejected`, whose message is written for the person and never quotes
what they sent.

Log lines carry ids and counts, never the note, a title, a link or a file name.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from typing import NoReturn
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from airhead.api.budget import day_start
from airhead.domain import Event, EventSource, Member, SourceKind, Tier
from airhead.imports.launch import Launcher
from airhead.imports.types import (
    ACCEPTED_UPLOAD_TYPES,
    APPLY_BATCH,
    IMPORTS_DAILY_CAP,
    MAX_FILES,
    MAX_IMAGE_BYTES,
    MAX_NOTE_CHARS,
    MAX_PDF_BYTES,
    MAX_URL_CHARS,
    MAX_URLS,
    STALE_AFTER_SECONDS,
    DraftEvent,
    ImportErrorCode,
    ImportJob,
    ImportRejected,
    ImportSource,
    ImportStatus,
    SourceKindIn,
)
from airhead.imports.uploads import FileStore, UploadForm, prefix_for
from airhead.repo.base import EventRepo, MemberRepo
from airhead.repo.imports import ImportRepo, new_import_id

log = logging.getLogger("airhead.imports.service")

MAX_FILE_NAME_CHARS = 200
MAX_LABEL_CHARS = 200
# What a timed event lasts when its calendar only gives a start.
DEFAULT_DURATION = timedelta(hours=1)
# Lost races per write before giving up. Two phones on one import is the realistic worst.
MAX_WRITE_ATTEMPTS = 5

_IMPORT_ID = re.compile(r"imp_[0-9a-f]{20}")

TIMED_OUT = "Reading the calendar took too long. Try again, or send fewer pages at once."
NOT_STARTED = "The calendar reader could not be started. Please try again later."


@dataclass(frozen=True, slots=True)
class FileSpec:
    """One file the person is about to upload, as the browser describes it."""

    name: str
    content_type: str
    size: int


@dataclass(frozen=True, slots=True)
class Upload:
    file_id: int
    form: UploadForm


@dataclass(frozen=True, slots=True)
class Created:
    job: ImportJob
    uploads: list[Upload]


@dataclass(frozen=True, slots=True)
class Applied:
    job: ImportJob
    event_ids: list[str]
    skipped: int


@dataclass(frozen=True, slots=True)
class Undone:
    job: ImportJob
    removed: int
    remaining: int


@dataclass(frozen=True, slots=True)
class ImportConfig:
    enabled: bool
    max_urls: int = MAX_URLS
    max_files: int = MAX_FILES
    max_pdf_bytes: int = MAX_PDF_BYTES
    max_image_bytes: int = MAX_IMAGE_BYTES
    accept: tuple[str, ...] = ACCEPTED_UPLOAD_TYPES
    daily_cap: int = IMPORTS_DAILY_CAP


def max_bytes_for(content_type: str) -> int:
    return MAX_PDF_BYTES if content_type == "application/pdf" else MAX_IMAGE_BYTES


@dataclass(frozen=True, slots=True)
class ImportService:
    repo: ImportRepo
    events: EventRepo
    members: MemberRepo
    # The *server* clock: a caller who chose the time would choose which day's cap applies.
    clock: Callable[[], datetime]
    tz: str
    # Both None until Terraform has created the bucket and the worker (ground rule 5).
    files: FileStore | None = None
    launcher: Launcher | None = None

    @property
    def enabled(self) -> bool:
        return self.files is not None and self.launcher is not None

    def config(self) -> ImportConfig:
        return ImportConfig(enabled=self.enabled)

    # --- creating ---------------------------------------------------------------

    def start_from_urls(
        self,
        *,
        household_id: str,
        actor: Member,
        urls: list[str],
        note: str,
        for_member_id: str | None = None,
        cognito_sub: str | None = None,
    ) -> ImportJob:
        return self.create(
            household_id=household_id,
            actor=actor,
            urls=urls,
            note=note,
            for_member_id=for_member_id,
            cognito_sub=cognito_sub,
        ).job

    def create(
        self,
        *,
        household_id: str,
        actor: Member,
        urls: list[str] | None = None,
        files: list[FileSpec] | None = None,
        note: str = "",
        for_member_id: str | None = None,
        cognito_sub: str | None = None,
    ) -> Created:
        """Store an import. Links alone start reading at once; files wait for `start`."""
        _require_adult(actor)
        store, _ = self._require_configured()
        links = _check_urls(urls or [])
        specs = _check_files(files or [])
        if not links and not specs:
            raise ImportRejected("validation_error", "Add at least one link or file.")
        note = _clean(note)
        if len(note) > MAX_NOTE_CHARS:
            raise ImportRejected(
                "validation_error", f"The note is too long; keep it under {MAX_NOTE_CHARS}."
            )
        if for_member_id is not None and self.members.get(household_id, for_member_id) is None:
            raise ImportRejected("validation_error", "Unknown forMemberId.")

        now = self.clock()
        # Not atomic with the write below, the same trade `airhead.api.budget` makes: the
        # cap bounds a day, not a burst.
        used = self.repo.count_since(household_id, since=day_start(now, self.tz))
        if used >= IMPORTS_DAILY_CAP:
            log.warning("import_cap_reached", extra={"used": used})
            raise ImportRejected(
                "rate_limited",
                "That's all the calendars this household can import today. Try again tomorrow.",
            )

        import_id = new_import_id(now)
        prefix = prefix_for(household_id, import_id)
        uploads = [
            Upload(
                file_id=n,
                form=store.presign(
                    f"{prefix}{n}",
                    content_type=spec.content_type,
                    max_bytes=max_bytes_for(spec.content_type),
                ),
            )
            for n, spec in enumerate(specs)
        ]
        job = ImportJob(
            import_id=import_id,
            household_id=household_id,
            status=ImportStatus.AWAITING_UPLOAD if specs else ImportStatus.QUEUED,
            created_at=now,
            updated_at=now,
            created_by=actor.member_id,
            note=note,
            for_member_id=for_member_id,
            sources=[
                *(ImportSource(kind=SourceKindIn.URL, label=url_label(u), url=u) for u in links),
                *(
                    ImportSource(
                        kind=SourceKindIn.FILE,
                        label=spec.name,
                        object_key=f"{prefix}{n}",
                        content_type=spec.content_type,
                        size=spec.size,
                    )
                    for n, spec in enumerate(specs)
                ),
            ],
            cognito_sub=cognito_sub,
        )
        self.repo.create(job)
        log.info(
            "import_created",
            extra={
                "import_id": import_id,
                "actor": actor.member_id,
                "urls": len(links),
                "files": len(specs),
            },
        )
        if not specs:
            self._launch(job)
        return Created(job=job, uploads=uploads)

    def start(self, *, household_id: str, actor: Member, import_id: str) -> ImportJob:
        """Begin reading once every promised file has arrived."""
        _require_adult(actor)
        store, _ = self._require_configured()
        job = self._load(household_id, import_id)
        _require_status(job, ImportStatus.AWAITING_UPLOAD)

        arrived = store.sizes(prefix_for(household_id, import_id))
        for source in job.sources:
            if source.object_key is None:
                continue
            size = arrived.get(source.object_key)
            if size is None:
                raise ImportRejected("validation_error", "A file has not finished uploading.")
            if not 0 < size <= max_bytes_for(source.content_type or ""):
                raise ImportRejected("validation_error", "An uploaded file is empty or too large.")

        def queue(current: ImportJob) -> None:
            # Checked again on every attempt: a double tap must start one job, not two.
            _require_status(current, ImportStatus.AWAITING_UPLOAD)
            current.status = ImportStatus.QUEUED

        job = self._write(job, queue)
        self._launch(job)
        return job

    def _launch(self, job: ImportJob) -> None:
        _, launcher = self._require_configured()
        try:
            launcher.launch(household_id=job.household_id, import_id=job.import_id)
        except Exception as exc:
            # Type only: a provider error may quote the request.
            log.error(
                "import_launch_failed",
                extra={"import_id": job.import_id, "error_type": type(exc).__name__},
            )

            def fail(current: ImportJob) -> None:
                _fail(current, ImportErrorCode.MODEL_ERROR, NOT_STARTED)

            self._write(job, fail)
            raise ImportRejected("not_configured", NOT_STARTED) from exc

    # --- reading ----------------------------------------------------------------

    def get(self, *, household_id: str, import_id: str) -> ImportJob:
        return self._load(household_id, import_id)

    def list(self, *, household_id: str, limit: int) -> list[ImportJob]:
        return [self._expire(j) for j in self.repo.list_recent(household_id, limit=limit)]

    # --- the review -------------------------------------------------------------

    def apply(
        self, *, household_id: str, actor: Member, import_id: str, draft_ids: list[str]
    ) -> Applied:
        """Create events for the drafts a person picked. Safe to send twice."""
        _require_adult(actor)
        if not 1 <= len(draft_ids) <= APPLY_BATCH:
            raise ImportRejected("validation_error", f"Send 1 to {APPLY_BATCH} draftIds.")
        job = self._load(household_id, import_id)
        _require_status(job, ImportStatus.READY, ImportStatus.APPLIED)
        by_id = {d.draft_id: d for d in job.drafts}
        wanted = list(dict.fromkeys(draft_ids))
        if any(i not in by_id for i in wanted):
            raise ImportRejected("validation_error", "Unknown draftId.")

        todo = [by_id[i] for i in wanted if by_id[i].event_id is None]
        known = {m.member_id for m in self.members.list(household_id)}
        made: dict[str, str] = {}
        ours: list[str] = []

        def link(current: ImportJob) -> None:
            _require_status(current, ImportStatus.READY, ImportStatus.APPLIED)
            # Counted against the copy that gets stored: of two overlapping calls, the one
            # that links a draft first is the one that reports having created its event.
            ours.clear()
            for draft in current.drafts:
                if draft.event_id is None and draft.draft_id in made:
                    draft.event_id = made[draft.draft_id]
                    ours.append(draft.event_id)
            current.status = ImportStatus.APPLIED

        try:
            for draft in todo:
                made[draft.draft_id] = self._create_event(job, draft, actor=actor, known=known)
        finally:
            # Also when a write failed half way, so what did reach the calendar can be undone.
            if made:
                job = self._write(job, link)
        skipped = len(wanted) - len(ours)
        log.info(
            "import_applied",
            extra={
                "import_id": import_id,
                "actor": actor.member_id,
                "events": len(ours),
                "skipped": skipped,
            },
        )
        return Applied(job=job, event_ids=ours, skipped=skipped)

    def _create_event(
        self, job: ImportJob, draft: DraftEvent, *, actor: Member, known: set[str]
    ) -> str:
        # Derived from the draft, so a batch whose answer got lost finds its own events
        # when it is sent again instead of making a second set.
        event_id = event_id_for(job.import_id, draft.draft_id)
        existing = self.events.get(job.household_id, event_id)
        if existing is not None and not existing.is_deleted:
            return event_id
        start_utc, end_utc = event_span(draft, self.tz)
        self.events.put(
            Event(
                event_id=event_id,
                household_id=job.household_id,
                title=draft.title,
                start_utc=start_utc,
                end_utc=end_utc,
                tz=self.tz,
                owner_member_id=job.for_member_id or actor.member_id,
                source=EventSource(
                    kind=SourceKind.IMPORT, source_id=job.import_id, external_id=draft.draft_id
                ),
                all_day=draft.all_day,
                involves=[m for m in draft.involves if m in known],
                location=draft.location,
                tier=Tier(draft.tier),
                created_by=actor.member_id,
            )
        )
        return event_id

    def undo(self, *, household_id: str, actor: Member, import_id: str) -> Undone:
        """Take back up to one batch of what this import put on the calendar.

        Allowed on `ready` too: an `apply` that died before recording its work leaves the
        import there with events on the calendar. Every call unlinks a whole batch, events
        someone already deleted by hand included, so `remaining` always reaches 0.
        """
        _require_adult(actor)
        job = self._load(household_id, import_id)
        _require_status(job, ImportStatus.READY, ImportStatus.APPLIED)

        linked = [d.event_id for d in job.drafts if d.event_id]
        # Events no draft points at, from such an `apply`. The index can still show one that
        # was just deleted, so each is read again.
        strays = [
            e.event_id
            for e in self.events.list_by_source(household_id, import_id)
            if not e.is_deleted and e.event_id not in linked and self._is_live(household_id, e)
        ]
        targets = [*linked, *strays]
        batch = set(targets[:APPLY_BATCH])
        remaining = len(targets) - len(batch)

        removed = 0
        now = self.clock()
        for event_id in targets[:APPLY_BATCH]:
            event = self.events.get(household_id, event_id)
            if event is not None and not event.is_deleted:
                self.events.delete(household_id, event_id, at=now)
                removed += 1

        def unlink(current: ImportJob) -> None:
            _require_status(current, ImportStatus.READY, ImportStatus.APPLIED)
            for draft in current.drafts:
                if draft.event_id in batch:
                    draft.event_id = None
            if remaining == 0 and current.applied_count == 0:
                current.status = ImportStatus.READY

        job = self._write(job, unlink)
        log.info(
            "import_undone",
            extra={
                "import_id": import_id,
                "actor": actor.member_id,
                "removed": removed,
                "remaining": remaining,
            },
        )
        return Undone(job=job, removed=removed, remaining=remaining)

    def _is_live(self, household_id: str, event: Event) -> bool:
        stored = self.events.get(household_id, event.event_id)
        return stored is not None and not stored.is_deleted

    def discard(self, *, household_id: str, actor: Member, import_id: str) -> ImportJob:
        """Put an import away. Events it already created stay on the calendar.

        `awaiting_upload` is included so an upload the person walked away from can be
        cleared; nothing ever times that state out, and it would otherwise sit in the list
        until the row expires.
        """
        _require_adult(actor)

        def put_away(current: ImportJob) -> None:
            _require_status(
                current,
                ImportStatus.AWAITING_UPLOAD,
                ImportStatus.READY,
                ImportStatus.FAILED,
                ImportStatus.APPLIED,
            )
            current.status = ImportStatus.DISCARDED

        job = self._write(self._load(household_id, import_id), put_away)
        log.info("import_discarded", extra={"import_id": import_id, "actor": actor.member_id})
        return job

    # --- plumbing ---------------------------------------------------------------

    def _require_configured(self) -> tuple[FileStore, Launcher]:
        if self.files is None or self.launcher is None:
            raise ImportRejected("not_configured", "Calendar import is not set up yet.")
        return self.files, self.launcher

    def _load(self, household_id: str, import_id: str) -> ImportJob:
        # The id comes from the URL, so its shape is checked before it becomes a key.
        job = self.repo.get(household_id, import_id) if _IMPORT_ID.fullmatch(import_id) else None
        if job is None:
            _not_found()
        return self._expire(job)

    def _expire(self, job: ImportJob) -> ImportJob:
        """A worker that died cannot say so; its silence is read as a timeout."""
        if job.status not in (ImportStatus.QUEUED, ImportStatus.READING):
            return job
        # Since the last step, not since creation: uploading may have taken a while.
        if self.clock() - job.updated_at <= timedelta(seconds=STALE_AFTER_SECONDS):
            return job
        expired = replace(job, updated_at=self._stamp(job))
        _fail(expired, ImportErrorCode.TIMEOUT, TIMED_OUT)
        if self.repo.save(expired, read_at=job.updated_at):
            log.warning("import_timed_out", extra={"import_id": job.import_id})
            return expired
        # Beaten to it - by the worker, just in time, or by another reader.
        return self.repo.get(job.household_id, job.import_id) or expired

    def _write(self, job: ImportJob, change: Callable[[ImportJob], None]) -> ImportJob:
        """Apply `change` to the latest version of an import and store it.

        `change` runs again on a fresh copy when someone else wrote in between, so it must
        re-check whatever it relies on.
        """
        for _ in range(MAX_WRITE_ATTEMPTS):
            read_at = job.updated_at
            change(job)
            job.updated_at = self._stamp(job)
            if self.repo.save(job, read_at=read_at):
                return job
            fresh = self.repo.get(job.household_id, job.import_id)
            if fresh is None:
                _not_found()
            job = fresh
        raise ImportRejected("conflict", "This import is being changed elsewhere. Try again.")

    def _stamp(self, job: ImportJob) -> datetime:
        # Strictly later than the last write, because `save` uses it as the row's version.
        return max(self.clock(), job.updated_at + timedelta(microseconds=1))


# --- checks -------------------------------------------------------------------


def _not_found() -> NoReturn:
    raise ImportRejected("not_found", "Import not found.")


def _require_adult(actor: Member) -> None:
    if not actor.is_adult:
        raise ImportRejected("forbidden", "Only adults may import a calendar.")


def _require_status(job: ImportJob, *allowed: ImportStatus) -> None:
    if job.status not in allowed:
        raise ImportRejected("conflict", "This import is not at that step.")


def _fail(job: ImportJob, code: ImportErrorCode, message: str) -> None:
    job.status = ImportStatus.FAILED
    job.error_code = code
    job.error_message = message


def _clean(text: str) -> str:
    # A lone surrogate (half an emoji, cut by a length limit) is legal in JSON but no
    # store can encode it.
    return text.encode("utf-8", "replace").decode().strip()


def _check_urls(urls: list[str]) -> list[str]:
    if len(urls) > MAX_URLS:
        raise ImportRejected("validation_error", f"Send at most {MAX_URLS} links.")
    links = [_clean(u) for u in urls]
    if not all(_is_public_https(u) for u in links):
        raise ImportRejected("validation_error", "Links must be complete https:// addresses.")
    return list(dict.fromkeys(links))


def _is_public_https(url: str) -> bool:
    """Shape only. Which addresses may be connected to is decided when fetching."""
    if len(url) > MAX_URL_CHARS or any(c.isspace() or not c.isprintable() for c in url):
        return False
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises on a malformed one
    except ValueError:
        return False
    # A link that carries a password would put it in the database and the review.
    return parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc


def _check_files(files: list[FileSpec]) -> list[FileSpec]:
    if len(files) > MAX_FILES:
        raise ImportRejected("validation_error", f"Send at most {MAX_FILES} files.")
    specs: list[FileSpec] = []
    for file in files:
        name = _clean(file.name)
        if not name or len(name) > MAX_FILE_NAME_CHARS:
            raise ImportRejected("validation_error", "A file name is missing or too long.")
        if file.content_type not in ACCEPTED_UPLOAD_TYPES:
            raise ImportRejected("validation_error", "Files must be PDFs or images.")
        if not 0 < file.size <= max_bytes_for(file.content_type):
            raise ImportRejected("validation_error", "A file is empty or too large.")
        specs.append(replace(file, name=name))
    return specs


# --- conversions --------------------------------------------------------------


def url_label(url: str) -> str:
    """Host and path. The query string is where share links keep their secrets."""
    parts = urlsplit(url)
    return f"{parts.hostname}{parts.path.rstrip('/')}"[:MAX_LABEL_CHARS]


def event_id_for(import_id: str, draft_id: str) -> str:
    return f"evt_{hashlib.sha256(f'{import_id}/{draft_id}'.encode()).hexdigest()[:32]}"


def event_span(draft: DraftEvent, tz: str) -> tuple[datetime, datetime]:
    """A draft's household-local dates and times as the stored UTC pair."""
    last_day = draft.end_date or draft.start_date
    if draft.all_day or draft.start_time is None:
        # Stored floating - midnight UTC, end exclusive - like every all-day event.
        return (
            datetime.combine(draft.start_date, time.min, tzinfo=UTC),
            datetime.combine(last_day + timedelta(days=1), time.min, tzinfo=UTC),
        )
    zone = ZoneInfo(tz)
    start = datetime.combine(draft.start_date, draft.start_time, tzinfo=zone).astimezone(UTC)
    if draft.end_time is None:
        end = datetime.combine(last_day, draft.start_time, tzinfo=zone).astimezone(UTC)
    else:
        if last_day == draft.start_date and draft.end_time < draft.start_time:
            last_day += timedelta(days=1)  # a dance that ends at half past midnight
        end = datetime.combine(last_day, draft.end_time, tzinfo=zone).astimezone(UTC)
    if draft.end_time is None or end <= start:
        end = max(end, start) + DEFAULT_DURATION
    return start, end
