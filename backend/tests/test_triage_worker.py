"""The sweep, end to end on real stores with a scripted model."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from airhead.api import deps
from airhead.domain import Member, MemberRole
from airhead.repo.base import RepoError
from airhead.repo.dynamo import DynamoMemberRepo
from airhead.repo.feedback import DynamoFeedbackRepo, Feedback, SqliteFeedbackRepo
from airhead.repo.sqlite import connect
from airhead.triage import worker
from airhead.triage.outbox import DynamoOutboxRepo, InMemoryOutboxRepo
from airhead.triage.paraphrase import Paraphrase, ParaphraseError
from airhead.triage.worker import SweepResult, run_sweep
from conftest import TEST_TABLE
from fakes import InMemoryMemberRepo

HOUSEHOLD = "hh_family"
NOW = datetime(2026, 8, 5, 2, 30, tzinfo=UTC)  # still the 4th in New York
TZ = "America/New_York"
SECRET = "the zebra mural behind the purple sofa"
IDEA = Paraphrase(
    kind="idea",
    about_app=True,
    area="agenda",
    title="Show the moon phase",
    summary="A family member would like to see the moon phase.",
)


def member(name: str) -> Member:
    return Member(
        member_id=f"mem_{name.lower()}",
        household_id=HOUSEHOLD,
        display_name=name,
        role=MemberRole.ADULT,
        color="#7aa2f7",
    )


def make_note(feedback_id: str = "fb_1", **kw: Any) -> Feedback:
    fields: dict[str, Any] = {
        "household_id": HOUSEHOLD,
        "member_id": "mem_alex",
        "text": SECRET,
        "source": "form",
        "surface": "phone",
        "user_agent": "Mozilla/5.0 (iPhone)",
        "cognito_sub": "sub-1",
        "created_at": NOW,
    }
    return Feedback(feedback_id=feedback_id, **{**fields, **kw})


@dataclass
class Model:
    """Answers in order, then keeps giving the last answer."""

    answers: list[Paraphrase | Exception] = field(default_factory=lambda: [IDEA])
    asked: list[tuple[str, float]] = field(default_factory=list)

    def __call__(self, text: str, *, time_left: float) -> Paraphrase:
        self.asked.append((text, time_left))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class World:
    notes: SqliteFeedbackRepo
    outbox: InMemoryOutboxRepo = field(default_factory=InMemoryOutboxRepo)
    members: InMemoryMemberRepo = field(
        default_factory=lambda: InMemoryMemberRepo([member("Alex"), member("Sam")])
    )

    def sweep(self, *answers: Paraphrase | Exception, **kw: Any) -> SweepResult:
        given: dict[str, Any] = {
            "notes": self.notes,
            "members": self.members,
            "outbox": self.outbox,
            "paraphrase": Model(list(answers) or [IDEA]),
            "clock": lambda: NOW,
            "tz": TZ,
        }
        return run_sweep(HOUSEHOLD, **{**given, **kw})

    def stored(self) -> dict[str, tuple[str | None, int]]:
        found = self.notes.list_recent(HOUSEHOLD, limit=100)
        return {n.feedback_id: (n.triage_status, n.triage_attempts) for n in found}


@pytest.fixture
def world() -> Iterator[World]:
    conn = connect(":memory:")
    yield World(SqliteFeedbackRepo(conn, clock=lambda: NOW))
    conn.close()


def test_an_idea_is_published_without_saying_whose(world: World) -> None:
    world.notes.put(make_note())
    result = world.sweep()
    assert result.counts() == {"published": 1, "left": 0}
    (record,) = world.outbox.list_since(date(2026, 8, 1))
    assert record.created_date == date(2026, 8, 4)  # household-local
    assert (record.kind, record.area, record.via) == ("idea", "agenda", "form")
    assert (record.title, record.summary) == (IDEA.title, IDEA.summary)
    assert (record.surface, record.device_class) == ("phone", "phone")
    assert record.ttl == make_note().expires_at()
    for private in (SECRET, HOUSEHOLD, "mem_alex", "sub-1", "Mozilla"):
        assert private not in repr(record)
    (note,) = world.notes.list_recent(HOUSEHOLD)
    assert (note.triage_status, note.triaged_at) == ("published", NOW)


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"kind": "bug"}, "published"),
        ({"kind": "question"}, "published"),
        ({"kind": "praise"}, "noted"),
        ({"kind": "other"}, "noted"),
        ({"about_app": False}, "private"),
        ({"about_app": False, "kind": "praise"}, "private"),
    ],
)
def test_what_becomes_of_each_kind(world: World, change: dict[str, Any], status: str) -> None:
    world.notes.put(make_note())
    world.sweep(replace(IDEA, **change))
    assert world.stored() == {"fb_1": (status, 0)}
    assert len(world.outbox.records) == (status == "published")


@pytest.mark.parametrize(
    "bad",
    [
        ParaphraseError("not_json"),
        replace(IDEA, summary="Sam would like to see the moon phase."),
        replace(IDEA, title="A picture of the zebra mural behind the purple sofa"),
    ],
)
def test_one_retry_and_then_held(world: World, bad: Paraphrase | Exception) -> None:
    world.notes.put(make_note())
    assert world.sweep(bad).counts() == {"retry": 1, "left": 0}
    assert world.stored() == {"fb_1": (None, 1)}
    assert world.sweep(bad).counts() == {"held": 1, "left": 0}
    assert world.stored() == {"fb_1": ("held", 2)}
    assert world.sweep().results == ()
    assert world.outbox.records == {}


def test_the_retry_can_succeed(world: World) -> None:
    world.notes.put(make_note())
    world.sweep(ParaphraseError("not_json"))
    world.sweep()
    assert world.stored() == {"fb_1": ("published", 1)}


@pytest.mark.parametrize("dry_run", [False, True])
def test_an_outage_stops_the_sweep_and_costs_no_attempts(world: World, dry_run: bool) -> None:
    for i in range(3):
        world.notes.put(make_note(f"fb_{i}", created_at=NOW + timedelta(seconds=i)))
    before = world.stored()
    model = Model([ConnectionError(SECRET)])
    for _ in range(3):  # more often than a note's own failures would be forgiven
        result = world.sweep(paraphrase=model, dry_run=dry_run)
        assert result.counts() == {"error": 1, "left": 2}
        assert result.results[0].reason == "ConnectionError"
    assert len(model.asked) == 3
    assert world.stored() == before
    assert world.sweep().counts() == {"published": 3, "left": 0}


def test_an_error_after_an_answer_does_not_stop_the_sweep(world: World) -> None:
    for i in range(3):
        attempts = 1 if i == 1 else 0
        at = NOW + timedelta(seconds=i)
        world.notes.put(make_note(f"fb_{i}", created_at=at, triage_attempts=attempts))
    result = world.sweep(IDEA, TimeoutError(), IDEA)
    assert result.counts() == {"published": 2, "error": 1, "left": 0}
    assert world.stored()["fb_1"] == (None, 1)


def test_a_failed_model_call_is_logged_as_an_error(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.notes.put(make_note())
    world.sweep(ConnectionError(SECRET))
    (record,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert vars(record)["error_type"] == "ConnectionError"
    assert SECRET not in str(vars(record))


def test_a_second_sweep_has_nothing_to_do(world: World) -> None:
    world.notes.put(make_note())
    world.sweep()
    model = Model()
    assert world.sweep(paraphrase=model) == SweepResult()
    assert model.asked == []


def test_a_name_from_the_roster_is_what_is_checked(world: World) -> None:
    world.notes.put(make_note())
    result = world.sweep(replace(IDEA, title="Riley and the moon"))
    assert result.counts() == {"published": 1, "left": 0}  # not in this household
    world.notes.put(make_note("fb_2"))
    (rejected,) = world.sweep(replace(IDEA, title="Alex's moon")).results
    assert (rejected.status, rejected.reason) == ("retry", "name")


def test_no_roster_means_no_sweep(world: World) -> None:
    world.notes.put(make_note())
    model = Model()
    with pytest.raises(RuntimeError):
        world.sweep(members=InMemoryMemberRepo([]), paraphrase=model)
    assert model.asked == []
    assert world.stored() == {"fb_1": (None, 0)}


def test_dry_run_decides_and_writes_nothing(world: World) -> None:
    world.notes.put(make_note("fb_1"))
    world.notes.put(make_note("fb_2", created_at=NOW + timedelta(seconds=1), triage_attempts=1))
    result = world.sweep(IDEA, ParaphraseError("not_json"), dry_run=True)
    assert [(r.feedback_id, r.status) for r in result.results] == [
        ("fb_1", "published"),
        ("fb_2", "held"),
    ]
    assert world.outbox.records == {}
    assert world.stored() == {"fb_1": (None, 0), "fb_2": (None, 1)}


def test_a_failed_outbox_write_leaves_the_note_untriaged(world: World) -> None:
    class Broken(InMemoryOutboxRepo):
        def put(self, record: Any) -> None:
            raise RepoError("down")

    world.notes.put(make_note())
    assert world.sweep(outbox=Broken()).counts() == {"store_error": 1, "left": 0}
    assert world.stored() == {"fb_1": (None, 0)}


def test_a_note_that_cannot_be_marked_does_not_stop_the_next(world: World) -> None:
    world.notes.put(make_note("fb_1"))
    world.notes.put(make_note("fb_2", created_at=NOW + timedelta(seconds=1)))
    mark = world.notes.mark_triage

    def flaky(note: Feedback, **kw: Any) -> None:
        if note.feedback_id == "fb_1":
            raise RepoError("gone")
        mark(note, **kw)

    world.notes.mark_triage = flaky  # type: ignore[method-assign]
    assert world.sweep().counts() == {"store_error": 1, "published": 1, "left": 0}
    # Published but not marked: the next sweep writes the same record again.
    world.notes.mark_triage = mark  # type: ignore[method-assign]
    world.sweep()
    assert len(world.outbox.records) == 2
    assert world.stored() == {"fb_1": ("published", 0), "fb_2": ("published", 0)}


def test_the_sweep_stops_before_it_runs_out_of_time(world: World) -> None:
    for i in range(5):
        world.notes.put(make_note(f"fb_{i}", created_at=NOW + timedelta(seconds=i)))
    now = 0.0

    class Slow(Model):
        def __call__(self, text: str, *, time_left: float) -> Paraphrase:
            nonlocal now
            now += 25
            return super().__call__(text, time_left=time_left)

    model = Slow()
    result = world.sweep(paraphrase=model, time_left=lambda: 90 - now)
    # Started with 90, 65 and 40 seconds left, and not with 15.
    assert result.counts() == {"published": 3, "left": 2}
    # Each call is told to leave time for writing the answer down.
    assert [left for _, left in model.asked] == [85, 60, 35]
    # The oldest went first; the rest are untouched, and next.
    assert [n.feedback_id for n in world.notes.list_untriaged(HOUSEHOLD)] == ["fb_3", "fb_4"]
    now = 0.0
    assert world.sweep(paraphrase=model, time_left=lambda: 90 - now).left == 0


def test_a_sweep_without_time_starts_nothing(world: World) -> None:
    world.notes.put(make_note())
    model = Model()
    assert world.sweep(paraphrase=model, time_left=lambda: 29.9).counts() == {"left": 1}
    assert model.asked == []


def test_logs_never_carry_the_note_or_the_paraphrase(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="airhead")
    for i in range(4):
        world.notes.put(make_note(f"fb_{i}", created_at=NOW + timedelta(seconds=i)))
    world.sweep(
        IDEA,
        replace(IDEA, summary=f"Alex mentions {SECRET}"),
        ConnectionError(SECRET),
        ParaphraseError("not_json"),
    )
    logged = " ".join(str(vars(r)) for r in caplog.records)
    assert "fb_0" in logged and "published" in logged and "ConnectionError" in logged
    for private in (SECRET, "zebra", "Alex", IDEA.title, IDEA.summary):
        assert private not in logged


# --- the Lambda entry point -----------------------------------------------------------


@pytest.fixture
def deployed(dynamo_resource: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Any]]:
    """The environment Terraform sets, with only the model replaced."""
    monkeypatch.setenv("AIRHEAD_TABLE", TEST_TABLE)
    monkeypatch.setenv("AIRHEAD_TZ", TZ)
    monkeypatch.setenv("AIRHEAD_REPO_BACKEND", "dynamodb")
    monkeypatch.setenv("AIRHEAD_FAMILY_HOUSEHOLD_ID", HOUSEHOLD)
    monkeypatch.setattr(worker, "build_paraphraser", lambda: Model())

    def forget() -> None:
        deps.get_settings.cache_clear()
        deps._repos.cache_clear()

    forget()
    yield lambda context=None: worker.handler({"Records": "ignored"}, context)
    forget()


def test_handler(deployed: Callable[..., Any], dynamo_resource: Any) -> None:
    DynamoMemberRepo(TEST_TABLE, resource=dynamo_resource).put(member("Alex"))
    notes = DynamoFeedbackRepo(TEST_TABLE, resource=dynamo_resource)
    notes.put(make_note(created_at=datetime.now(UTC)))
    short = SimpleNamespace(get_remaining_time_in_millis=lambda: 29_000)
    assert deployed(short) == {"left": 1}
    plenty = SimpleNamespace(get_remaining_time_in_millis=lambda: 119_000)
    assert deployed(plenty) == {"published": 1, "left": 0}
    outbox = DynamoOutboxRepo(TEST_TABLE, resource=dynamo_resource)
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    assert [r.title for r in outbox.list_since(yesterday)] == [IDEA.title]
    assert deployed() == {"left": 0}


def test_handler_without_a_family_household_does_nothing(
    deployed: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AIRHEAD_FAMILY_HOUSEHOLD_ID")
    monkeypatch.setattr(worker, "run_sweep", pytest.fail)
    assert deployed() == {"left": 0}


def test_handler_refuses_a_backend_without_an_outbox(
    deployed: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AIRHEAD_REPO_BACKEND", "sqlite")
    with pytest.raises(RuntimeError):
        deployed()


def test_the_default_deadline_is_ninety_seconds() -> None:
    assert 85 < worker.deadline(None)() <= 90
    assert math.isclose(
        worker.deadline(SimpleNamespace(get_remaining_time_in_millis=lambda: 1500))(), 1.5
    )


def test_model_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    client = object()
    monkeypatch.setattr(deps, "_anthropic_client", lambda: client)
    monkeypatch.setenv("AIRHEAD_TRIAGE_MODEL", "us.anthropic.some-model")
    monkeypatch.setenv("AIRHEAD_TRIAGE_MAX_TOKENS", "900")
    built: Any = worker.build_paraphraser()
    assert (built.client, built.model, built.max_tokens) == (client, "us.anthropic.some-model", 900)
    for unusable in ("", "0", "lots"):
        monkeypatch.setenv("AIRHEAD_TRIAGE_MAX_TOKENS", unusable)
        assert worker.build_paraphraser().max_tokens == 600  # type: ignore[attr-defined]
