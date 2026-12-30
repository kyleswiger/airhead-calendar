"""The meal plan (docs/MEALS-CONTRACT.md).

    PK = HH#<hh>   SK = MEAL#<YYYY-MM-DD>

One meal per day, so the date is the whole key: a write replaces, and a range is one
key-range query that comes back in date order.

As in `feedback.py`: `ttl` is **epoch seconds**, both backends filter expired rows on
read because DynamoDB's sweep runs late, and nothing here imports boto3 at module scope.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from airhead.meals.types import Meal
from airhead.repo import decode_instant, encode_instant
from airhead.repo.base import RepoError

DEFAULT_TABLE = "airhead"


def _utc_now() -> datetime:
    return datetime.now(UTC)


@runtime_checkable
class MealRepo(Protocol):
    def put(self, meal: Meal) -> None:
        """Create the day's meal, or replace it."""
        ...

    def get(self, household_id: str, day: date) -> Meal | None: ...

    def list_range(self, household_id: str, start: date, end: date) -> list[Meal]:
        """Both ends included, in date order, expired meals excluded."""
        ...

    def delete(self, household_id: str, day: date) -> bool:
        """Remove the day's meal. False when there was none to remove."""
        ...


# --- DynamoDB -----------------------------------------------------------------


def _pk(household_id: str) -> str:
    return f"HH#{household_id}"


def _sk(day: date) -> str:
    return f"MEAL#{day.isoformat()}"


@contextmanager
def _translate_dynamo() -> Iterator[None]:
    # Imported inside the guard so the module stays importable without botocore.
    from botocore.exceptions import ClientError

    try:
        yield
    except ClientError as exc:  # Nothing above the repo layer may see a botocore type.
        raise RepoError(str(exc)) from exc


class DynamoMealRepo:
    def __init__(
        self,
        table_name: str | None = None,
        *,
        resource: Any = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.table_name = table_name or os.environ.get("AIRHEAD_TABLE", DEFAULT_TABLE)
        self._resource = resource
        self._clock = clock
        self._table: Any = None

    @property
    def table(self) -> Any:
        # Built lazily: an agent turn that never mentions food must not pay for a client.
        if self._table is None:
            import boto3

            resource = self._resource or boto3.resource("dynamodb")
            self._table = resource.Table(self.table_name)
        return self._table

    def _live(self, item: dict[str, Any] | None) -> bool:
        return item is not None and int(item["ttl"]) > self._clock().timestamp()

    def put(self, meal: Meal) -> None:
        with _translate_dynamo():
            self.table.put_item(Item=_meal_to_item(meal))

    def get(self, household_id: str, day: date) -> Meal | None:
        with _translate_dynamo():
            response = self.table.get_item(
                Key={"PK": _pk(household_id), "SK": _sk(day)}, ConsistentRead=True
            )
        item = response.get("Item")
        return _item_to_meal(item) if self._live(item) else None

    def list_range(self, household_id: str, start: date, end: date) -> list[Meal]:
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(household_id))
            & Key("SK").between(_sk(start), _sk(end)),
            # The screen re-reads the plan straight after saving a day.
            "ConsistentRead": True,
        }
        found: list[Meal] = []
        with _translate_dynamo():
            while True:
                response = self.table.query(**kwargs)
                found.extend(_item_to_meal(i) for i in response.get("Items", []) if self._live(i))
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    return found
                kwargs["ExclusiveStartKey"] = last_key

    def delete(self, household_id: str, day: date) -> bool:
        with _translate_dynamo():
            response = self.table.delete_item(
                Key={"PK": _pk(household_id), "SK": _sk(day)}, ReturnValues="ALL_OLD"
            )
        return self._live(response.get("Attributes"))


def _meal_to_item(meal: Meal) -> dict[str, Any]:
    item: dict[str, Any] = {
        "PK": _pk(meal.household_id),
        "SK": _sk(meal.date),
        "entity": "meal",
        "householdId": meal.household_id,
        "date": meal.date.isoformat(),
        "title": meal.title,
        "kind": meal.kind,
        "updatedBy": meal.updated_by,
        "updatedAt": encode_instant(meal.updated_at),
        "ttl": meal.expires_at(),
    }
    optional = {
        "servings": meal.servings,
        "eaters": meal.eaters,
        "leftoverFrom": meal.leftover_from.isoformat() if meal.leftover_from else None,
        "note": meal.note,
    }
    item.update({k: v for k, v in optional.items() if v is not None})
    return item


