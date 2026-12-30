"""When a household is reminded and who, on a real store with a scripted push service."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from airhead.domain import Member, MemberRole, Routine, Visibility
from airhead.reminders.schedule import (
    SettingsError,
    clean_settings,
    is_school_day,
    may_remind,
    reminder_time,
)
from airhead.reminders.service import run_reminders, send_test
from airhead.reminders.webpush import Delivery, Outcome
from airhead.repo.base import RepoError
from airhead.repo.reminders import PushSubscription, ReminderSettings, SqliteReminderRepo
from airhead.repo.sqlite import connect
from fakes import InMemoryMemberRepo, InMemoryRoutineRepo

HOUSEHOLD = "hh_family"
TZ = "America/New_York"
ALEX, SAM, RILEY = "mem_alex", "mem_sam", "mem_riley"
TUESDAY = date(2026, 9, 1)
NAME = "Clean the zebra tank"


def at(clock: str, day: date = TUESDAY) -> datetime:
    """A household-local time, as the UTC instant the job's clock would give."""
    local = datetime.combine(day, datetime.strptime(clock, "%H:%M").time(), tzinfo=ZoneInfo(TZ))
    return local.astimezone(UTC)


def member(member_id: str, role: MemberRole = MemberRole.ADULT) -> Member:
    return Member(
        member_id=member_id,
        household_id=HOUSEHOLD,
        display_name=member_id.removeprefix("mem_").title(),
        role=role,
        color="#7aa2f7",
    )


def routine(routine_id: str = "rtn_1", **kw: Any) -> Routine:
    fields: dict[str, Any] = {
        "household_id": HOUSEHOLD,
        "name": NAME,
        "owner_member_id": ALEX,
        "due_on": TUESDAY,
    }
    return Routine(routine_id=routine_id, **{**fields, **kw})


def device(member_id: str, n: int = 1, *, endpoint: str | None = None) -> PushSubscription:
    return PushSubscription(
        household_id=HOUSEHOLD,
        member_id=member_id,
        endpoint=endpoint or f"https://web.push.apple.com/private-{member_id}-{n}",
        p256dh="point",
        auth="secret",
        created_at=at("09:00"),
    )


@dataclass
class FakeSender:
    answers: dict[str, Delivery | Exception] = field(default_factory=dict)
    sent: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def send(self, subscription: PushSubscription, payload: dict[str, str]) -> Delivery:
        self.sent.append((subscription.endpoint, payload))
        answer = self.answers.get(subscription.endpoint, Delivery(Outcome.SENT, status=201))
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class World:
    repo: SqliteReminderRepo
    routines: InMemoryRoutineRepo = field(default_factory=InMemoryRoutineRepo)
    sender: FakeSender = field(default_factory=FakeSender)
    members: InMemoryMemberRepo = field(
        default_factory=lambda: InMemoryMemberRepo(
            [member(ALEX), member(SAM), member(RILEY, MemberRole.MINOR)]
        )
    )

    def add(self, *items: Routine | PushSubscription) -> None:
        for item in items:
            if isinstance(item, Routine):
                self.routines.put(item)
            else:
                self.repo.add_subscription(item)

    def configure(self, **kw: Any) -> None:
        settings = ReminderSettings(**kw)
        self.repo.put_settings(HOUSEHOLD, settings, updated_by=ALEX, at=at("09:00"))

    def run(self, now: datetime | None = None, **kw: Any) -> dict[str, int]:
        return run_reminders(
            HOUSEHOLD,
            repo=self.repo,
            routines=self.routines,
            members=self.members,
            sender=self.sender,
            clock=lambda: now or at("17:00"),
            tz=TZ,
            **kw,
        ).as_dict()

    def reached(self) -> list[str]:
        """Whose devices got something, once per push."""
        return sorted(e.split("private-")[1].rsplit("-", 1)[0] for e, _ in self.sender.sent)


