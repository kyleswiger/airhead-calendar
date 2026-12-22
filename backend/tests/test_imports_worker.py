"""The import job: claim, read, tidy, mark duplicates, store, clean up."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from types import ModuleType
from typing import Any

import pytest

from airhead.api import deps
from airhead.domain import Visibility
from airhead.imports.fake import FakeExtractor
from airhead.imports.types import (
    MAX_DRAFTS,
    STALE_AFTER_SECONDS,
    Confidence,
    DraftEvent,
    ExtractionRequest,
    ExtractionResult,
    ImportErrorCode,
    ImportStatus,
    SourceKindIn,
    SourceOutcome,
    SourceStatus,
)
from airhead.imports.uploads import prefix_for
from airhead.imports.worker import (
    MAX_STORED_BYTES,
    handler,
    normalize_title,
    run_job,
    time_budget,
)
from airhead.repo.base import RepoError
from airhead.repo.imports import DynamoImportRepo, stored_size
from conftest import TEST_TABLE
from fakes import HOUSEHOLD, ROSTER, TZ, make_event
from test_imports_service import NOW, PDF, World, day

SECRET = "Surprise party"


class StubExtractor:
    """Answers with fixed drafts, or runs `act` instead."""

    def __init__(self, *drafts: DraftEvent, act: Callable[[], object] | None = None, **kw: Any):
        self.requests: list[ExtractionRequest] = []
        self.act = act
        self.result = ExtractionResult(
            drafts=list(drafts), **{"summary": "Kept the music.", "sources": [], **kw}
        )

    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        self.requests.append(request)
        if self.act is not None:
            self.act()
        return self.result


@pytest.fixture
def world(sqlite_conn: Any) -> World:
    return World(sqlite_conn)


def run(world: World, import_id: str, extractor: Any, **kw: Any) -> ImportStatus | None:
    seams: dict[str, Any] = {
        "imports": world.repo,
        "events": world.events,
        "members": world.members,
        "files": world.files,
    }
    return run_job(
        HOUSEHOLD, import_id, extractor=extractor, clock=world.clock, tz=TZ, **{**seams, **kw}
    )


def uploaded(world: World) -> str:
    """A queued import of one link and one PDF that has arrived."""
    job = world.create(
        files=[PDF], note="Orchestra and chess club only", for_member_id="mem_riley"
    ).job
    world.files.put(f"{prefix_for(HOUSEHOLD, job.import_id)}0", b"%PDF-1.7")
    world.act("start", job.import_id)
    return job.import_id


def ok(label: str, kind: SourceKindIn = SourceKindIn.URL) -> SourceOutcome:
    return SourceOutcome(label=label, kind=kind, status=SourceStatus.OK)


# --- the happy path ----------------------------------------------------------


def test_a_read_import_is_ready_for_review(world: World) -> None:
    import_id = uploaded(world)
    extractor = StubExtractor(
        day(),
        sources=[
            SourceOutcome(
                label="example.org/calendar",
                kind=SourceKindIn.URL,
                status=SourceStatus.FAILED,
                detail="The site refused.",
                error_code=ImportErrorCode.FETCH_BLOCKED,
            ),
            ok("calendar.pdf", SourceKindIn.FILE),
            ok("example.org/linked.pdf"),
        ],
    )
    world.clock.at += timedelta(seconds=20)
    assert run(world, import_id, extractor) is ImportStatus.READY

    (request,) = extractor.requests
    assert (request.note, request.for_member_id) == ("Orchestra and chess club only", "mem_riley")
    assert (request.today, request.tz) == (date(2026, 8, 4), TZ)
    assert [m.member_id for m in request.roster] == sorted(m.member_id for m in ROSTER)
    link, file = request.sources
    assert (link.url, link.data) == ("https://example.org/calendar", None)
    assert (file.data, file.content_type) == (b"%PDF-1.7", "application/pdf")

    job = world.stored(import_id)
    assert (job.status, job.summary, job.error_code) == (
        ImportStatus.READY,
        "Kept the music.",
        None,
    )
    assert job.updated_at > job.created_at
    assert [(s.label, s.status, s.detail) for s in job.sources] == [
        ("example.org/calendar", SourceStatus.FAILED, "The site refused."),
        ("calendar.pdf", SourceStatus.OK, None),
        ("example.org/linked.pdf", SourceStatus.OK, None),
    ]
    assert job.sources[0].url == "https://example.org/calendar"
    assert [d.draft_id for d in job.drafts] == ["d_1"]
    assert world.files.objects == {}
    assert world.live(import_id) == []  # nothing reaches the calendar unreviewed


def test_today_is_the_households_day_not_utcs(world: World) -> None:
    world.clock.at = datetime(2026, 8, 5, 3, 0, tzinfo=UTC)
    extractor = StubExtractor(day())
    run(world, world.create().job.import_id, extractor)
    assert extractor.requests[0].today == date(2026, 8, 4)


# --- the claim ---------------------------------------------------------------


def test_a_second_delivery_exits_without_reading(world: World) -> None:
    import_id = uploaded(world)
    second = StubExtractor(day("d_2"))
    first = StubExtractor(day(), act=lambda: run(world, import_id, second))
    assert run(world, import_id, first) is ImportStatus.READY
    assert run(world, import_id, second) is None
    assert second.requests == []
    assert [d.draft_id for d in world.stored(import_id).drafts] == ["d_1"]


def test_an_unclaimed_job_leaves_the_uploads_alone(world: World) -> None:
    job = world.create(files=[PDF]).job
    world.files.put(f"{prefix_for(HOUSEHOLD, job.import_id)}0", b"%PDF")
    assert run(world, job.import_id, StubExtractor(day())) is None
    assert len(world.files.objects) == 1


def test_a_late_result_does_not_revive_a_discarded_import(world: World) -> None:
    import_id = world.create().job.import_id

    def give_up() -> None:
        world.clock.at += timedelta(seconds=STALE_AFTER_SECONDS + 1)
        world.act("discard", import_id)

    assert run(world, import_id, StubExtractor(day(), act=give_up)) is None
    assert world.stored(import_id).status is ImportStatus.DISCARDED


# --- failures ----------------------------------------------------------------


def test_nothing_found_is_a_failure(world: World) -> None:
    import_id = uploaded(world)
    assert run(world, import_id, StubExtractor()) is ImportStatus.FAILED
    job = world.stored(import_id)
    assert job.error_code is ImportErrorCode.NO_EVENTS_FOUND
    assert job.error_message and job.drafts == []
    assert world.files.objects == {}


def test_the_extractors_own_reason_wins(world: World) -> None:
    import_id = world.create().job.import_id
    run(
        world,
        import_id,
        StubExtractor(
            error_code=ImportErrorCode.FETCH_BLOCKED, error_message="Send a PDF instead."
        ),
    )
    job = world.stored(import_id)
    assert (job.error_code, job.error_message) == (
        ImportErrorCode.FETCH_BLOCKED,
        "Send a PDF instead.",
    )


def boom() -> None:
    raise ValueError(f"bad JSON near '{SECRET}'")


def test_any_exception_is_a_generic_failure(world: World) -> None:
    import_id = uploaded(world)
    assert run(world, import_id, StubExtractor(act=boom)) is ImportStatus.FAILED
    job = world.stored(import_id)
    assert job.error_code is ImportErrorCode.MODEL_ERROR
    assert SECRET not in (job.error_message or "")
    assert world.files.objects == {}


def test_a_missing_upload_fails_the_import(world: World) -> None:
    import_id = uploaded(world)
    world.files.objects.clear()
    assert run(world, import_id, StubExtractor(day())) is ImportStatus.FAILED


def test_drafts_that_cannot_be_stored_still_leave_an_answer(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_id = uploaded(world)
    save = world.repo.save

    def too_big(job: Any, **kw: Any) -> bool:
        if job.drafts:
            raise RepoError("Item size has exceeded the maximum allowed size")
        return save(job, **kw)

    monkeypatch.setattr(world.repo, "save", too_big)
    assert run(world, import_id, StubExtractor(day())) is ImportStatus.FAILED
    assert world.stored(import_id).error_code is ImportErrorCode.MODEL_ERROR


def test_uploads_are_deleted_even_when_the_failure_cannot_be_saved(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_id = uploaded(world)

    def down(*_: Any, **__: Any) -> bool:
        raise RepoError("down")

    monkeypatch.setattr(world.repo, "save", down)
    with pytest.raises(RepoError):
        run(world, import_id, StubExtractor(day()))
    assert world.files.objects == {}


def test_a_failed_cleanup_does_not_spoil_the_result(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_id = uploaded(world)

    def denied(_prefix: str) -> None:
        raise RuntimeError("AccessDenied")

    monkeypatch.setattr(world.files, "delete_all", denied)
    assert run(world, import_id, StubExtractor(day())) is ImportStatus.READY
    assert world.stored(import_id).status is ImportStatus.READY


# --- tidying what the model returned -----------------------------------------


def read(world: World, *drafts: DraftEvent) -> list[DraftEvent]:
    import_id = world.create().job.import_id
    run(world, import_id, StubExtractor(*drafts))
    return world.stored(import_id).drafts


def test_unusable_drafts_are_dropped_and_odd_ones_repaired(world: World) -> None:
    found = read(
        world,
        day("d_blank", title="  "),
        day("d_far", start_date=date(9999, 12, 31)),
        day("d_1", title=" Orchestra \n concert ", involves=["mem_riley", "mem_x", "mem_riley"]),
        day("d_1", title="Same id again"),
        day("d_2", all_day=False, tier="T9", end_date=date(2026, 9, 1), note="n" * 500),
        day("d_3", start_time=time(9), event_id="evt_x", duplicate_of_event_id="evt_y"),
        day("d_4", end_date=date(9999, 12, 31)),
    )
    assert [d.draft_id for d in found] == ["d_1", "d_2", "d_3", "d_4"]
    first, second, third, fourth = found
    assert (first.title, first.involves) == ("Orchestra concert", ["mem_riley"])
    assert (second.all_day, second.tier, second.end_date) == (True, "T2", None)
    assert len(second.note or "") == 200
    assert (third.start_time, third.event_id, third.duplicate_of_event_id) == (None, None, None)
    assert fourth.end_date is None


def test_only_unusable_drafts_is_nothing_found(world: World) -> None:
    import_id = world.create().job.import_id
    run(world, import_id, StubExtractor(day(title="")))
    assert world.stored(import_id).error_code is ImportErrorCode.NO_EVENTS_FOUND


def dated(count: int, **kw: Any) -> list[DraftEvent]:
    """Drafts on consecutive days, in date order."""
    first = date(2026, 9, 1)
    return [day(f"d_{n:04}", start_date=first + timedelta(days=n), **kw) for n in range(count)]


def test_the_cap_drops_the_latest_dates_and_says_so(world: World) -> None:
    many = dated(MAX_DRAFTS + 5)
    import_id = world.create().job.import_id
    run(world, import_id, StubExtractor(*reversed(many)))
    job = world.stored(import_id)
    assert [d.draft_id for d in job.drafts] == [d.draft_id for d in many[:MAX_DRAFTS]]
    assert job.summary == (
        "Kept the music. 5 later events were left out: too many to store at once. "
        "Import a shorter range to get the rest."
    )


def test_an_import_that_fits_is_left_alone(world: World) -> None:
    import_id = world.create().job.import_id
    run(world, import_id, StubExtractor(*dated(MAX_DRAFTS)))
    job = world.stored(import_id)
    assert (len(job.drafts), job.summary) == (MAX_DRAFTS, "Kept the music.")


@pytest.mark.parametrize("letter", ["\u00e9", "\u5b66", "\U0001f3ba"])
def test_multi_byte_text_is_trimmed_to_what_dynamo_can_hold(
    world: World, dynamo_resource: Any, letter: str
) -> None:
    text = letter * 200
    many = dated(MAX_DRAFTS, title=text, location=text, note=text, source_label=text)
    world.repo = DynamoImportRepo(TEST_TABLE, resource=dynamo_resource, clock=world.clock)
    world.service = replace(world.service, repo=world.repo)
    import_id = world.create(note=letter * 1000).job.import_id
    assert run(world, import_id, StubExtractor(*many)) is ImportStatus.READY

    job = world.stored(import_id)
    kept = len(job.drafts)
    assert 0 < kept < MAX_DRAFTS
    assert [d.draft_id for d in job.drafts] == [d.draft_id for d in many[:kept]]
    assert f"{MAX_DRAFTS - kept} later events were left out" in (job.summary or "")
    # As much as fits, and with room to spare for one event id per draft.
    size = stored_size(job)
    assert MAX_STORED_BYTES * 0.98 < size < MAX_STORED_BYTES + 500
    for draft in job.drafts:
        draft.event_id = f"evt_{'0' * 32}"
    assert stored_size(job) < 400 * 1024


def test_low_confidence_is_not_selected(world: World) -> None:
    found = read(
        world,
        day("d_1"),
        day("d_2", confidence=Confidence.LOW),
        day("d_3", confidence=Confidence.MEDIUM),
    )
    assert [d.selected_by_default for d in found] == [True, False, True]


# --- duplicates --------------------------------------------------------------


def test_what_is_already_on_the_calendar_is_marked_and_unticked(world: World) -> None:
    midnight = datetime(2026, 9, 7, tzinfo=UTC)
    world.events.put(
        make_event(
            "evt_day",
            title="no school:  LABOR day!",
            start=midnight,
            end=midnight + timedelta(days=1),
            all_day=True,
        )
    )
    # 9 PM on Sep 7 in New York is already Sep 8 in UTC.
    late = datetime(2026, 9, 8, 1, tzinfo=UTC)
    world.events.put(
        make_event(
            "evt_late",
            title="Grandma\u2019s call",
            start=late,
            end=late + timedelta(hours=1),
            visibility=Visibility.ADULTS,
        )
    )
    weekly = datetime(2026, 8, 5, 20, tzinfo=UTC)
    recurring = make_event("evt_weekly", start=weekly, end=weekly + timedelta(hours=1))
    recurring.rrule = "FREQ=WEEKLY"
    world.events.put(recurring)
    gone = make_event("evt_gone", title="Gone", start=midnight, end=midnight, all_day=True)
    gone.deleted_at = NOW
    world.events.put(gone)

    found = read(
        world,
        day("d_1", title="No School - Labor Day"),
        day("d_2", title="Grandma's call", all_day=False, start_time=time(18)),
        day(
            "d_3",
            title="Soccer Practice",
            all_day=False,
            start_date=date(2026, 9, 9),
            start_time=time(16),
        ),
        day("d_4", title="No school, Labor Day", start_date=date(2026, 9, 8)),
        day("d_5", title="No school Labor Day", all_day=False, start_time=time(8)),
        day("d_6", title="Gone"),
    )
    found.sort(key=lambda d: d.draft_id)
    assert [d.duplicate_of_event_id for d in found] == [
        "evt_day",
        "evt_late",
        "evt_weekly",
        None,  # another day
        None,  # not all day
        None,  # deleted
    ]
    assert [d.selected_by_default for d in found] == [False, False, False, True, True, True]


def test_importing_the_same_calendar_twice_unticks_everything(world: World) -> None:
    drafts = [day("d_1"), day("d_2", title="Concert", all_day=False, start_time=time(18, 30))]
    import_id = world.create().job.import_id
    run(world, import_id, StubExtractor(*drafts))
    world.apply(import_id, "d_1", "d_2")
    again = read(world, *drafts)
    assert all(d.duplicate_of_event_id for d in again)
    assert not any(d.selected_by_default for d in again)


@pytest.mark.parametrize(
    ("left", "right", "same"),
    [
        ("No School", "no  school.", True),
        ("Mid-Term Exams", "Mid Term exams", True),
        ("Grandma's", "GRANDMA\u2019S", True),
        ("5th grade", "4th grade", False),
        ("???", "!!!", False),
    ],
)
def test_title_normalisation(left: str, right: str, same: bool) -> None:
    assert (normalize_title(left) == normalize_title(right)) is same


# --- privacy -----------------------------------------------------------------


@pytest.mark.parametrize("fails", [False, True])
def test_the_document_is_never_logged(
    world: World, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    monkeypatch.setattr(logging.getLogger("airhead"), "propagate", True)
    import_id = world.create(note="Private note").job.import_id
    with caplog.at_level(logging.DEBUG, logger="airhead"):
        run(world, import_id, StubExtractor(day(title=SECRET), act=boom if fails else None))
    assert any(r.msg == "import_read" for r in caplog.records)
    logged = " ".join(str(r.__dict__) for r in caplog.records)
    for secret in (SECRET, "Private", "example.org", "Kept the music"):
        assert secret not in logged
    assert all(r.exc_info is None for r in caplog.records)


# --- the Lambda entry point --------------------------------------------------


@pytest.fixture
def lambda_env(world: World, monkeypatch: pytest.MonkeyPatch) -> Any:
    # As in infra/imports.tf: the worker knows the bucket but not its own function name.
    monkeypatch.setenv("AIRHEAD_IMPORT_BUCKET", "uploads-test")
    monkeypatch.delenv("AIRHEAD_IMPORT_FUNCTION", raising=False)
    monkeypatch.setenv("AIRHEAD_IMPORT_MODEL", "model-x")
    monkeypatch.setenv("AIRHEAD_IMPORT_EFFORT", "low")
    monkeypatch.setenv("AIRHEAD_IMPORT_MAX_TOKENS", "1234")
    monkeypatch.setattr(deps, "_s3_files", lambda bucket, region: world.files)
    monkeypatch.setattr(deps, "get_import_repo", lambda: world.repo)
    monkeypatch.setattr(deps, "get_event_repo", lambda: world.events)
    monkeypatch.setattr(deps, "get_member_repo", lambda: world.members)
    monkeypatch.setattr(deps, "get_clock", lambda: world.clock)
    monkeypatch.setattr(deps, "_anthropic_client", lambda: "bedrock")
    deps.get_settings.cache_clear()
    yield
    deps.get_settings.cache_clear()


class FakeContext:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def get_remaining_time_in_millis(self) -> int:
        return int(self.seconds * 1000)


def test_the_time_budget_leaves_room_to_save() -> None:
    assert time_budget(FakeContext(900)) == 855
    assert time_budget(FakeContext(50)) == 30
    assert time_budget(None) == 600


def test_the_handler_builds_the_extractor_from_the_environment(
    world: World, lambda_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[dict[str, Any]] = []

    def build_extractor(**kwargs: Any) -> StubExtractor:
        built.append(kwargs)
        return StubExtractor(day())

    module = ModuleType("airhead.imports.extract")
    module.build_extractor = build_extractor  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "airhead.imports.extract", module)

    import_id = uploaded(world)
    handler({"householdId": HOUSEHOLD, "importId": import_id}, FakeContext(890))
    assert built == [
        {
            "client": "bedrock",
            "model": "model-x",
            "effort": "low",
            "max_tokens": 1234,
            "time_budget": 845,
        }
    ]
    assert world.stored(import_id).status is ImportStatus.READY
    assert world.files.objects == {}


def test_an_extractor_that_cannot_be_built_fails_the_import(
    world: World, lambda_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "airhead.imports.extract", None)  # import raises
    import_id = uploaded(world)
    handler({"householdId": HOUSEHOLD, "importId": import_id}, None)
    assert world.stored(import_id).error_code is ImportErrorCode.MODEL_ERROR


def test_the_handler_needs_its_bucket(lambda_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIRHEAD_IMPORT_BUCKET")
    deps.get_settings.cache_clear()
    with pytest.raises(RuntimeError):
        handler({"householdId": HOUSEHOLD, "importId": "imp_1"}, None)


# --- the dev server's stand-in -----------------------------------------------


def test_the_fake_extractor_is_deterministic_and_applies(world: World) -> None:
    import_id = world.create(for_member_id="mem_riley").job.import_id
    assert run(world, import_id, FakeExtractor()) is ImportStatus.READY
    job = world.stored(import_id)
    again = world.create(for_member_id="mem_riley").job.import_id
    run(world, again, FakeExtractor())
    assert world.stored(again).drafts == job.drafts
    assert {s.status for s in job.sources} == {SourceStatus.OK}
    assert {d.all_day for d in job.drafts} == {True, False}
    assert any(d.end_date for d in job.drafts)
    assert [d.confidence for d in job.drafts if not d.selected_by_default] == [Confidence.LOW]
    assert all(d.start_date > date(2026, 8, 4) for d in job.drafts)
    world.apply(import_id, *[d.draft_id for d in job.drafts])
    assert len(world.live(import_id)) == len(job.drafts)
    assert job.drafts[0].involves == ["mem_riley"]
