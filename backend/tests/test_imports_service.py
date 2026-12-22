"""`ImportService`: limits, permissions, the state machine, and what reaches the calendar."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import boto3
import pytest
from moto import mock_aws

from airhead.agenda import build_agenda
from airhead.domain import Event, SourceKind, Tier
from airhead.imports.launch import LambdaLauncher, LocalLauncher
from airhead.imports.service import (
    FileSpec,
    ImportService,
    event_id_for,
    event_span,
    url_label,
)
from airhead.imports.types import (
    APPLY_BATCH,
    IMPORTS_DAILY_CAP,
    MAX_IMAGE_BYTES,
    MAX_PDF_BYTES,
    STALE_AFTER_SECONDS,
    DraftEvent,
    ImportErrorCode,
    ImportJob,
    ImportRejected,
    ImportStatus,
    SourceKindIn,
)
from airhead.imports.uploads import InMemoryFileStore, S3FileStore, prefix_for
from airhead.repo.dynamo import DynamoEventRepo
from airhead.repo.imports import DynamoImportRepo, SqliteImportRepo, new_import_id
from fakes import ALEX, HOUSEHOLD, RILEY, ROSTER, SAM, TZ, InMemoryEventRepo, InMemoryMemberRepo
from test_feedback import Clock

# 4:15 PM on Aug 4 in New York.
NOW = datetime(2026, 8, 4, 20, 15, tzinfo=UTC)
URL = "https://example.org/calendar"
PDF = FileSpec("calendar.pdf", "application/pdf", 1000)
PHOTO = FileSpec("fridge.jpg", "image/jpeg", 2000)


class World:
    """One household's service, with every collaborator in reach."""

    def __init__(self, conn: Any) -> None:
        self.clock = Clock(NOW)
        self.repo = SqliteImportRepo(conn, clock=self.clock)
        self.events = InMemoryEventRepo()
        self.members = InMemoryMemberRepo(ROSTER)
        self.files = InMemoryFileStore()
        self.launched: list[tuple[str, str]] = []
        self.service = ImportService(
            repo=self.repo,
            events=self.events,
            members=self.members,
            clock=self.clock,
            tz=TZ,
            files=self.files,
            launcher=LocalLauncher(lambda hh, i: self.launched.append((hh, i))),
        )

    def create(self, **kw: Any) -> Any:
        fields: dict[str, Any] = {"household_id": HOUSEHOLD, "actor": ALEX, "urls": [URL]}
        return self.service.create(**{**fields, **kw})

    def stored(self, import_id: str) -> ImportJob:
        job = self.repo.get(HOUSEHOLD, import_id)
        assert job is not None
        return job

    def ready(self, *drafts: DraftEvent, **kw: Any) -> str:
        """An import that has been read and waits for review."""
        fields: dict[str, Any] = {
            "import_id": new_import_id(self.clock()),
            "household_id": HOUSEHOLD,
            "status": ImportStatus.READY,
            "created_at": self.clock(),
            "updated_at": self.clock(),
            "created_by": ALEX.member_id,
            "drafts": list(drafts),
        }
        job = ImportJob(**{**fields, **kw})
        self.repo.create(job)
        return job.import_id

    def act(self, verb: str, import_id: str, actor: Any = ALEX, **kw: Any) -> Any:
        method = getattr(self.service, verb)
        return method(household_id=HOUSEHOLD, actor=actor, import_id=import_id, **kw)

    def apply(self, import_id: str, *draft_ids: str, **kw: Any) -> Any:
        return self.act("apply", import_id, draft_ids=list(draft_ids), **kw)

    def live(self, import_id: str) -> list[Event]:
        found = self.events.list_by_source(HOUSEHOLD, import_id)
        return [e for e in found if not e.is_deleted]


@pytest.fixture
def world(sqlite_conn: Any) -> World:
    return World(sqlite_conn)


def day(draft_id: str = "d_1", **kw: Any) -> DraftEvent:
    fields: dict[str, Any] = {
        "title": "No school",
        "all_day": True,
        "start_date": date(2026, 9, 7),
    }
    return DraftEvent(draft_id=draft_id, **{**fields, **kw})


def days(count: int) -> list[DraftEvent]:
    return [day(f"d_{n:03}", start_date=date(2026, 9, 1) + timedelta(days=n)) for n in range(count)]