@pytest.fixture
def world() -> Iterator[World]:
    conn = connect(":memory:")
    yield World(SqliteReminderRepo(conn))
    conn.close()


def counts(**kw: int) -> dict[str, int]:
    return {"due": 0, "skipped": 0, "errors": 0, "sent": 0, "failed": 0, "dropped": 0, **kw}


# --- who and what ------------------------------------------------------------


def test_the_payload_is_the_routines_name_and_nothing_else(world: World) -> None:
    world.add(routine(interval_note="every month", involves=[SAM], category="pets"), device(ALEX))
    assert world.run() == counts(due=1, sent=1)
    ((_, payload),) = world.sender.sent
    assert payload == {
        "title": "Airhead",
        "body": NAME,
        "tag": "routine-rtn_1",
        "url": "/?tab=routines",
    }


def test_the_owner_and_everyone_involved_on_every_device(world: World) -> None:
    world.add(routine(involves=[RILEY, ALEX]))
    world.add(device(ALEX, 1), device(ALEX, 2), device(RILEY), device(SAM))
    assert world.run() == counts(due=1, sent=3)
    assert world.reached() == [ALEX, ALEX, RILEY]


def test_a_minor_is_not_sent_an_adults_only_routine(world: World) -> None:
    world.add(routine(owner_member_id=SAM, involves=[RILEY], visibility=Visibility.ADULTS))
    world.add(device(SAM), device(RILEY))
    assert world.run() == counts(due=1, sent=1)
    assert world.reached() == [SAM]


def test_adults_only_with_only_a_minor_to_tell_leaves_no_marker(world: World) -> None:
    world.add(routine(owner_member_id=RILEY, visibility=Visibility.ADULTS), device(RILEY))
    assert world.run() == counts(due=1, skipped=1)
    assert world.repo.list_markers(HOUSEHOLD) == set()


def test_somebody_no_longer_on_the_roster_is_not_reminded(world: World) -> None:
    world.add(routine(owner_member_id="mem_gone"), device("mem_gone"))
    assert world.run() == counts(due=1, skipped=1)


def test_a_shared_tablet_gets_it_once(world: World) -> None:
    shared = "https://web.push.apple.com/private-shared-1"
    world.add(routine(involves=[SAM]))
    world.add(device(ALEX, endpoint=shared), device(SAM, endpoint=shared))
    assert world.run() == counts(due=1, sent=1)
    # Both rows are the same device, so both learn how it went.
    assert all(s.last_ok_at == at("17:00") for s in world.repo.list_subscriptions(HOUSEHOLD))


# --- which routines ----------------------------------------------------------


def test_only_live_routines_that_are_due(world: World) -> None:
    tomorrow = TUESDAY + timedelta(days=1)
    world.add(
        routine("rtn_today"),
        routine("rtn_overdue", due_on=TUESDAY - timedelta(days=200)),
        routine("rtn_tomorrow", due_on=tomorrow),
        routine("rtn_undated", due_on=None),
        routine("rtn_paused", paused=True),
        routine("rtn_deleted", deleted_at=at("09:00")),
        device(ALEX),
    )
    assert world.run() == counts(due=2, sent=2)
    assert sorted(p["tag"] for _, p in world.sender.sent) == [
        "routine-rtn_overdue",
        "routine-rtn_today",
    ]


def test_once_per_due_date_however_often_it_runs(world: World) -> None:
    world.add(routine(), device(ALEX))
    assert world.run() == counts(due=1, sent=1)
    assert world.run(at("17:15")) == counts(due=1, skipped=1)
    for days in (1, 2, 30):
        later = at("17:00", TUESDAY + timedelta(days=days))
        assert world.run(later) == counts(due=1, skipped=1)
    assert len(world.sender.sent) == 1


