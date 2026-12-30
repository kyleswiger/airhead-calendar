"""Personal task lists (docs/TASKS-CONTRACT.md).

    PK = HH#<hh>   SK = TASKLIST#<ownerMemberId>#<listId>

One row per list with its items embedded: a list is only ever read and written whole.

*Optimistic writes.* Two people can tick the same list at once, and a full replace based
on an old read would silently undo the other tap. Every write therefore names the `rev`
it was read at, bumps it, and raises `TaskListConflict` when the row has moved on.

This layer knows nothing about who may see a list. `airhead.tasks.service` decides that,
and nothing else may call these methods with an actor in hand.

As in `feedback.py`, nothing here imports boto3 at module scope.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from airhead.repo import decode_instant, encode_instant
from airhead.repo.base import RepoError
from airhead.tasks.types import Period, TaskItem, TaskList

DEFAULT_TABLE = "airhead"

_SK_PREFIX = "TASKLIST#"


class TaskListConflict(RepoError):
    """The stored list is not at the revision this write was based on (or is gone)."""


@runtime_checkable
class TaskRepo(Protocol):
    def put(self, task_list: TaskList) -> TaskList:
        """Store a list and return it with its new `rev`.

        A list at `rev` 0 is new and must not exist yet; any other must still be stored
        at that `rev`. Raises `TaskListConflict` otherwise, and writes nothing.
        """
        ...

    def get(self, household_id: str, list_id: str) -> TaskList | None: ...

    def list_all(self, household_id: str, *, owner_member_id: str | None = None) -> list[TaskList]:
        """Every list of the household, or of one member. In no particular order."""
        ...

    def delete(self, task_list: TaskList) -> None:
        """Hard-delete a list, if it is still at `rev`. Raises `TaskListConflict` if not."""
        ...


# --- the document both backends store ----------------------------------------


def _to_doc(task_list: TaskList) -> dict[str, Any]:
    return {
        "entity": "tasklist",
        "listId": task_list.list_id,
        "householdId": task_list.household_id,
        "ownerMemberId": task_list.owner_member_id,
        "name": task_list.name,
        "period": task_list.period.value,
        "adultsCanSee": task_list.adults_can_see,
        "items": [
            {
                "itemId": i.item_id,
                "title": i.title,
                "doneOn": i.done_on.isoformat() if i.done_on else None,
            }
            for i in task_list.items
        ],
        "rev": task_list.rev,
        "createdBy": task_list.created_by,
        "createdAt": encode_instant(task_list.created_at),
        "updatedAt": encode_instant(task_list.updated_at),
    }


def _from_doc(doc: dict[str, Any]) -> TaskList:
    return TaskList(
        list_id=doc["listId"],
        household_id=doc["householdId"],
        owner_member_id=doc["ownerMemberId"],
        name=doc["name"],
        period=Period(doc["period"]),
        adults_can_see=bool(doc["adultsCanSee"]),
        items=tuple(
            TaskItem(
                item_id=i["itemId"],
                title=i["title"],
                done_on=date.fromisoformat(i["doneOn"]) if i.get("doneOn") else None,
            )
            for i in doc["items"]
        ),
        rev=int(doc["rev"]),
        created_by=doc["createdBy"],
        created_at=decode_instant(doc["createdAt"]),
        updated_at=decode_instant(doc["updatedAt"]),
    )


# --- DynamoDB -----------------------------------------------------------------


def _pk(household_id: str) -> str:
    return f"HH#{household_id}"


def _key(task_list: TaskList) -> dict[str, str]:
    return {
        "PK": _pk(task_list.household_id),
        "SK": f"{_SK_PREFIX}{task_list.owner_member_id}#{task_list.list_id}",
    }


@contextmanager
def _translate_dynamo() -> Iterator[None]:
    # Imported inside the guard so the module stays importable without botocore.
    from botocore.exceptions import ClientError

    try:
        yield
    except ClientError as exc:  # Nothing above the repo layer may see a botocore type.
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise TaskListConflict("the list changed since it was read") from exc
        raise RepoError(str(exc)) from exc


class DynamoTaskRepo:
    def __init__(self, table_name: str | None = None, *, resource: Any = None) -> None:
        self.table_name = table_name or os.environ.get("AIRHEAD_TABLE", DEFAULT_TABLE)
        self._resource = resource
        self._table: Any = None

    @property
    def table(self) -> Any:
        # Built lazily so importing this module never needs credentials.
        if self._table is None:
            import boto3

            resource = self._resource or boto3.resource("dynamodb")
            self._table = resource.Table(self.table_name)
        return self._table

    def put(self, task_list: TaskList) -> TaskList:
        from boto3.dynamodb.conditions import Attr

        stored = replace(task_list, rev=task_list.rev + 1)
        unchanged = Attr("rev").eq(task_list.rev) if task_list.rev else Attr("PK").not_exists()
        with _translate_dynamo():
            self.table.put_item(
                Item={**_key(stored), **_to_doc(stored)}, ConditionExpression=unchanged
            )
        return stored

    def get(self, household_id: str, list_id: str) -> TaskList | None:
        # The key holds the owner, whom a caller with only an id does not know. A
        # household has a few dozen small lists at most, so reading them is cheaper
        # than an index.
        found = (t for t in self.list_all(household_id) if t.list_id == list_id)
        return next(found, None)

    def list_all(self, household_id: str, *, owner_member_id: str | None = None) -> list[TaskList]:
        from boto3.dynamodb.conditions import Key

        prefix = _SK_PREFIX if owner_member_id is None else f"{_SK_PREFIX}{owner_member_id}#"
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(household_id))
            & Key("SK").begins_with(prefix),
            # A retry after a conflict has to see the write that won.
            "ConsistentRead": True,
        }
        found: list[TaskList] = []
        with _translate_dynamo():
            while True:
                response = self.table.query(**kwargs)
                found.extend(_from_doc(i) for i in response.get("Items", []))
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    return found
                kwargs["ExclusiveStartKey"] = last_key

    def delete(self, task_list: TaskList) -> None:
        from boto3.dynamodb.conditions import Attr

        with _translate_dynamo():
            self.table.delete_item(
                Key=_key(task_list), ConditionExpression=Attr("rev").eq(task_list.rev)
            )


# --- SQLite -------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_lists (
    household_id    TEXT NOT NULL,
    list_id         TEXT NOT NULL,
    owner_member_id TEXT NOT NULL,
    rev             INTEGER NOT NULL,
    document        TEXT NOT NULL,
    PRIMARY KEY (household_id, list_id)
);
"""