def refused(code: str, call: Callable[[], object]) -> ImportRejected:
    with pytest.raises(ImportRejected) as caught:
        call()
    assert caught.value.code == code
    return caught.value


# --- creating ----------------------------------------------------------------


def test_links_alone_start_at_once(world: World) -> None:
    created = world.create(
        urls=[f" {URL}/a?key=s3cret ", f"{URL}/a?key=s3cret", f"{URL}/b/"],
        note="  Orchestra and chess club ",
        for_member_id="mem_riley",
        cognito_sub="sub-1",
    )
    job = created.job
    assert created.uploads == []
    assert job.status is ImportStatus.QUEUED
    assert world.launched == [(HOUSEHOLD, job.import_id)]
    assert (job.note, job.created_by, job.for_member_id) == (
        "Orchestra and chess club",
        "mem_alex",
        "mem_riley",
    )
    assert job.cognito_sub == "sub-1"
    assert [s.label for s in job.sources] == ["example.org/calendar/a", "example.org/calendar/b"]
    assert job.sources[0].url == f"{URL}/a?key=s3cret"
    assert world.stored(job.import_id) == job


def test_start_from_urls_is_the_same_path(world: World) -> None:
    job = world.service.start_from_urls(
        household_id=HOUSEHOLD, actor=SAM, urls=[URL], note="", for_member_id=None
    )
    assert job.status is ImportStatus.QUEUED
    assert world.launched == [(HOUSEHOLD, job.import_id)]
    assert world.stored(job.import_id).created_by == "mem_sam"


def test_files_wait_for_their_uploads(world: World) -> None:
    created = world.create(files=[PDF, PHOTO])
    job = created.job
    assert job.status is ImportStatus.AWAITING_UPLOAD
    assert world.launched == []
    assert [s.kind for s in job.sources] == [
        SourceKindIn.URL,
        SourceKindIn.FILE,
        SourceKindIn.FILE,
    ]
    assert [u.file_id for u in created.uploads] == [0, 1]
    key = f"imports/{HOUSEHOLD}/{job.import_id}/1"
    assert created.uploads[1].form.fields["key"] == key == job.sources[2].object_key


@pytest.mark.parametrize(
    "bad",
    [
        {"urls": []},
        {"urls": [URL] * 6},
        {"urls": ["http://example.org/calendar"]},
        {"urls": ["ftp://example.org/x"]},
        {"urls": ["example.org"]},
        {"urls": ["https://"]},
        {"urls": [""]},
        {"urls": ["https://user:pw@example.org/x"]},
        {"urls": ["https://exa mple.org/x"]},
        {"urls": ["https://example.org:port/x"]},
        {"urls": ["https://[::1/x"]},
        {"urls": [f"{URL}?{'x' * 2000}"]},
        {"note": "x" * 1001},
        {"for_member_id": "mem_nobody"},
        {"files": [PDF] * 6},
        {"files": [replace(PDF, name="  ")]},
        {"files": [replace(PDF, name="x" * 201)]},
        {"files": [replace(PDF, content_type="text/html")]},
        {"files": [replace(PDF, size=0)]},
        {"files": [replace(PDF, size=MAX_PDF_BYTES + 1)]},
        {"files": [replace(PHOTO, size=MAX_IMAGE_BYTES + 1)]},
    ],
)
def test_out_of_bounds_requests_store_nothing(world: World, bad: dict[str, Any]) -> None:
    refused("validation_error", lambda: world.create(**bad))
    assert world.repo.list_recent(HOUSEHOLD) == [] and world.launched == []


def test_the_limits_themselves_are_allowed(world: World) -> None:
    world.create(
        urls=[f"{URL}/{n}" for n in range(5)],
        files=[replace(PDF, size=MAX_PDF_BYTES), *[replace(PHOTO, size=MAX_IMAGE_BYTES)] * 4],
        note="x" * 1000,
    )


def test_half_an_emoji_in_the_note_can_still_be_stored(world: World) -> None:
    job = world.create(note="orchestra \ud83d").job
    assert world.stored(job.import_id).note == "orchestra ?"