@pytest.mark.parametrize("days", [95, 400])
def test_a_routine_paused_for_long_is_not_reminded_again(world: World, days: int) -> None:
    world.add(routine(), device(ALEX))
    assert world.run() == counts(due=1, sent=1)
    world.add(routine(paused=True))
    assert world.run(at("17:00", TUESDAY + timedelta(days=1))) == counts()
    world.add(routine())
    later = at("17:00", TUESDAY + timedelta(days=days))
    assert world.run(later) == counts(due=1, skipped=1)
    assert len(world.sender.sent) == 1


@pytest.mark.parametrize("days", [95, 400])
def test_reminders_switched_off_for_long_do_not_repeat(world: World, days: int) -> None:
    world.add(routine(), device(ALEX))
    assert world.run() == counts(due=1, sent=1)
    world.configure(enabled=False)
    assert world.run(at("17:00", TUESDAY + timedelta(days=1))) == counts()
    world.configure(enabled=True)
    later = at("17:00", TUESDAY + timedelta(days=days))
    assert world.run(later) == counts(due=1, skipped=1)
    assert len(world.sender.sent) == 1


def test_a_new_due_date_is_reminded_again(world: World) -> None:
    world.add(routine(), device(ALEX))
    world.run()
    snoozed = TUESDAY + timedelta(days=3)
    world.add(routine(due_on=snoozed))
    assert world.run(at("17:00", TUESDAY + timedelta(days=2))) == counts()
    assert world.run(at("17:00", snoozed)) == counts(due=1, sent=1)
    assert len(world.sender.sent) == 2


def test_nobody_to_tell_leaves_no_marker_so_a_later_device_gets_it(world: World) -> None:
    world.add(routine(), device(SAM))
    assert world.run() == counts(due=1, skipped=1)
    assert world.repo.list_markers(HOUSEHOLD) == set()
    world.add(device(ALEX))
    assert world.run(at("17:15")) == counts(due=1, sent=1)


def test_the_marker_is_there_before_the_push(world: World) -> None:
    world.add(routine(), device(ALEX))
    monkey: list[int] = []

    def claim_then_crash(*args: Any, **kw: Any) -> bool:
        assert world.sender.sent == []
        monkey.append(1)
        assert SqliteReminderRepo.claim_reminder(world.repo, *args, **kw)
        raise RuntimeError("killed")

    world.repo.claim_reminder = claim_then_crash  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        world.run()
    del world.repo.claim_reminder
    assert monkey == [1]
    assert world.run(at("17:15")) == counts(due=1, skipped=1)
    assert world.sender.sent == []


def test_losing_the_marker_to_another_run_sends_nothing(world: World) -> None:
    world.add(routine(), device(ALEX))
    world.repo.list_markers = lambda household_id: set()  # type: ignore[method-assign]
    world.run()
    assert world.run() == counts(due=1, skipped=1)
    assert len(world.sender.sent) == 1


def test_a_run_short_of_time_leaves_the_rest_for_the_next(world: World) -> None:
    world.add(*(routine(f"rtn_{n}") for n in range(3)), device(ALEX))
    left = iter([60.0, 34.0, 34.0])
    assert world.run(time_left=lambda: next(left)) == counts(due=3, sent=1, skipped=2)
    assert world.run(at("17:15")) == counts(due=3, sent=2, skipped=1)


# --- when --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("clock", "sent"),
    [("16:59", 0), ("17:00", 1), ("20:59", 1), ("21:00", 0), ("23:30", 0), ("00:15", 0)],
)
def test_the_window(world: World, clock: str, sent: int) -> None:
    world.add(routine(), device(ALEX))
    assert world.run(at(clock))["sent"] == sent
    if not sent:
        assert world.repo.list_markers(HOUSEHOLD) == set()


@pytest.mark.parametrize(
    ("day", "first"),
    [
        (TUESDAY, "17:00"),
        (date(2026, 9, 5), "10:00"),  # Saturday
        (date(2026, 9, 7), "10:00"),  # a Monday without school
    ],
)
def test_school_days_and_other_days(world: World, day: date, first: str) -> None:
    world.configure(no_school_dates=(date(2026, 9, 7),))
    world.add(routine(), device(ALEX))
    just_before = at(first, day) - timedelta(minutes=1)
    assert world.run(just_before) == counts()
    assert world.run(at(first, day)) == counts(due=1, sent=1)


