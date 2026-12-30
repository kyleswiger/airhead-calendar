"""Reminder persistence, held to one contract across both backends."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from airhead.repo.reminders import (
    MAX_SUBSCRIPTIONS,
    DynamoReminderRepo,
    PushSubscription,
    ReminderRepo,
    ReminderSettings,
    SqliteReminderRepo,
    subscription_id_for,
)
from airhead.repo.sqlite import connect
from conftest import TEST_TABLE

HOUSEHOLD = "hh_family"
NOW = datetime(2026, 9, 1, 21, 0, tzinfo=UTC)
DUE = date(2026, 9, 1)


@dataclass(frozen=True)
class Backend:
    repo: ReminderRepo
    name: str
    raw: Any  # sqlite3.Connection | dynamodb.Table

    def rows(self, table: str, prefix: str) -> list[dict[str, Any]]:
        if self.name == "sqlite":
            return [dict(r) for r in self.raw.execute(f"SELECT * FROM {table}")]
        return [i for i in self.raw.scan()["Items"] if i["SK"].startswith(prefix)]


@pytest.fixture(params=["sqlite", "dynamo"])
def backend(request: pytest.FixtureRequest) -> Iterator[Backend]:
    if request.param == "sqlite":
        conn = connect(":memory:")
        yield Backend(SqliteReminderRepo(conn), "sqlite", conn)
        conn.close()
    else:
        resource = request.getfixturevalue("dynamo_resource")
        yield Backend(
            DynamoReminderRepo(TEST_TABLE, resource=resource), "dynamo", resource.Table(TEST_TABLE)
        )


def device(n: int = 1, **kw: Any) -> PushSubscription:
    fields: dict[str, Any] = {
        "household_id": HOUSEHOLD,
        "member_id": "mem_alex",
        "endpoint": f"https://web.push.apple.com/{n}",
        "p256dh": "point",
        "auth": "secret",
        "created_at": NOW,
    }
    return PushSubscription(**{**fields, **kw})


# --- subscriptions -----------------------------------------------------------


def test_every_field_survives(backend: Backend) -> None:
    full = device(1, label="Alex's phone", last_ok_at=NOW + timedelta(hours=1), failures=2)
    bare = device(2)
    for s in (full, bare):
        assert backend.repo.add_subscription(s)
        assert backend.repo.get_subscription(HOUSEHOLD, "mem_alex", s.subscription_id) == s


def test_the_id_comes_from_the_endpoint() -> None:
    assert subscription_id_for("https://web.push.apple.com/1") == device(1).subscription_id
    assert len(device(1).subscription_id) == len("ps_") + 16
    assert device(1).subscription_id != device(2).subscription_id


def test_subscribing_again_replaces_the_row(backend: Backend) -> None:
    backend.repo.add_subscription(device(1, label="old", failures=3))
    backend.repo.add_subscription(device(1, label="new", p256dh="other"))
    assert backend.repo.list_subscriptions(HOUSEHOLD) == [device(1, label="new", p256dh="other")]


def test_ten_devices_per_member(backend: Backend) -> None:
    for n in range(MAX_SUBSCRIPTIONS):
        assert backend.repo.add_subscription(device(n))
    assert not backend.repo.add_subscription(device(99))
    assert backend.repo.add_subscription(device(3, label="again"))  # not an eleventh
    assert backend.repo.add_subscription(device(99, member_id="mem_sam"))
    assert len(backend.repo.list_subscriptions(HOUSEHOLD, member_id="mem_alex")) == 10


def test_listing_is_per_member_or_per_household(backend: Backend) -> None:
    alex, sam = device(1), device(2, member_id="mem_sam")
    # A member id that starts with another one must not match it.
    alexa = device(3, member_id="mem_alexa")
    for s in (sam, alexa, alex, device(4, household_id="hh_other")):
        backend.repo.add_subscription(s)
    assert backend.repo.list_subscriptions(HOUSEHOLD) == [alex, alexa, sam]
    assert backend.repo.list_subscriptions(HOUSEHOLD, member_id="mem_alex") == [alex]
    assert backend.repo.get_subscription(HOUSEHOLD, "mem_sam", alex.subscription_id) is None


def test_delete(backend: Backend) -> None:
    s = device()
    backend.repo.add_subscription(s)
    assert not backend.repo.delete_subscription(HOUSEHOLD, "mem_sam", s.subscription_id)
    assert backend.repo.delete_subscription(HOUSEHOLD, "mem_alex", s.subscription_id)
    assert not backend.repo.delete_subscription(HOUSEHOLD, "mem_alex", s.subscription_id)
    assert backend.repo.list_subscriptions(HOUSEHOLD) == []


def test_deliveries_are_recorded(backend: Backend) -> None:
    s = device()
    backend.repo.add_subscription(s)
    for _ in range(2):
        backend.repo.record_delivery(s, ok=False, at=NOW)
    assert backend.repo.list_subscriptions(HOUSEHOLD) == [replace(s, failures=2)]
    later = NOW + timedelta(hours=1)
    backend.repo.record_delivery(s, ok=True, at=later)
    assert backend.repo.list_subscriptions(HOUSEHOLD) == [replace(s, last_ok_at=later)]


@pytest.mark.parametrize("ok", [True, False])
def test_a_delivery_to_a_removed_device_does_not_bring_it_back(backend: Backend, ok: bool) -> None:
    backend.repo.record_delivery(device(), ok=ok, at=NOW)
    assert backend.repo.list_subscriptions(HOUSEHOLD) == []


# --- settings ----------------------------------------------------------------


def test_defaults_until_changed(backend: Backend) -> None:
    assert backend.repo.get_settings(HOUSEHOLD) == ReminderSettings(
        enabled=True,
        school_days=(1, 2, 3, 4, 5),
        school_day_time="17:00",
        other_day_time="10:00",
        no_school_dates=(),
    )


def test_settings_survive(backend: Backend) -> None:
    changed = ReminderSettings(
        enabled=False,
        school_days=(1, 7),
        school_day_time="16:15",
        other_day_time="08:00",
        no_school_dates=(date(2026, 9, 7), date(2026, 11, 26)),
    )
    for settings in (ReminderSettings(), changed):
        backend.repo.put_settings(HOUSEHOLD, settings, updated_by="mem_alex", at=NOW)
        assert backend.repo.get_settings(HOUSEHOLD) == settings
    assert backend.repo.get_settings("hh_other") == ReminderSettings()


# --- markers -----------------------------------------------------------------


def test_a_marker_is_written_once(backend: Backend) -> None:
    claim = backend.repo.claim_reminder
    assert claim(HOUSEHOLD, "rtn_1", DUE, at=NOW)
    assert not claim(HOUSEHOLD, "rtn_1", DUE, at=NOW + timedelta(days=1))
    assert claim(HOUSEHOLD, "rtn_1", DUE + timedelta(days=1), at=NOW)
    assert claim(HOUSEHOLD, "rtn_2", DUE, at=NOW)
    assert claim("hh_other", "rtn_1", DUE, at=NOW)
    ninety_days = NOW + timedelta(days=90)
    assert backend.repo.list_markers(HOUSEHOLD) == {
        ("rtn_1", DUE): ninety_days,
        ("rtn_1", DUE + timedelta(days=1)): ninety_days,
        ("rtn_2", DUE): ninety_days,
    }


def test_ttl_is_epoch_seconds(backend: Backend) -> None:
    backend.repo.claim_reminder(HOUSEHOLD, "rtn_1", DUE, at=NOW)
    (row,) = backend.rows("reminder_markers", "REMINDED#")
    assert int(row["ttl"]) == int((NOW + timedelta(days=90)).timestamp())


def test_a_marker_can_be_kept_longer_but_not_created_that_way(backend: Backend) -> None:
    later = NOW + timedelta(days=70)
    backend.repo.extend_marker(HOUSEHOLD, "rtn_1", DUE, at=later)
    assert backend.repo.list_markers(HOUSEHOLD) == {}
    backend.repo.claim_reminder(HOUSEHOLD, "rtn_1", DUE, at=NOW)
    backend.repo.extend_marker(HOUSEHOLD, "rtn_1", DUE, at=later)
    assert backend.repo.list_markers(HOUSEHOLD) == {("rtn_1", DUE): later + timedelta(days=90)}


# --- test pushes -------------------------------------------------------------


def test_tests_are_counted_per_member_and_day(backend: Backend) -> None:
    def count(member: str = "mem_alex", day: date = DUE) -> bool:
        return backend.repo.count_test(HOUSEHOLD, member, day, limit=2, at=NOW)

    assert [count(), count(), count(), count()] == [True, True, False, False]
    assert count(member="mem_sam")
    assert count(day=DUE + timedelta(days=1))
    rows = backend.rows("push_tests", "PUSHTEST#")
    assert sorted(int(r["sent"]) for r in rows) == [1, 1, 2]
    assert {int(r["ttl"]) for r in rows} == {int((NOW + timedelta(days=2)).timestamp())}