def test_the_daily_cap_resets_at_local_midnight(world: World) -> None:
    assert IMPORTS_DAILY_CAP == 10
    for _ in range(IMPORTS_DAILY_CAP):
        world.create()
    # 11:59:59 PM in New York: already Aug 5 in UTC, still the same household day.
    world.clock.at = datetime(2026, 8, 5, 3, 59, 59, tzinfo=UTC)
    refused("rate_limited", world.create)
    refused("rate_limited", lambda: world.create(files=[PDF]))
    assert len(world.launched) == IMPORTS_DAILY_CAP
    world.clock.at += timedelta(seconds=1)
    world.create()


def test_a_launch_that_fails_is_recorded_and_refused(world: World) -> None:
    def broken(_hh: str, _import: str) -> None:
        raise RuntimeError("AccessDenied")

    service = replace(world.service, launcher=LocalLauncher(broken))
    refused(
        "not_configured",
        lambda: service.create(household_id=HOUSEHOLD, actor=ALEX, urls=[URL]),
    )
    (job,) = world.repo.list_recent(HOUSEHOLD)
    assert (job.status, job.error_code) == (ImportStatus.FAILED, ImportErrorCode.MODEL_ERROR)


@pytest.mark.parametrize("missing", ["files", "launcher"])
def test_both_halves_must_be_configured(world: World, missing: str) -> None:
    waiting = world.create(files=[PDF]).job
    service = replace(world.service, **{missing: None})
    assert world.service.config().enabled is True
    assert service.config().enabled is False
    refused(
        "not_configured",
        lambda: service.create(household_id=HOUSEHOLD, actor=ALEX, urls=[URL]),
    )
    refused(
        "not_configured",
        lambda: service.start(household_id=HOUSEHOLD, actor=ALEX, import_id=waiting.import_id),
    )


def test_a_minor_may_read_but_not_write(world: World) -> None:
    refused("forbidden", lambda: world.create(actor=RILEY))
    import_id = world.ready(day())
    refused("forbidden", lambda: world.act("start", import_id, RILEY))
    refused("forbidden", lambda: world.apply(import_id, "d_1", actor=RILEY))
    refused("forbidden", lambda: world.act("undo", import_id, RILEY))
    refused("forbidden", lambda: world.act("discard", import_id, RILEY))
    assert world.service.get(household_id=HOUSEHOLD, import_id=import_id).drafts


# --- starting an uploaded import ---------------------------------------------


def test_start_queues_once_everything_arrived(world: World) -> None:
    job = world.create(urls=[], files=[PDF, PHOTO]).job
    prefix = prefix_for(HOUSEHOLD, job.import_id)
    world.files.put(f"{prefix}0", b"%PDF")

    refused("validation_error", lambda: world.act("start", job.import_id))
    assert world.stored(job.import_id).status is ImportStatus.AWAITING_UPLOAD

    world.files.put(f"{prefix}1", b"\xff\xd8")
    assert world.act("start", job.import_id).status is ImportStatus.QUEUED
    assert world.stored(job.import_id).status is ImportStatus.QUEUED
    assert world.launched == [(HOUSEHOLD, job.import_id)]

    refused("conflict", lambda: world.act("start", job.import_id))
    assert len(world.launched) == 1


@pytest.mark.parametrize("size", [0, MAX_IMAGE_BYTES + 1])
def test_start_checks_the_size_that_arrived_not_the_declared_one(world: World, size: int) -> None:
    job = world.create(files=[PHOTO]).job
    world.files.put(f"{prefix_for(HOUSEHOLD, job.import_id)}0", b"x" * size)
    refused("validation_error", lambda: world.act("start", job.import_id))
    assert world.launched == []