def _item_to_meal(item: dict[str, Any]) -> Meal:
    return Meal(
        household_id=item["householdId"],
        date=date.fromisoformat(item["date"]),
        title=item["title"],
        kind=item["kind"],
        updated_by=item["updatedBy"],
        updated_at=decode_instant(item["updatedAt"]),
        # DynamoDB numbers come back as Decimal.
        servings=int(item["servings"]) if "servings" in item else None,
        eaters=int(item["eaters"]) if "eaters" in item else None,
        leftover_from=date.fromisoformat(item["leftoverFrom"]) if "leftoverFrom" in item else None,
        note=item.get("note"),
    )


# --- SQLite -------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meals (
    household_id  TEXT NOT NULL,
    date          TEXT NOT NULL,
    title         TEXT NOT NULL,
    kind          TEXT NOT NULL,
    servings      INTEGER,
    eaters        INTEGER,
    leftover_from TEXT,
    note          TEXT,
    updated_by    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    ttl           INTEGER NOT NULL,
    PRIMARY KEY (household_id, date)
);
"""


@contextmanager
def _translate_sqlite() -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as exc:  # Nothing above the repo layer may see a sqlite3 type.
        raise RepoError(str(exc)) from exc


class SqliteMealRepo:
    """Not a test double: pytest and a Pi-only deployment both run against this."""

    def __init__(
        self,
        conn_or_path: sqlite3.Connection | str | Path = ":memory:",
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if isinstance(conn_or_path, sqlite3.Connection):
            self.conn = conn_or_path
            self.conn.row_factory = sqlite3.Row
        else:
            from airhead.repo.sqlite import connect

            self.conn = connect(conn_or_path)
        self._clock = clock
        # Owned by this module, so an existing database gains the table without a
        # migration step.
        with _translate_sqlite():
            self.conn.executescript(_SCHEMA)
            self.conn.commit()

    def put(self, meal: Meal) -> None:
        with _translate_sqlite():
            self.conn.execute(
                """
                INSERT OR REPLACE INTO meals (
                    household_id, date, title, kind, servings, eaters, leftover_from,
                    note, updated_by, updated_at, ttl
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    meal.household_id,
                    meal.date.isoformat(),
                    meal.title,
                    meal.kind,
                    meal.servings,
                    meal.eaters,
                    meal.leftover_from.isoformat() if meal.leftover_from else None,
                    meal.note,
                    meal.updated_by,
                    encode_instant(meal.updated_at),
                    meal.expires_at(),
                ),
            )
            self.conn.commit()

    def get(self, household_id: str, day: date) -> Meal | None:
        return next(iter(self.list_range(household_id, day, day)), None)

    def list_range(self, household_id: str, start: date, end: date) -> list[Meal]:
        with _translate_sqlite():
            rows = self.conn.execute(
                """
                SELECT * FROM meals
                WHERE household_id = ? AND date BETWEEN ? AND ? AND ttl > ?
                ORDER BY date
                """,
                (household_id, start.isoformat(), end.isoformat(), self._clock().timestamp()),
            ).fetchall()
        return [_row_to_meal(r) for r in rows]

    def delete(self, household_id: str, day: date) -> bool:
        with _translate_sqlite():
            cursor = self.conn.execute(
                "DELETE FROM meals WHERE household_id = ? AND date = ? AND ttl > ?",
                (household_id, day.isoformat(), self._clock().timestamp()),
            )
            self.conn.commit()
        return cursor.rowcount > 0


def _row_to_meal(row: sqlite3.Row) -> Meal:
    return Meal(
        household_id=row["household_id"],
        date=date.fromisoformat(row["date"]),
        title=row["title"],
        kind=row["kind"],
        updated_by=row["updated_by"],
        updated_at=decode_instant(row["updated_at"]),
        servings=row["servings"],
        eaters=row["eaters"],
        leftover_from=date.fromisoformat(row["leftover_from"]) if row["leftover_from"] else None,
        note=row["note"],
    )
