"""Meal persistence, held to one contract across both backends."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from airhead.meals.types import Meal
from airhead.repo.base import RepoError
from airhead.repo.meals import DynamoMealRepo, MealRepo, SqliteMealRepo
from airhead.repo.sqlite import connect
from conftest import TEST_TABLE

HOUSEHOLD = "hh_1"
NOW = datetime(2026, 8, 5, 14, 30, tzinfo=UTC)
DAY = date(2026, 8, 6)


@dataclass(frozen=True)
class Backend:
    meals: MealRepo
    name: str
    raw: Any  # sqlite3.Connection | dynamodb.Table


@pytest.fixture(params=["sqlite", "dynamo"])
def backend(request: pytest.FixtureRequest) -> Iterator[Backend]:
    if request.param == "sqlite":
        conn = connect(":memory:")
        yield Backend(SqliteMealRepo(conn, clock=lambda: NOW), "sqlite", conn)
        conn.close()
    else:
        resource = request.getfixturevalue("dynamo_resource")
        yield Backend(
            DynamoMealRepo(TEST_TABLE, resource=resource, clock=lambda: NOW),
            "dynamo",
            resource.Table(TEST_TABLE),
        )


def make_meal(day: date = DAY, **kw: Any) -> Meal:
    fields: dict[str, Any] = {
        "household_id": HOUSEHOLD,
        "title": "Tacos",
        "kind": "fresh",
        "updated_by": "mem_alex",
        "updated_at": NOW,
    }
    return Meal(date=day, **{**fields, **kw})


def raw_rows(backend: Backend) -> list[dict[str, Any]]:
    if backend.name == "sqlite":
        return [dict(r) for r in backend.raw.execute("SELECT * FROM meals").fetchall()]
    return backend.raw.scan()["Items"]


def test_every_field_survives(backend: Backend) -> None:
    meal = make_meal(
        kind="leftover", servings=6, eaters=3, leftover_from=date(2026, 8, 4), note="Extra lime"
    )
    backend.meals.put(meal)
    stored = backend.meals.get(HOUSEHOLD, DAY)
    assert stored == meal
    assert type(stored.servings) is int and type(stored.eaters) is int


def test_optional_fields_may_be_absent(backend: Backend) -> None:
    backend.meals.put(make_meal())
    assert backend.meals.get(HOUSEHOLD, DAY) == make_meal()
    if backend.name == "dynamo":
        (item,) = raw_rows(backend)
        assert item["PK"] == "HH#hh_1" and item["SK"] == "MEAL#2026-08-06"
        assert item["entity"] == "meal"
        assert not {"servings", "eaters", "leftoverFrom", "note"} & set(item)


def test_a_second_put_replaces_the_day_whole(backend: Backend) -> None:
    backend.meals.put(make_meal(servings=6, note="Extra lime"))
    chili = make_meal(title="Chili", updated_by="mem_sam", updated_at=NOW + timedelta(minutes=1))
    backend.meals.put(chili)
    assert backend.meals.get(HOUSEHOLD, DAY) == chili
    assert len(raw_rows(backend)) == 1


def test_a_range_is_inclusive_ordered_and_per_household(backend: Backend) -> None:
    for offset in (3, 0, 5, 2, 1, -1):
        backend.meals.put(make_meal(DAY + timedelta(days=offset)))
    backend.meals.put(make_meal(household_id="hh_2"))
    found = backend.meals.list_range(HOUSEHOLD, DAY, DAY + timedelta(days=3))
    assert [m.date for m in found] == [DAY + timedelta(days=i) for i in range(4)]
    assert {m.household_id for m in found} == {HOUSEHOLD}


def test_a_range_follows_every_dynamo_page(dynamo_resource: Any) -> None:
    repo = DynamoMealRepo(TEST_TABLE, resource=dynamo_resource, clock=lambda: NOW)
    for offset in range(3):
        repo.put(make_meal(DAY + timedelta(days=offset)))
    query = repo.table.query
    repo.table.query = lambda **kw: query(**kw, Limit=1)
    assert len(repo.list_range(HOUSEHOLD, DAY, DAY + timedelta(days=9))) == 3


def test_delete_says_whether_there_was_a_meal(backend: Backend) -> None:
    backend.meals.put(make_meal())
    backend.meals.put(make_meal(household_id="hh_2"))
    assert backend.meals.delete(HOUSEHOLD, DAY) is True
    assert backend.meals.get(HOUSEHOLD, DAY) is None
    assert backend.meals.delete(HOUSEHOLD, DAY) is False
    assert backend.meals.get("hh_2", DAY) is not None


def test_ttl_is_epoch_seconds_400_days_after_the_meal(backend: Backend) -> None:
    backend.meals.put(make_meal())
    (row,) = raw_rows(backend)
    midnight = datetime(2026, 8, 6, tzinfo=UTC)
    assert int(row["ttl"]) == int((midnight + timedelta(days=400)).timestamp())


def test_the_last_date_there_is_does_not_overflow(backend: Backend) -> None:
    backend.meals.put(make_meal(date.max))
    assert backend.meals.get(HOUSEHOLD, date.max) == make_meal(date.max)


def test_expired_meals_are_as_good_as_gone(backend: Backend) -> None:
    old, live = NOW.date() - timedelta(days=400), NOW.date() - timedelta(days=399)
    backend.meals.put(make_meal(old))
    backend.meals.put(make_meal(live))
    assert [m.date for m in backend.meals.list_range(HOUSEHOLD, old, DAY)] == [live]
    assert backend.meals.get(HOUSEHOLD, old) is None
    assert backend.meals.delete(HOUSEHOLD, old) is False


def test_both_backends_satisfy_the_protocol(backend: Backend) -> None:
    assert isinstance(backend.meals, MealRepo)


def test_failures_surface_as_repo_errors(dynamo_resource: Any) -> None:
    with pytest.raises(RepoError):
        DynamoMealRepo("no-such-table", resource=dynamo_resource).put(make_meal())
    repo = SqliteMealRepo()
    repo.conn.close()
    with pytest.raises(RepoError):
        repo.put(make_meal())


def test_leftover_portions_need_both_numbers() -> None:
    assert make_meal(servings=6, eaters=4).leftover_portions == 2
    assert make_meal(servings=2, eaters=4).leftover_portions == 0
    assert make_meal(servings=6).leftover_portions is None
    assert replace(make_meal(), eaters=4).leftover_portions is None
