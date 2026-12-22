"""Core domain types.

Deliberately dependency-free so both the DynamoDB and SQLite repositories can
import it, and so a future Raspberry Pi deployment does not drag AWS types along.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum


class Tier(StrEnum):
    """Household relevance. The whole product hangs off this."""

    HOUSEHOLD = "T1"  # Constrains someone else - pickups, travel, shared meals.
    PERSONAL = "T2"  # A real commitment that obligates nobody else.
    BUSY = "T3"  # Only means "unavailable". Collapses to a band on the display.


class TierSource(StrEnum):
    AUTO = "auto"
    HUMAN = "human"


class Visibility(StrEnum):
    ALL = "all"
    ADULTS = "adults"


class EventStatus(StrEnum):
    """Whether an event is settled or still a proposal.

    A minor creating an event *for* another member (issue #4) lands it as
    `proposed`; any adult confirms it. Everything else is `confirmed` at birth.
    """

    CONFIRMED = "confirmed"
    PROPOSED = "proposed"


class SourceKind(StrEnum):
    NATIVE = "native"  # Created in Airhead itself.
    GOOGLE = "google"
    CALDAV = "caldav"
    GRAPH = "graph"
    ICS = "ics"
    IMPORT = "import"  # Approved from a calendar someone showed us (IMPORT-CONTRACT).


class MemberRole(StrEnum):
    ADULT = "adult"
    MINOR = "minor"


class IntervalSource(StrEnum):
    """Where a routine's cadence came from (ROUTINES-CONTRACT ground rule 1).

    Ordered by authority: a number a person stated is sticky and nothing
    below it may overwrite it, exactly like `TierSource.HUMAN`.
    """

    HUMAN = "human"  # The person said how often.
    OBSERVED = "observed"  # Median gap between real completions - the household's true cadence.
    CATALOG = "catalog"  # Matched the curated table of common items.
    ESTIMATED = "estimated"  # A model guess, stored with rationale + confidence.


class Anchor(StrEnum):
    ELAPSED = "elapsed"  # Due N days after the last completion (haircut, oil change).
    CALENDAR = "calendar"  # Due on the same month/day every year (holiday lights).


# Which source wins when a merge group picks its canonical record. Lower is better.
SOURCE_PRIORITY: dict[SourceKind, int] = {
    SourceKind.NATIVE: 0,
    SourceKind.GOOGLE: 1,
    SourceKind.GRAPH: 2,
    SourceKind.CALDAV: 3,
    SourceKind.ICS: 4,
    # A one-time reading of a document: anything that still syncs knows better.
    SourceKind.IMPORT: 5,
}


@dataclass(slots=True)
class EventSource:
    kind: SourceKind
    source_id: str | None = None
    external_id: str | None = None
    etag: str | None = None


@dataclass(slots=True)
class Member:
    member_id: str
    household_id: str
    display_name: str
    role: MemberRole
    color: str  # Never the only carrier of identity - the name label is always shown too.
    cognito_sub: str | None = None

    @property
    def is_adult(self) -> bool:
        return self.role is MemberRole.ADULT

    def visibility_scope(self) -> Visibility:
        """The widest visibility this member is ever allowed to see."""
        return Visibility.ADULTS if self.is_adult else Visibility.ALL


@dataclass(slots=True)
class Source:
    source_id: str
    household_id: str
    kind: SourceKind
    owner_member_id: str
    label: str
    default_tier: Tier | None = None  # e.g. a calendar connected as "work" defaults to T3.
    cursor: str | None = None  # syncToken / ctag / ETag, opaque to everything but the adapter.
    last_sync_at: datetime | None = None
    enabled: bool = True


@dataclass(slots=True)
class Event:
    event_id: str
    household_id: str
    title: str
    start_utc: datetime
    end_utc: datetime
    tz: str
    owner_member_id: str
    source: EventSource
    all_day: bool = False
    rrule: str | None = None
    exdates: list[datetime] = field(default_factory=list)
    involves: list[str] = field(default_factory=list)
    location: str | None = None
    tier: Tier = Tier.PERSONAL
    tier_source: TierSource = TierSource.AUTO
    visibility: Visibility = Visibility.ALL
    # Only ever `proposed` for a native event a minor created for someone else;
    # synced events are facts, not proposals.
    status: EventStatus = EventStatus.CONFIRMED
    merge_group_id: str | None = None
    recurrence_parent_id: str | None = None
    recurrence_id: str | None = None  # Original start of the instance this override replaces.
    # Set on the one all-day event a routine owns for its due date; the display
    # renders a DUE chip and a tap-to-complete affordance off it.
    routine_id: str | None = None
    created_by: str | None = None
    updated_at: datetime | None = None
    # Soft delete only. Source records are immutable truth and an unmerge or an
    # "actually, put that back" has to stay possible; a tombstone is swept after 30 days.
    deleted_at: datetime | None = None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def content_hash(self) -> str:
        """Fingerprint of the fields a remote source owns.

        Sync compares this instead of diffing field by field, so locally-owned
        fields (tier, visibility, merge membership) never make an event look
        changed upstream and trigger a pointless write.
        """
        payload = {
            "title": self.title.strip(),
            "start": self.start_utc.isoformat(),
            "end": self.end_utc.isoformat(),
            "tz": self.tz,
            "all_day": self.all_day,
            "rrule": self.rrule or "",
            "location": (self.location or "").strip(),
        }
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()


def apply_remote_update(existing: Event, incoming: Event) -> Event:
    """Merge an upstream pull into the stored event.

    A human tier override is permanent. A re-sync that silently reverted it
    would make every correction on the kitchen display evaporate within 15
    minutes, which is the fastest way to lose trust in the whole system.
    """
    keep_tier = existing.tier_source is TierSource.HUMAN

    incoming.event_id = existing.event_id
    incoming.merge_group_id = existing.merge_group_id
    incoming.visibility = existing.visibility
    incoming.status = existing.status
    incoming.created_by = existing.created_by

    if keep_tier:
        incoming.tier = existing.tier
        incoming.tier_source = TierSource.HUMAN

    return incoming


@dataclass(slots=True)
class Routine:
    """Something the household does every so often - see docs/ROUTINES-CONTRACT.md.

    A routine records when it was *last done* and projects when it is *next due*
    onto the calendar as one all-day event (`due_event_id`). The mental load
    this removes is exactly "how long has it been since we…?".
    """

    routine_id: str
    household_id: str
    name: str
    owner_member_id: str
    category: str = "other"
    interval_days: int | None = None  # None = unknown; the routine is `unscheduled`.
    interval_source: IntervalSource = IntervalSource.ESTIMATED
    interval_note: str | None = None  # One line of "why" - catalog note or model rationale.
    interval_confidence: float | None = None  # 0..1, ESTIMATED only.
    anchor: Anchor = Anchor.ELAPSED
    involves: list[str] = field(default_factory=list)
    tier: Tier = Tier.PERSONAL
    visibility: Visibility = Visibility.ALL
    catalog_key: str | None = None
    last_done_on: date | None = None  # Denormalised from completions.
    due_on: date | None = None  # Projected, or an explicit snooze kept until the next completion.
    due_event_id: str | None = None  # The one calendar event this routine owns.
    paused: bool = False
    created_by: str | None = None
    updated_at: datetime | None = None
    deleted_at: datetime | None = None  # Soft delete, like events.

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    @property
    def interval_is_human(self) -> bool:
        return self.interval_days is not None and self.interval_source is IntervalSource.HUMAN


@dataclass(slots=True)
class Completion:
    """One "we did it" fact. Deleting one is the undo for a mis-tap."""

    completion_id: str
    household_id: str
    routine_id: str
    done_on: date
    by_member_id: str
    note: str | None = None
    created_at: datetime | None = None