@contextmanager
def _translate_sqlite() -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as exc:  # Nothing above the repo layer may see a sqlite3 type.
        raise RepoError(str(exc)) from exc


class SqliteTaskRepo:
    """Not a test double: pytest and a Pi-only deployment both run against this."""

    def __init__(self, conn_or_path: sqlite3.Connection | str | Path = ":memory:") -> None:
        if isinstance(conn_or_path, sqlite3.Connection):
            self.conn = conn_or_path
            self.conn.row_factory = sqlite3.Row
        else:
            from airhead.repo.sqlite import connect

            self.conn = connect(conn_or_path)
        # Owned by this module, like the turn log, so an existing database gains the
        # table without a migration step.
        with _translate_sqlite():
            self.conn.executescript(_SCHEMA)
            self.conn.commit()

    def put(self, task_list: TaskList) -> TaskList:
        stored = replace(task_list, rev=task_list.rev + 1)
        document = json.dumps(_to_doc(stored))
        with _translate_sqlite():
            if task_list.rev:
                changed = self.conn.execute(
                    "UPDATE task_lists SET rev = ?, document = ? "
                    "WHERE household_id = ? AND list_id = ? AND rev = ?",
                    (stored.rev, document, stored.household_id, stored.list_id, task_list.rev),
                ).rowcount
            else:
                changed = self.conn.execute(
                    "INSERT OR IGNORE INTO task_lists "
                    "(household_id, list_id, owner_member_id, rev, document) VALUES (?,?,?,?,?)",
                    (
                        stored.household_id,
                        stored.list_id,
                        stored.owner_member_id,
                        stored.rev,
                        document,
                    ),
                ).rowcount
            self.conn.commit()
        if not changed:
            raise TaskListConflict("the list changed since it was read")
        return stored

    def get(self, household_id: str, list_id: str) -> TaskList | None:
        with _translate_sqlite():
            row = self.conn.execute(
                "SELECT document FROM task_lists WHERE household_id = ? AND list_id = ?",
                (household_id, list_id),
            ).fetchone()
        return _from_doc(json.loads(row["document"])) if row else None

    def list_all(self, household_id: str, *, owner_member_id: str | None = None) -> list[TaskList]:
        with _translate_sqlite():
            rows = self.conn.execute(
                "SELECT document FROM task_lists "
                "WHERE household_id = ? AND owner_member_id = COALESCE(?, owner_member_id)",
                (household_id, owner_member_id),
            ).fetchall()
        return [_from_doc(json.loads(r["document"])) for r in rows]

    def delete(self, task_list: TaskList) -> None:
        with _translate_sqlite():
            deleted = self.conn.execute(
                "DELETE FROM task_lists WHERE household_id = ? AND list_id = ? AND rev = ?",
                (task_list.household_id, task_list.list_id, task_list.rev),
            ).rowcount
            self.conn.commit()
        if not deleted:
            raise TaskListConflict("the list changed since it was read")