def test_two_starts_at_once_launch_one_job(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    job = world.create(files=[PHOTO]).job
    world.files.put(f"{prefix_for(HOUSEHOLD, job.import_id)}0", b"x")
    sizes = world.files.sizes

    def meanwhile(prefix: str) -> dict[str, int]:
        # The other tap gets all the way through while this one checks the files.
        monkeypatch.setattr(world.files, "sizes", sizes)
        world.act("start", job.import_id)
        return sizes(prefix)

    monkeypatch.setattr(world.files, "sizes", meanwhile)
    refused("conflict", lambda: world.act("start", job.import_id))
    assert len(world.launched) == 1


# --- reading back ------------------------------------------------------------


@pytest.mark.parametrize("import_id", ["nope", "imp_", "imp_" + "0" * 20, "imp_1/../x", "x" * 5000])
def test_an_unknown_id_is_not_found(world: World, import_id: str) -> None:
    refused("not_found", lambda: world.service.get(household_id=HOUSEHOLD, import_id=import_id))
    refused("not_found", lambda: world.apply(import_id, "d_1"))


def test_another_household_cannot_read_it(world: World) -> None:
    import_id = world.ready(day())
    refused("not_found", lambda: world.service.get(household_id="hh_2", import_id=import_id))


@pytest.mark.parametrize("status", [ImportStatus.QUEUED, ImportStatus.READING])
@pytest.mark.parametrize("read", ["get", "list"])
def test_a_silent_job_times_out_and_stays_that_way(
    world: World, status: ImportStatus, read: str
) -> None:
    import_id = world.create().job.import_id
    if status is ImportStatus.READING:
        world.clock.at += timedelta(seconds=STALE_AFTER_SECONDS - 60)
        assert world.repo.claim(HOUSEHOLD, import_id, at=world.clock())

    def look() -> ImportJob:
        if read == "list":
            return world.service.list(household_id=HOUSEHOLD, limit=10)[0]
        return world.service.get(household_id=HOUSEHOLD, import_id=import_id)

    # Counted from the last step: the wait in the queue is not held against the reading.
    world.clock.at += timedelta(seconds=STALE_AFTER_SECONDS)
    assert look().status is status
    world.clock.at += timedelta(seconds=1)
    timed_out = look()
    assert (timed_out.status, timed_out.error_code) == (
        ImportStatus.FAILED,
        ImportErrorCode.TIMEOUT,
    )
    assert timed_out.error_message
    assert world.stored(import_id) == timed_out


def test_a_result_that_lands_just_in_time_is_not_overwritten(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_id = world.create().job.import_id
    world.clock.at += timedelta(seconds=STALE_AFTER_SECONDS + 1)
    save = world.repo.save

    def just_in_time(job: ImportJob, *, read_at: datetime) -> bool:
        monkeypatch.setattr(world.repo, "save", save)
        done = replace(world.stored(import_id), status=ImportStatus.READY, drafts=[day()])
        done.updated_at = world.clock()
        assert save(done, read_at=read_at)
        return save(job, read_at=read_at)

    monkeypatch.setattr(world.repo, "save", just_in_time)
    job = world.service.get(household_id=HOUSEHOLD, import_id=import_id)
    assert job.status is ImportStatus.READY and len(job.drafts) == 1


def test_waiting_for_uploads_never_times_out(world: World) -> None:
    job = world.create(files=[PDF]).job
    world.clock.at += timedelta(hours=2)
    found = world.service.get(household_id=HOUSEHOLD, import_id=job.import_id)
    assert found.status is ImportStatus.AWAITING_UPLOAD


# --- applying ----------------------------------------------------------------


def test_apply_creates_only_what_was_picked(world: World) -> None:
    import_id = world.ready(
        day("d_1", tier="T1", involves=["mem_riley", "mem_gone"], location="School"),
        day("d_2"),
        for_member_id="mem_riley",
    )
    applied = world.apply(import_id, "d_1", actor=SAM)
    (event,) = world.live(import_id)
    assert applied.event_ids == [event.event_id] and applied.skipped == 0
    assert (event.title, event.location, event.tier) == ("No school", "School", Tier.HOUSEHOLD)
    assert (event.owner_member_id, event.created_by) == ("mem_riley", "mem_sam")
    assert event.involves == ["mem_riley"]
    assert (event.source.kind, event.source.source_id, event.source.external_id) == (
        SourceKind.IMPORT,
        import_id,
        "d_1",
    )
    assert (event.all_day, event.tz) == (True, TZ)
    stored = world.stored(import_id)
    assert stored == applied.job
    assert stored.status is ImportStatus.APPLIED
    assert [d.event_id for d in stored.drafts] == [event.event_id, None]


def test_without_a_member_the_event_is_the_acting_adults(world: World) -> None:
    import_id = world.ready(day())
    world.apply(import_id, "d_1", actor=SAM)
    assert world.live(import_id)[0].owner_member_id == "mem_sam"


def test_batches_add_up_and_a_repeat_is_skipped(world: World) -> None:
    drafts = days(75)
    ids = [d.draft_id for d in drafts]
    import_id = world.ready(*drafts)
    assert len(world.apply(import_id, *ids[:APPLY_BATCH]).event_ids) == 60
    second = world.apply(import_id, *ids[50:], ids[74])
    assert (len(second.event_ids), second.skipped) == (15, 10)
    assert second.job.applied_count == 75
    assert len(world.live(import_id)) == 75
    third = world.apply(import_id, *ids[:APPLY_BATCH])
    assert (third.event_ids, third.skipped) == ([], 60)


@pytest.mark.parametrize("ids", [[], ["d_x"], ["d_1", "d_x"], ["d_1"] * 61])
def test_a_bad_batch_creates_nothing(world: World, ids: list[str]) -> None:
    import_id = world.ready(day())
    refused("validation_error", lambda: world.apply(import_id, *ids))
    assert world.live(import_id) == []


def test_a_batch_that_broke_off_can_be_sent_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_id = world.ready(day("d_1"), day("d_2"), day("d_3"))
    put = world.events.put

    def second_write_fails(event: Event) -> Event:
        if event.source.external_id == "d_2":
            raise RuntimeError("throttled")
        return put(event)

    monkeypatch.setattr(world.events, "put", second_write_fails)
    with pytest.raises(RuntimeError):
        world.apply(import_id, "d_1", "d_2", "d_3")
    # What did reach the calendar is on record, so it could be undone.
    assert world.stored(import_id).applied_count == 1

    monkeypatch.setattr(world.events, "put", put)
    again = world.apply(import_id, "d_1", "d_2", "d_3")
    assert (len(again.event_ids), again.skipped) == (2, 1)
    assert len(world.live(import_id)) == 3


def test_events_made_by_a_run_that_died_are_found_not_repeated(world: World) -> None:
    import_id = world.ready(day())
    before = world.stored(import_id)
    world.apply(import_id, "d_1")
    edited = world.live(import_id)[0]
    edited.title = "No school (Labor Day)"
    world.events.put(edited)
    # The Lambda was killed after the events and before the import row.
    assert world.repo.save(before, read_at=world.stored(import_id).updated_at)

    applied = world.apply(import_id, "d_1")
    assert applied.event_ids == [edited.event_id]
    assert [e.title for e in world.live(import_id)] == ["No school (Labor Day)"]


def test_batches_applied_at_the_same_time_both_count(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_id = world.ready(day("d_1"), day("d_2"))
    put = world.events.put

    def meanwhile(event: Event) -> Event:
        monkeypatch.setattr(world.events, "put", put)
        world.apply(import_id, "d_2")
        return put(event)

    monkeypatch.setattr(world.events, "put", meanwhile)
    assert world.apply(import_id, "d_1").job.applied_count == 2
    assert world.stored(import_id).applied_count == 2


def test_overlapping_calls_for_the_same_drafts_share_the_count(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_id = world.ready(day("d_1"), day("d_2"), day("d_3"))
    put = world.events.put
    inner: list[Any] = []

    def meanwhile(event: Event) -> Event:
        monkeypatch.setattr(world.events, "put", put)
        inner.append(world.apply(import_id, "d_1", "d_2"))
        return put(event)

    monkeypatch.setattr(world.events, "put", meanwhile)
    outer = world.apply(import_id, "d_1", "d_2", "d_3")
    assert (len(inner[0].event_ids), inner[0].skipped) == (2, 0)
    assert (outer.event_ids, outer.skipped) == ([event_id_for(import_id, "d_3")], 2)
    assert len(world.live(import_id)) == 3


def test_a_write_that_keeps_losing_gives_up(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    import_id = world.ready(day())
    monkeypatch.setattr(world.repo, "save", lambda *_, **__: False)
    refused("conflict", lambda: world.act("discard", import_id))


# --- dates and times ---------------------------------------------------------


def span(**kw: Any) -> tuple[str, str]:
    start, end = event_span(day(**kw), TZ)
    assert start.tzinfo is UTC and end.tzinfo is UTC
    return start.strftime("%m-%d %H:%M"), end.strftime("%m-%d %H:%M")


def timed(start: str, end: str | None = None, **kw: Any) -> tuple[str, str]:
    times = {"start_time": time.fromisoformat(start)}
    if end:
        times["end_time"] = time.fromisoformat(end)
    return span(all_day=False, **times, **kw)


def test_all_day_events_are_floating_with_an_inclusive_last_day() -> None:
    assert span(start_date=date(2026, 10, 12)) == ("10-12 00:00", "10-13 00:00")
    week = span(start_date=date(2026, 10, 12), end_date=date(2026, 10, 16))
    assert week == ("10-12 00:00", "10-17 00:00")


def test_a_multi_day_break_shows_on_every_day(world: World) -> None:
    import_id = world.ready(day(start_date=date(2026, 11, 25), end_date=date(2026, 11, 27)))
    world.apply(import_id, "d_1")
    view = build_agenda(
        events=world.live(import_id),
        members=ROSTER,
        tz=TZ,
        start=date(2026, 11, 24),
        end=date(2026, 11, 28),
    )
    assert [len(d.events) for d in view.days] == [0, 1, 1, 1, 0]


def test_wall_clock_times_hold_across_the_clock_change() -> None:
    # New York leaves daylight time on Nov 1, 2026: 6:30 PM moves from 22:30 to 23:30 UTC.
    before = timed("18:30", "20:00", start_date=date(2026, 10, 31))
    after = timed("18:30", "20:00", start_date=date(2026, 11, 1))
    assert before == ("10-31 22:30", "11-01 00:00")
    assert after == ("11-01 23:30", "11-02 01:00")
    # And an overnight trip across the change keeps both of its wall-clock ends.
    trip = timed("18:00", "09:00", start_date=date(2026, 10, 31), end_date=date(2026, 11, 1))
    assert trip == ("10-31 22:00", "11-01 14:00")


def test_a_missing_or_impossible_end_becomes_an_hour() -> None:
    assert timed("18:30") == ("09-07 22:30", "09-07 23:30")
    assert timed("18:30", "18:30") == ("09-07 22:30", "09-07 23:30")
    # 2:30 AM does not exist on Mar 14, 2027, and reads as later than 3:00.
    assert timed("02:30", "03:00", start_date=date(2027, 3, 14)) == ("03-14 07:30", "03-14 08:30")


def test_an_end_before_the_start_is_the_next_morning() -> None:
    assert timed("20:00", "00:30") == ("09-08 00:00", "09-08 04:30")


# --- undo and discard --------------------------------------------------------


def test_undo_goes_in_batches_and_reopens_the_review(world: World) -> None:
    drafts = days(75)
    import_id = world.ready(*drafts)
    for i in (0, 60):
        world.apply(import_id, *[d.draft_id for d in drafts[i : i + 60]])

    first = world.act("undo", import_id)
    assert (first.removed, first.remaining) == (60, 15)
    assert first.job.status is ImportStatus.APPLIED and first.job.applied_count == 15
    second = world.act("undo", import_id)
    assert (second.removed, second.remaining) == (15, 0)
    assert second.job.status is ImportStatus.READY and second.job.applied_count == 0
    assert world.live(import_id) == []
    assert len(world.events.list_by_source(HOUSEHOLD, import_id)) == 75  # tombstones

    nothing = world.act("undo", import_id)
    assert (nothing.removed, nothing.remaining) == (0, 0)
    assert nothing.job.status is ImportStatus.READY
    # And the same drafts can be approved again.
    assert len(world.apply(import_id, "d_000").event_ids) == 1
    assert len(world.live(import_id)) == 1


def test_undo_leaves_other_events_and_counts_only_what_it_removed(world: World) -> None:
    first, second = world.ready(day("d_1"), day("d_2")), world.ready(day("d_1"))
    world.apply(first, "d_1", "d_2")
    world.apply(second, "d_1")
    world.events.delete(HOUSEHOLD, event_id_for(first, "d_1"), at=NOW)  # by hand, earlier
    undone = world.act("undo", first)
    assert (undone.removed, undone.remaining) == (1, 0)
    assert len(world.live(second)) == 1


def test_undo_recovers_an_apply_that_never_recorded_its_work(world: World) -> None:
    drafts = days(70)
    import_id = world.ready(*drafts)
    before = world.stored(import_id)
    for i in (0, 60):
        world.apply(import_id, *[d.draft_id for d in drafts[i : i + 60]])
    # The Lambda was killed after the events and before the import row.
    assert world.repo.save(before, read_at=world.stored(import_id).updated_at)

    first = world.act("undo", import_id)
    assert (first.removed, first.remaining) == (60, 10)
    assert first.job.status is ImportStatus.READY
    second = world.act("undo", import_id)
    assert (second.removed, second.remaining) == (10, 0)
    assert world.live(import_id) == []


def test_undo_gets_past_events_that_were_deleted_by_hand(world: World) -> None:
    drafts = days(130)
    import_id = world.ready(*drafts)
    for i in range(0, 130, 60):
        world.apply(import_id, *[d.draft_id for d in drafts[i : i + 60]])
    for draft in drafts[:120]:
        world.events.delete(HOUSEHOLD, event_id_for(import_id, draft.draft_id), at=NOW)

    answers = [world.act("undo", import_id) for _ in range(3)]
    # A call may remove nothing, but it always gets closer: the client loops on `remaining`.
    assert [(a.removed, a.remaining) for a in answers] == [(0, 70), (0, 10), (10, 0)]
    assert answers[-1].job.status is ImportStatus.READY
    assert world.live(import_id) == []


def test_undo_also_takes_back_events_no_draft_points_at(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_id = world.ready(day("d_1"), day("d_2"))
    world.apply(import_id, "d_1", "d_2")
    job = world.stored(import_id)
    job.drafts[1].event_id = None  # the run that made it died before saying so
    assert world.repo.save(job, read_at=job.updated_at)
    # The index lags: it still shows an event that is already gone.
    listed = world.events.list_by_source(HOUSEHOLD, import_id)
    ghost = replace(listed[0], event_id="evt_ghost")
    monkeypatch.setattr(world.events, "list_by_source", lambda *_: [*listed, ghost])

    undone = world.act("undo", import_id)
    assert (undone.removed, undone.remaining) == (2, 0)
    assert undone.job.status is ImportStatus.READY


@pytest.mark.parametrize(
    ("status", "allowed"),
    [
        # An upload the person walked away from can be cleared; nothing else may touch it.
        (ImportStatus.AWAITING_UPLOAD, {"discard"}),
        (ImportStatus.QUEUED, set()),
        (ImportStatus.READING, set()),
        (ImportStatus.READY, {"apply", "undo", "discard"}),
        (ImportStatus.FAILED, {"discard"}),
        (ImportStatus.APPLIED, {"apply", "undo", "discard"}),
        (ImportStatus.DISCARDED, set()),
    ],
)
def test_each_status_allows_only_its_own_steps(
    world: World, status: ImportStatus, allowed: set[str]
) -> None:
    for verb in ("apply", "undo", "discard"):
        import_id = world.ready(day(), status=status)
        kw = {"draft_ids": ["d_1"]} if verb == "apply" else {}
        if verb in allowed:
            world.act(verb, import_id, **kw)
        else:
            refused("conflict", lambda v=verb, i=import_id, k=kw: world.act(v, i, **k))


def test_discard_keeps_the_events(world: World) -> None:
    import_id = world.ready(day())
    world.apply(import_id, "d_1")
    assert world.act("discard", import_id).status is ImportStatus.DISCARDED
    assert world.stored(import_id).status is ImportStatus.DISCARDED
    assert len(world.live(import_id)) == 1


# --- privacy -----------------------------------------------------------------


def test_nothing_the_family_wrote_is_logged(
    world: World, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `airhead` stops propagating once the app configures logging; caplog needs it back.
    monkeypatch.setattr(logging.getLogger("airhead"), "propagate", True)
    with caplog.at_level(logging.DEBUG, logger="airhead"):
        world.create(
            urls=["https://example.org/secret-path?token=hush"],
            note="Private note",
            files=[replace(PDF, name="secret-name.pdf")],
        )
        import_id = world.ready(day(title="Private title"))
        world.apply(import_id, "d_1")
        world.act("undo", import_id)
        world.act("discard", import_id)
    assert {r.msg for r in caplog.records} == {
        "import_created",
        "import_applied",
        "import_undone",
        "import_discarded",
    }
    logged = " ".join(str(r.__dict__) for r in caplog.records)
    for secret in ("Private", "secret", "hush", "example.org"):
        assert secret not in logged


def test_a_label_has_no_query_string() -> None:
    assert url_label("https://Drive.example.org/file/d/1/view?key=x#frag") == (
        "drive.example.org/file/d/1/view"
    )
    assert url_label("https://example.org/") == "example.org"
    assert len(url_label(f"https://example.org/{'x' * 1900}")) == 200


# --- the AWS halves ----------------------------------------------------------


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Any:
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(key, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        yield


def test_the_s3_store_round_trip(aws: Any) -> None:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="uploads-test")
    store = S3FileStore("uploads-test", region="us-east-1")
    assert store.sizes("imports/hh_1/imp_1/") == {}
    for key in ("imports/hh_1/imp_1/0", "imports/hh_1/imp_1/1", "imports/hh_1/imp_2/0"):
        s3.put_object(Bucket="uploads-test", Key=key, Body=b"%PDF")
    assert store.sizes("imports/hh_1/imp_1/") == {
        "imports/hh_1/imp_1/0": 4,
        "imports/hh_1/imp_1/1": 4,
    }
    assert store.read("imports/hh_1/imp_1/0") == b"%PDF"
    store.delete_all("imports/hh_1/imp_1/")
    assert store.sizes("imports/hh_1/") == {"imports/hh_1/imp_2/0": 4}


def test_an_upload_that_could_not_be_deleted_is_reported() -> None:
    class FakeS3:
        def list_objects_v2(self, **_: Any) -> dict[str, Any]:
            return {"Contents": [{"Key": "imports/x/0", "Size": 1}]}

        def delete_objects(self, **_: Any) -> dict[str, Any]:
            return {"Errors": [{"Key": "imports/x/0", "Code": "AccessDenied"}]}

    with pytest.raises(RuntimeError):
        S3FileStore("b", region="us-east-1", client=FakeS3()).delete_all("imports/x/")


def test_the_storage_clients_give_up_in_seconds(aws: Any) -> None:
    # The worker keeps 45 seconds back for its last writes.
    for client in (
        S3FileStore("b", region="us-east-1").client,
        DynamoEventRepo("t").table.meta.client,
        DynamoImportRepo("t").table.meta.client,
    ):
        config = client.meta.config
        attempts = config.retries["total_max_attempts"]
        assert (config.connect_timeout + config.read_timeout) * attempts <= 30


@pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
def test_the_upload_form_is_regional_and_pins_key_type_and_size(aws: Any, region: str) -> None:
    form = S3FileStore("uploads-test", region=region).presign(
        "imports/hh_1/imp_1/0", content_type="application/pdf", max_bytes=MAX_PDF_BYTES
    )
    assert form.url == f"https://uploads-test.s3.{region}.amazonaws.com/"
    assert form.fields["key"] == "imports/hh_1/imp_1/0"
    assert form.fields["Content-Type"] == "application/pdf"
    assert form.fields["x-amz-algorithm"] == "AWS4-HMAC-SHA256"
    conditions = json.loads(base64.b64decode(form.fields["policy"]))["conditions"]
    assert ["content-length-range", 1, MAX_PDF_BYTES] in conditions
    assert {"Content-Type": "application/pdf"} in conditions
    assert {"key": "imports/hh_1/imp_1/0"} in conditions


def test_the_lambda_launcher_sends_the_contracts_payload(aws: Any) -> None:
    class FakeLambda:
        calls: list[dict[str, Any]] = []

        def invoke(self, **kwargs: Any) -> None:
            self.calls.append(kwargs)

    client = FakeLambda()
    LambdaLauncher("import-fn", client=client).launch(household_id="hh_1", import_id="imp_1")
    assert client.calls == [
        {
            "FunctionName": "import-fn",
            "InvocationType": "Event",
            "Payload": b'{"householdId": "hh_1", "importId": "imp_1"}',
        }
    ]
    config = LambdaLauncher("import-fn").client.meta.config
    attempts = config.retries["total_max_attempts"]
    assert (config.connect_timeout + config.read_timeout) * attempts < 15  # the api timeout
