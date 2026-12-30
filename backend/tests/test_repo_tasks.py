"""Task list persistence, held to one contract across both backends."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any

import pytest

from airhead.repo.base import RepoError
from airhead.repo.sqlite import connect
from airhead.repo.tasks import DynamoTaskRepo, SqliteTaskRepo, TaskListConflict, TaskRepo
from airhead.tasks.types import (
    MAX_ITEMS_PER_LIST,
    MAX_NAME,
    MAX_TITLE,
    Period,
    TaskItem,
    TaskList,
    new_item_id,
    new_list_id,
)
from conftest import TEST_TABLE

HOUSEHOLD = "hh_1"
NOW = datetime(2026, 8, 5, 14, 30, 0, 123456, tzinfo=UTC)


@dataclass(frozen=True)
class Backend:
    lists: TaskRepo
    name: str
    raw: Any  # sqlite3.Connection | dynamodb.Table


@pytest.fixture(params=["sqlite", "dynamo"])
def backend(request: pytest.FixtureRequest):
    if request.param == "sqlite":
        conn = connect(":memory:")
        yield Backend(SqliteTaskRepo(conn), "sqlite", conn)
        conn.close()
    else:
        resource = request.getfixturevalue("dynamo_resource")
        yield Backend(
            DynamoTaskRepo(TEST_TABLE, resource=resource), "dynamo", resource.Table(TEST_TABLE)
        )


def make_list(list_id: str = "tl_1", **kw: Any) -> TaskList:
    fields: dict[str, Any] = {
        "household_id": HOUSEHOLD,
        "owner_member_id": "mem_riley",
        "name": "Morning",
        "period": Period.MORNING,
        "adults_can_see": True,
        "items": (
            TaskItem("ti_1", "Brush teeth", date(2026, 8, 5)),
            TaskItem("ti_2", "Pack bag"),
        ),
        "created_by": "mem_alex",
        "created_at": NOW,
        "updated_at": NOW,
    }
    return TaskList(list_id=list_id, **{**fields, **kw})


def ids(found: list[TaskList]) -> set[str]:
    return {t.list_id for t in found}


def test_every_field_survives(backend: Backend) -> None:
    stored = backend.lists.put(make_list())
    assert stored == make_list(rev=1)
    assert backend.lists.get(HOUSEHOLD, "tl_1") == stored


def test_get_is_none_for_an_unknown_id_or_another_household(backend: Backend) -> None:
    backend.lists.put(make_list())
    assert backend.lists.get(HOUSEHOLD, "tl_2") is None
    assert backend.lists.get("hh_2", "tl_1") is None


def test_list_all_is_per_household_and_narrows_to_one_owner(backend: Backend) -> None:
    backend.lists.put(make_list("tl_1"))
    backend.lists.put(make_list("tl_2", owner_member_id="mem_alex"))
    # An owner id that merely starts the same is somebody else.
    backend.lists.put(make_list("tl_3", owner_member_id="mem_riley2"))
    backend.lists.put(make_list("tl_other", household_id="hh_2"))
    assert ids(backend.lists.list_all(HOUSEHOLD)) == {"tl_1", "tl_2", "tl_3"}
    assert ids(backend.lists.list_all(HOUSEHOLD, owner_member_id="mem_riley")) == {"tl_1"}
    assert backend.lists.list_all(HOUSEHOLD, owner_member_id="mem_sam") == []


def test_every_write_bumps_the_revision(backend: Backend) -> None:
    first = backend.lists.put(make_list())
    second = backend.lists.put(replace(first, name="Before school"))
    assert (first.rev, second.rev) == (1, 2)
    assert backend.lists.get(HOUSEHOLD, "tl_1") == second


def test_a_write_from_an_old_read_is_a_conflict_and_changes_nothing(backend: Backend) -> None:
    first = backend.lists.put(make_list())
    won = backend.lists.put(replace(first, name="Won"))
    with pytest.raises(TaskListConflict):
        backend.lists.put(replace(first, name="Lost"))
    assert backend.lists.get(HOUSEHOLD, "tl_1") == won


def test_creating_an_existing_list_is_a_conflict(backend: Backend) -> None:
    stored = backend.lists.put(make_list())
    with pytest.raises(TaskListConflict):
        backend.lists.put(make_list(name="Again"))
    assert backend.lists.get(HOUSEHOLD, "tl_1") == stored


def test_delete_is_real(backend: Backend) -> None:
    stored = backend.lists.put(make_list())
    backend.lists.delete(stored)
    assert backend.lists.get(HOUSEHOLD, "tl_1") is None
    assert backend.lists.list_all(HOUSEHOLD) == []
    if backend.name == "dynamo":
        assert backend.raw.scan()["Items"] == []
    # Neither a late write nor a second delete brings it back or pretends to have worked.
    with pytest.raises(TaskListConflict):
        backend.lists.put(stored)
    with pytest.raises(TaskListConflict):
        backend.lists.delete(stored)
    assert backend.lists.list_all(HOUSEHOLD) == []


def test_delete_from_an_old_read_is_a_conflict(backend: Backend) -> None:
    first = backend.lists.put(make_list())
    second = backend.lists.put(replace(first, adults_can_see=False))
    with pytest.raises(TaskListConflict):
        backend.lists.delete(first)
    assert backend.lists.get(HOUSEHOLD, "tl_1") == second


def test_the_dynamo_row_is_the_contract(dynamo_resource: Any) -> None:
    DynamoTaskRepo(TEST_TABLE, resource=dynamo_resource).put(make_list())
    (row,) = dynamo_resource.Table(TEST_TABLE).scan()["Items"]
    assert row == {
        "PK": "HH#hh_1",
        "SK": "TASKLIST#mem_riley#tl_1",
        "entity": "tasklist",
        "listId": "tl_1",
        "householdId": "hh_1",
        "ownerMemberId": "mem_riley",
        "name": "Morning",
        "period": "morning",
        "adultsCanSee": True,
        "items": [
            {"itemId": "ti_1", "title": "Brush teeth", "doneOn": "2026-08-05"},
            {"itemId": "ti_2", "title": "Pack bag", "doneOn": None},
        ],
        "rev": 1,
        "createdBy": "mem_alex",
        "createdAt": "2026-08-05T14:30:00.123456Z",
        "updatedAt": "2026-08-05T14:30:00.123456Z",
    }


def test_dynamo_reads_past_one_page(dynamo_resource: Any) -> None:
    """A Query page stops at 1 MB, which full lists of non-ASCII titles can pass."""
    repo = DynamoTaskRepo(TEST_TABLE, resource=dynamo_resource)
    items = tuple(TaskItem(new_item_id(), "漢" * MAX_TITLE) for _ in range(MAX_ITEMS_PER_LIST))
    made = {
        repo.put(make_list(new_list_id(), name="漢" * MAX_NAME, items=items)).list_id
        for _ in range(100)
    }
    assert ids(repo.list_all(HOUSEHOLD)) == made
    assert all(repo.get(HOUSEHOLD, list_id) is not None for list_id in list(made)[:3])


def test_an_existing_sqlite_database_gains_the_table(tmp_path: Any) -> None:
    path = tmp_path / "airhead.db"
    connect(path).close()
    stored = SqliteTaskRepo(path).put(make_list())
    assert SqliteTaskRepo(path).get(HOUSEHOLD, "tl_1") == stored


def test_storage_errors_are_translated(sqlite_conn: Any, dynamo_resource: Any) -> None:
    lite = SqliteTaskRepo(sqlite_conn)
    sqlite_conn.execute("DROP TABLE task_lists")
    for repo in (lite, DynamoTaskRepo("no-such-table", resource=dynamo_resource)):
        for call in (
            lambda r=repo: r.list_all(HOUSEHOLD),
            lambda r=repo: r.put(make_list()),
            lambda r=repo: r.delete(make_list(rev=1)),
        ):
            with pytest.raises(RepoError) as caught:
                call()
            assert not isinstance(caught.value, TaskListConflict)
