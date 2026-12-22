"""Shared types for calendar import. Frozen by docs/IMPORT-CONTRACT.md.

Every part of the feature (service, worker, extractor, agent tool) meets here and nowhere
else, so nothing in this module imports from the rest of `airhead.imports`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import StrEnum
from typing import Protocol

from airhead.domain import Member

IMPORTS_DAILY_CAP = 10
MAX_URLS = 5
MAX_FILES = 5
MAX_NOTE_CHARS = 1000
MAX_URL_CHARS = 2000
MAX_PDF_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BYTES = 3_500_000
ACCEPTED_UPLOAD_TYPES = (
    "application/pdf",
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
)
MAX_DOCUMENTS_PER_JOB = 8
MAX_TOTAL_DOCUMENT_BYTES = 12 * 1024 * 1024
MAX_FETCH_BYTES = 8 * 1024 * 1024
FETCH_TIMEOUT_SECONDS = 10
MAX_REDIRECTS = 5
MAX_DRAFTS = 300
APPLY_BATCH = 60
# Longer than the worker Lambda can run (900 s): only a job that died is ever stale.
STALE_AFTER_SECONDS = 960
RETENTION_DAYS = 90


class ImportStatus(StrEnum):
    AWAITING_UPLOAD = "awaiting_upload"
    QUEUED = "queued"
    READING = "reading"
    READY = "ready"
    FAILED = "failed"
    APPLIED = "applied"
    DISCARDED = "discarded"


class ImportErrorCode(StrEnum):
    NOT_CONFIGURED = "not_configured"
    FETCH_BLOCKED = "fetch_blocked"
    FETCH_FAILED = "fetch_failed"
    UNSUPPORTED_TYPE = "unsupported_type"
    TOO_LARGE = "too_large"
    NO_EVENTS_FOUND = "no_events_found"
    MODEL_ERROR = "model_error"
    TIMEOUT = "timeout"


class SourceKindIn(StrEnum):
    URL = "url"
    FILE = "file"


class SourceStatus(StrEnum):
    PENDING = "pending"
    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass(slots=True)
class ImportSource:
    """One thing the person gave us, as stored on the import and shown in the review."""

    kind: SourceKindIn
    label: str  # file name, or URL host + path without the query string
    status: SourceStatus = SourceStatus.PENDING
    detail: str | None = None  # short, person-readable reason when not ok
    url: str | None = None  # kind == url
    object_key: str | None = None  # kind == file
    content_type: str | None = None  # kind == file
    size: int | None = None  # kind == file, as declared by the client


@dataclass(slots=True)
class DraftEvent:
    """A proposed event. Dates and times are household-local wall clock."""

    draft_id: str  # stable within the import: "d_" + 10 hex of a hash of the content
    title: str
    all_day: bool
    start_date: date
    end_date: date | None = None  # inclusive; None = same day
    start_time: time | None = None  # None when all_day
    end_time: time | None = None
    location: str | None = None
    involves: list[str] = field(default_factory=list)  # member ids from the roster
    tier: str = "T2"  # "T1" | "T2" | "T3"
    source_label: str | None = None  # which source it came from
    confidence: Confidence = Confidence.HIGH
    note: str | None = None  # <= 200 chars: why it is included, or what is uncertain
    duplicate_of_event_id: str | None = None  # set by the worker, not the extractor
    event_id: str | None = None  # set by apply
    selected_by_default: bool = True


@dataclass(slots=True)
class ImportJob:
    import_id: str
    household_id: str
    status: ImportStatus
    created_at: datetime  # aware, UTC
    updated_at: datetime
    created_by: str  # member id
    note: str = ""
    for_member_id: str | None = None
    sources: list[ImportSource] = field(default_factory=list)
    summary: str | None = None
    error_code: ImportErrorCode | None = None
    error_message: str | None = None
    drafts: list[DraftEvent] = field(default_factory=list)
    cognito_sub: str | None = None

    @property
    def applied_count(self) -> int:
        return sum(1 for d in self.drafts if d.event_id)


# --- extractor boundary -------------------------------------------------------------


@dataclass(slots=True)
class LoadedSource:
    """An input handed to the extractor: a URL to fetch, or bytes already read."""

    kind: SourceKindIn
    label: str
    url: str | None = None  # kind == url; the extractor fetches it
    data: bytes | None = None  # kind == file
    content_type: str | None = None  # kind == file


@dataclass(slots=True)
class ExtractionRequest:
    note: str
    sources: list[LoadedSource]
    roster: list[Member]
    for_member_id: str | None
    today: date  # household-local
    tz: str  # IANA name


@dataclass(slots=True)
class SourceOutcome:
    label: str
    kind: SourceKindIn
    status: SourceStatus
    detail: str | None = None
    error_code: ImportErrorCode | None = None


@dataclass(slots=True)
class ExtractionResult:
    """What the extractor found. It never raises for a bad source: it reports it here.

    `sources` has one entry per input, in input order, then one per linked document read.
    `error_code` is set only when there is nothing to show (no source readable, or nothing
    found); `drafts` is then empty.
    """

    drafts: list[DraftEvent]
    summary: str  # one or two sentences for the person: what was included and left out
    sources: list[SourceOutcome]
    error_code: ImportErrorCode | None = None
    error_message: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


class Extractor(Protocol):
    def extract(self, request: ExtractionRequest) -> ExtractionResult: ...


# --- service boundary (what the agent tool and the routes call) ----------------------


class ImportRejected(Exception):
    """A request the service refuses. `code` is the HTTP error code from the contract."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code  # forbidden | not_found | conflict | validation_error |
        self.message = message  # rate_limited | not_configured


class ImportStarter(Protocol):
    """The slice of the service the agent tool needs."""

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
        """Create an import from links and start it. Raises ImportRejected."""
        ...