def test_today_is_the_households_not_utcs(world: World) -> None:
    # Friday 20:30 in New York is already Saturday in UTC: a school day, and Saturday's
    # routine is not due yet.
    friday, saturday = date(2026, 9, 4), date(2026, 9, 5)
    now = at("20:30", friday)
    assert now.date() == saturday
    world.configure(other_day_time="06:00", school_day_time="20:45")
    world.add(routine("rtn_fri", due_on=friday), routine("rtn_sat", due_on=saturday), device(ALEX))
    assert world.run(now) == counts()
    assert world.run(at("20:45", friday)) == counts(due=1, sent=1)
    assert world.sender.sent[0][1]["tag"] == "routine-rtn_fri"


def test_switched_off_by_the_household(world: World) -> None:
    world.configure(enabled=False)
    world.add(routine(), device(ALEX))
    assert world.run() == counts()
    assert world.sender.sent == []


# --- failures ----------------------------------------------------------------


@pytest.mark.parametrize("status", [404, 410])
def test_a_forgotten_device_is_dropped(world: World, status: int) -> None:
    dead, live = device(ALEX, 1), device(ALEX, 2)
    world.sender.answers[dead.endpoint] = Delivery(Outcome.GONE, status=status)
    world.add(routine("rtn_1"), routine("rtn_2"), dead, live)
    assert world.run() == counts(due=2, sent=2, dropped=1)  # not tried again for rtn_2
    assert [s.endpoint for s in world.repo.list_subscriptions(HOUSEHOLD)] == [live.endpoint]


def test_a_failure_does_not_stop_the_others(world: World) -> None:
    refused, crashed, fine = device(ALEX, 1), device(ALEX, 2), device(SAM)
    world.sender.answers = {
        refused.endpoint: Delivery(Outcome.FAILED, status=503),
        crashed.endpoint: ValueError("bad key"),
    }
    world.add(routine(involves=[SAM]), refused, crashed, fine)
    assert world.run() == counts(due=1, sent=1, failed=2)
    failures = {s.endpoint: s.failures for s in world.repo.list_subscriptions(HOUSEHOLD)}
    assert failures == {refused.endpoint: 1, crashed.endpoint: 1, fine.endpoint: 0}


def test_a_marker_that_cannot_be_written_stops_only_its_own_routine(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    def claim(household_id: str, routine_id: str, due_on: date, *, at: datetime) -> bool:
        if routine_id == "rtn_1":
            raise RepoError(f"throttled {NAME}")
        return SqliteReminderRepo.claim_reminder(
            world.repo, household_id, routine_id, due_on, at=at
        )

    world.repo.claim_reminder = claim  # type: ignore[method-assign]
    world.add(routine("rtn_1"), routine("rtn_2"), device(ALEX))
    assert world.run() == counts(due=2, sent=1, errors=1)
    assert [p["tag"] for _, p in world.sender.sent] == ["routine-rtn_2"]
    (record,) = [r for r in caplog.records if r.message == "reminder_not_claimed"]
    assert (record.routine_id, record.error_type) == ("rtn_1", "RepoError")
    assert NAME not in str(vars(record))
    # Nothing was claimed for it, so the next run gets another try.
    del world.repo.claim_reminder
    assert world.run(at("17:15")) == counts(due=2, sent=1, skipped=1)


def test_a_failed_write_does_not_stop_the_next_routine(world: World) -> None:
    def broken(*args: Any, **kw: Any) -> None:
        raise RepoError("throttled")

    world.repo.record_delivery = broken  # type: ignore[method-assign]
    world.add(routine("rtn_1"), routine("rtn_2"), device(ALEX))
    assert world.run() == counts(due=2, sent=2)


def test_a_stored_address_that_is_not_a_push_service_is_skipped(world: World) -> None:
    world.add(routine(), device(ALEX, endpoint="https://169.254.169.254/private-x-1"))
    assert world.run() == counts(due=1, skipped=1)
    assert world.sender.sent == [] and world.repo.list_markers(HOUSEHOLD) == set()


def test_logs_never_carry_a_name_or_an_address(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="airhead")
    bad = device(ALEX)
    world.sender.answers[bad.endpoint] = RuntimeError(f"{bad.endpoint} {NAME}")
    world.add(routine(), bad)
    world.run()
    logged = " ".join(str(vars(r)) for r in caplog.records)
    assert "web.push.apple.com" in logged and "RuntimeError" in logged
    for private in ("private-", NAME, "zebra", "secret"):
        assert private not in logged


# --- the test push -----------------------------------------------------------


def test_a_test_push_goes_to_one_device_and_leaves_no_marker(world: World) -> None:
    one, other = device(ALEX, 1), device(ALEX, 2)
    world.add(routine(), one, other)

    def test(member_id: str) -> dict[str, int]:
        return send_test(
            HOUSEHOLD,
            member_id,
            one.subscription_id,
            repo=world.repo,
            sender=world.sender,
            clock=lambda: at("03:00"),
        ).as_dict()

    assert test(ALEX) == counts(sent=1)
    assert test(SAM) == counts()  # not theirs
    ((endpoint, payload),) = world.sender.sent
    assert endpoint == one.endpoint
    assert payload == {
        "title": "Airhead",
        "body": "Reminders are on for this device.",
        "tag": "reminders-test",
        "url": "/?tab=routines",
    }
    assert world.repo.list_markers(HOUSEHOLD) == set()


# --- settings ----------------------------------------------------------------


def test_settings_are_tidied() -> None:
    a, b = date(2026, 9, 7), date(2026, 11, 26)
    tidy = clean_settings(ReminderSettings(school_days=(5, 1, 5), no_school_dates=(b, a, b)))
    assert (tidy.school_days, tidy.no_school_dates) == ((1, 5), (a, b))
    assert clean_settings(replace(tidy, school_days=())).school_days == ()


@pytest.mark.parametrize("clock", ["06:00", "09:45", "20:45"])
def test_times_on_the_grid(clock: str) -> None:
    settings = ReminderSettings(school_day_time=clock, other_day_time=clock)
    assert clean_settings(settings) == settings


@pytest.mark.parametrize(
    "make",
    [
        *(
            lambda s, c=clock, f=name: replace(s, **{f: c})
            for clock in ("05:45", "21:00", "17:10", "7:00", "17:00:00", "", "29:00", "17:00\n")
            for name in ("school_day_time", "other_day_time")
        ),
        lambda s: replace(s, school_days=(0,)),
        lambda s: replace(s, school_days=(8,)),
        lambda s: replace(
            s, no_school_dates=tuple(TUESDAY + timedelta(days=n) for n in range(121))
        ),
    ],
)
def test_settings_that_are_refused(make: Callable[[ReminderSettings], ReminderSettings]) -> None:
    with pytest.raises(SettingsError):
        clean_settings(make(ReminderSettings()))


def test_what_counts_as_a_school_day() -> None:
    settings = ReminderSettings(school_days=(2, 6), no_school_dates=(date(2026, 9, 8),))
    assert is_school_day(settings, TUESDAY)
    assert not is_school_day(settings, date(2026, 9, 8))  # a Tuesday off
    assert not is_school_day(settings, date(2026, 9, 2))
    assert is_school_day(settings, date(2026, 9, 5))
    assert reminder_time(settings, TUESDAY) == "17:00"
    assert reminder_time(settings, date(2026, 9, 2)) == "10:00"
    assert not may_remind(replace(settings, enabled=False), datetime(2026, 9, 1, 18, 0))
