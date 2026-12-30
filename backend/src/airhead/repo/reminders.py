"""Push subscriptions, reminder settings and "already sent" markers
(docs/REMINDERS-CONTRACT.md § Storage).

    PK = HH#<hh>   SK = PUSHSUB#<memberId>#<subscriptionId>   one device of one member
                   SK = REMINDERCFG                           the household's settings
                   SK = REMINDED#<routineId>#<dueOn>          a reminder that went out
                   SK = PUSHTEST#<memberId>#<localDate>       test pushes sent that day

A marker is never judged by its `ttl` here: one that is still stored still counts, so a
late DynamoDB sweep can only suppress a second reminder, never cause one.

As in `feedback.py`: `ttl` is **epoch seconds**, and nothing imports boto3 at module scope.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from airhead.repo import decode_instant, encode_instant
from airhead.repo.base import RepoError

DEFAULT_TABLE = "airhead"
MAX_SUBSCRIPTIONS = 10
MARKER_TTL = timedelta(days=90)
TEST_COUNT_TTL = timedelta(days=2)


def subscription_id_for(endpoint: str) -> str:
    """The same device always gets the same id, so subscribing again replaces its row."""
    return f"ps_{hashlib.sha256(endpoint.encode()).hexdigest()[:16]}"


@dataclass(frozen=True, slots=True)
class PushSubscription:
    household_id: str
    member_id: str
    endpoint: str
    p256dh: str
    auth: str
    created_at: datetime
    label: str | None = None
    last_ok_at: datetime | None = None
    failures: int = 0

    @property
    def subscription_id(self) -> str:
        return subscription_id_for(self.endpoint)


@dataclass(frozen=True, slots=True)
class ReminderSettings:
    """Times are household local, `HH:MM`. Checked by `airhead.reminders.schedule`."""

    enabled: bool = True
    school_days: tuple[int, ...] = (1, 2, 3, 4, 5)
    school_day_time: str = "17:00"
    other_day_time: str = "10:00"
    no_school_dates: tuple[date, ...] = ()


def _marker_expiry(at: datetime) -> int:
    return int((at + MARKER_TTL).timestamp())


@runtime_checkable
class ReminderRepo(Protocol):
    def add_subscription(self, subscription: PushSubscription) -> bool:
        """Create, or replace the same device's row. False when the member already has
        `MAX_SUBSCRIPTIONS` other devices, and then nothing is stored."""
        ...

    def get_subscription(
        self, household_id: str, member_id: str, subscription_id: str
    ) -> PushSubscription | None: ...

    def list_subscriptions(
        self, household_id: str, *, member_id: str | None = None
    ) -> list[PushSubscription]:
        """One member's devices, or the whole household's, by member and then id."""
        ...

    def delete_subscription(self, household_id: str, member_id: str, subscription_id: str) -> bool:
        """False when there was no such row."""
        ...

    def record_delivery(self, subscription: PushSubscription, *, ok: bool, at: datetime) -> None:
        """Stamp `last_ok_at` and clear the failures, or count one more failure. Does
        nothing when the device was removed in the meantime."""
        ...

    def get_settings(self, household_id: str) -> ReminderSettings:
        """The defaults until somebody changes one."""
        ...

    def put_settings(
        self, household_id: str, settings: ReminderSettings, *, updated_by: str, at: datetime
    ) -> None: ...

    def claim_reminder(
        self, household_id: str, routine_id: str, due_on: date, *, at: datetime
    ) -> bool:
        """Write the marker. False when it is already there: somebody else's reminder."""
        ...

    def list_markers(self, household_id: str) -> dict[tuple[str, date], datetime]:
        """`(routine_id, due_on)` -> when the marker may be swept."""
        ...

    def extend_marker(
        self, household_id: str, routine_id: str, due_on: date, *, at: datetime
    ) -> None:
        """Keep an existing marker for another `MARKER_TTL` from `at`. A marker that is
        gone stays gone."""
        ...

    def count_test(
        self, household_id: str, member_id: str, day: date, *, limit: int, at: datetime
    ) -> bool:
        """Count one test push. False, and not counted, once `limit` were sent that day."""
        ...


# --- DynamoDB -----------------------------------------------------------------

_SETTINGS_SK = "REMINDERCFG"


def _pk(household_id: str) -> str:
    return f"HH#{household_id}"


def _subscription_key(household_id: str, member_id: str, subscription_id: str) -> dict[str, str]:
    return {"PK": _pk(household_id), "SK": f"PUSHSUB#{member_id}#{subscription_id}"}


def _marker_key(household_id: str, routine_id: str, due_on: date) -> dict[str, str]:
    return {"PK": _pk(household_id), "SK": f"REMINDED#{routine_id}#{due_on.isoformat()}"}


@contextmanager
def _translate_dynamo() -> Iterator[None]:
    # Imported inside the guard so the module stays importable without botocore.
    from botocore.exceptions import ClientError

    try:
        yield
    except ClientError as exc:  # Nothing above the repo layer may see a botocore type.
        raise RepoError(str(exc)) from exc


class DynamoReminderRepo:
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

    def _query(self, household_id: str, prefix: str) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(household_id))
            & Key("SK").begins_with(prefix),
            "ConsistentRead": True,
        }
        found: list[dict[str, Any]] = []
        with _translate_dynamo():
            while True:
                response = self.table.query(**kwargs)
                found.extend(response.get("Items", []))
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    return found
                kwargs["ExclusiveStartKey"] = last_key

    def _write_if(self, write: Any, **kwargs: Any) -> bool:
        """Run a conditional write. False when its condition did not hold."""
        from botocore.exceptions import ClientError

        with _translate_dynamo():
            try:
                write(**kwargs)
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    return False
                raise
        return True

    def add_subscription(self, subscription: PushSubscription) -> bool:
        # Two devices added in the same instant can both pass this and make it eleven. The
        # limit is there to stop a pile-up, not to be exact.
        others = [
            s
            for s in self.list_subscriptions(
                subscription.household_id, member_id=subscription.member_id
            )
            if s.subscription_id != subscription.subscription_id
        ]
        if len(others) >= MAX_SUBSCRIPTIONS:
            return False
        with _translate_dynamo():
            self.table.put_item(Item=_subscription_to_item(subscription))
        return True

    def get_subscription(
        self, household_id: str, member_id: str, subscription_id: str
    ) -> PushSubscription | None:
        with _translate_dynamo():
            item = self.table.get_item(
                Key=_subscription_key(household_id, member_id, subscription_id),
                ConsistentRead=True,
            ).get("Item")
        return _item_to_subscription(household_id, item) if item else None

    def list_subscriptions(
        self, household_id: str, *, member_id: str | None = None
    ) -> list[PushSubscription]:
        prefix = f"PUSHSUB#{member_id}#" if member_id is not None else "PUSHSUB#"
        found = [_item_to_subscription(household_id, i) for i in self._query(household_id, prefix)]
        return sorted(found, key=lambda s: (s.member_id, s.subscription_id))

    def delete_subscription(self, household_id: str, member_id: str, subscription_id: str) -> bool:
        with _translate_dynamo():
            response = self.table.delete_item(
                Key=_subscription_key(household_id, member_id, subscription_id),
                ReturnValues="ALL_OLD",
            )
        return bool(response.get("Attributes"))

    def record_delivery(self, subscription: PushSubscription, *, ok: bool, at: datetime) -> None:
        if ok:
            update = {
                "UpdateExpression": "SET lastOkAt = :at, failures = :none",
                "ExpressionAttributeValues": {":at": encode_instant(at), ":none": 0},
            }
        else:
            update = {
                "UpdateExpression": "ADD failures :one",
                "ExpressionAttributeValues": {":one": 1},
            }
        self._write_if(
            self.table.update_item,
            Key=_subscription_key(
                subscription.household_id, subscription.member_id, subscription.subscription_id
            ),
            # An update on a missing key would create a stub row without an endpoint.
            ConditionExpression="attribute_exists(PK)",
            **update,
        )

    def get_settings(self, household_id: str) -> ReminderSettings:
        with _translate_dynamo():
            item = self.table.get_item(
                Key={"PK": _pk(household_id), "SK": _SETTINGS_SK}, ConsistentRead=True
            ).get("Item")
        if not item:
            return ReminderSettings()
        return ReminderSettings(
            enabled=bool(item["enabled"]),
            school_days=tuple(int(d) for d in item["schoolDays"]),
            school_day_time=item["schoolDayTime"],
            other_day_time=item["otherDayTime"],
            no_school_dates=tuple(date.fromisoformat(d) for d in item["noSchoolDates"]),
        )

    def put_settings(
        self, household_id: str, settings: ReminderSettings, *, updated_by: str, at: datetime
    ) -> None:
        with _translate_dynamo():
            self.table.put_item(
                Item={
                    "PK": _pk(household_id),
                    "SK": _SETTINGS_SK,
                    "entity": "remindercfg",
                    "enabled": settings.enabled,
                    "schoolDays": list(settings.school_days),
                    "schoolDayTime": settings.school_day_time,
                    "otherDayTime": settings.other_day_time,
                    "noSchoolDates": [d.isoformat() for d in settings.no_school_dates],
                    "updatedBy": updated_by,
                    "updatedAt": encode_instant(at),
                }
            )

    def claim_reminder(
        self, household_id: str, routine_id: str, due_on: date, *, at: datetime
    ) -> bool:
        return self._write_if(
            self.table.put_item,
            Item={
                **_marker_key(household_id, routine_id, due_on),
                "entity": "reminded",
                "sentAt": encode_instant(at),
                "ttl": _marker_expiry(at),
            },
            ConditionExpression="attribute_not_exists(PK)",
        )

    def list_markers(self, household_id: str) -> dict[tuple[str, date], datetime]:
        found: dict[tuple[str, date], datetime] = {}
        for item in self._query(household_id, "REMINDED#"):
            _, routine_id, due_on = item["SK"].split("#")
            found[(routine_id, date.fromisoformat(due_on))] = _from_epoch(int(item["ttl"]))
        return found

    def extend_marker(
        self, household_id: str, routine_id: str, due_on: date, *, at: datetime
    ) -> None:
        self._write_if(
            self.table.update_item,
            Key=_marker_key(household_id, routine_id, due_on),
            UpdateExpression="SET #ttl = :ttl",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#ttl": "ttl"},  # a reserved word
            ExpressionAttributeValues={":ttl": _marker_expiry(at)},
        )

    def count_test(
        self, household_id: str, member_id: str, day: date, *, limit: int, at: datetime
    ) -> bool:
        return self._write_if(
            self.table.update_item,
            Key={"PK": _pk(household_id), "SK": f"PUSHTEST#{member_id}#{day.isoformat()}"},
            UpdateExpression="SET entity = :entity, #ttl = :ttl ADD sent :one",
            ConditionExpression="attribute_not_exists(sent) OR sent < :limit",
            ExpressionAttributeNames={"#ttl": "ttl"},
            ExpressionAttributeValues={
                ":entity": "pushtest",
                ":ttl": int((at + TEST_COUNT_TTL).timestamp()),
                ":one": 1,
                ":limit": limit,
            },
        )


def _from_epoch(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _subscription_to_item(s: PushSubscription) -> dict[str, Any]:
    item: dict[str, Any] = {
        **_subscription_key(s.household_id, s.member_id, s.subscription_id),
        "entity": "pushsub",
        "subscriptionId": s.subscription_id,
        "memberId": s.member_id,
        "endpoint": s.endpoint,
        "p256dh": s.p256dh,
        "auth": s.auth,
        "createdAt": encode_instant(s.created_at),
        "failures": s.failures,
    }
    if s.label is not None:
        item["label"] = s.label
    if s.last_ok_at is not None:
        item["lastOkAt"] = encode_instant(s.last_ok_at)
    return item


def _item_to_subscription(household_id: str, item: dict[str, Any]) -> PushSubscription:
    return PushSubscription(
        household_id=household_id,
        member_id=item["memberId"],
        endpoint=item["endpoint"],
        p256dh=item["p256dh"],
        auth=item["auth"],
        created_at=decode_instant(item["createdAt"]),
        label=item.get("label"),
        last_ok_at=decode_instant(item["lastOkAt"]) if item.get("lastOkAt") else None,
        failures=int(item.get("failures", 0)),
    )


# --- SQLite -------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS push_subscriptions (
    household_id    TEXT NOT NULL,
    member_id       TEXT NOT NULL,
    subscription_id TEXT NOT NULL,
    endpoint        TEXT NOT NULL,
    p256dh          TEXT NOT NULL,
    auth            TEXT NOT NULL,
    label           TEXT,
    created_at      TEXT NOT NULL,
    last_ok_at      TEXT,
    failures        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (household_id, member_id, subscription_id)
);
CREATE TABLE IF NOT EXISTS reminder_settings (
    household_id    TEXT PRIMARY KEY,
    enabled         INTEGER NOT NULL,
    school_days     TEXT NOT NULL,
    school_day_time TEXT NOT NULL,
    other_day_time  TEXT NOT NULL,
    no_school_dates TEXT NOT NULL,
    updated_by      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reminder_markers (
    household_id TEXT NOT NULL,
    routine_id   TEXT NOT NULL,
    due_on       TEXT NOT NULL,
    sent_at      TEXT NOT NULL,
    ttl          INTEGER NOT NULL,
    PRIMARY KEY (household_id, routine_id, due_on)
);
CREATE TABLE IF NOT EXISTS push_tests (
    household_id TEXT NOT NULL,
    member_id    TEXT NOT NULL,
    day          TEXT NOT NULL,
    sent         INTEGER NOT NULL,
    ttl          INTEGER NOT NULL,
    PRIMARY KEY (household_id, member_id, day)
);
"""


@contextmanager
def _translate_sqlite() -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as exc:  # Nothing above the repo layer may see a sqlite3 type.
        raise RepoError(str(exc)) from exc


class SqliteReminderRepo:
    """Not a test double: pytest and a Pi-only deployment both run against this."""

    def __init__(self, conn_or_path: sqlite3.Connection | str | Path = ":memory:") -> None:
        if isinstance(conn_or_path, sqlite3.Connection):
            self.conn = conn_or_path
            self.conn.row_factory = sqlite3.Row
        else:
            from airhead.repo.sqlite import connect

            self.conn = connect(conn_or_path)
        # Owned by this module, so an existing database gains the tables by itself.
        with _translate_sqlite():
            self.conn.executescript(_SCHEMA)
            self.conn.commit()

    def _write(self, sql: str, values: tuple[Any, ...]) -> int:
        with _translate_sqlite():
            changed = self.conn.execute(sql, values).rowcount
            self.conn.commit()
        return changed

    def add_subscription(self, subscription: PushSubscription) -> bool:
        s = subscription
        with _translate_sqlite():
            (others,) = self.conn.execute(
                "SELECT COUNT(*) FROM push_subscriptions "
                "WHERE household_id = ? AND member_id = ? AND subscription_id != ?",
                (s.household_id, s.member_id, s.subscription_id),
            ).fetchone()
        if others >= MAX_SUBSCRIPTIONS:
            return False
        self._write(
            """
            INSERT OR REPLACE INTO push_subscriptions (
                household_id, member_id, subscription_id, endpoint, p256dh, auth, label,
                created_at, last_ok_at, failures
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                s.household_id,
                s.member_id,
                s.subscription_id,
                s.endpoint,
                s.p256dh,
                s.auth,
                s.label,
                encode_instant(s.created_at),
                encode_instant(s.last_ok_at) if s.last_ok_at else None,
                s.failures,
            ),
        )
        return True

    def get_subscription(
        self, household_id: str, member_id: str, subscription_id: str
    ) -> PushSubscription | None:
        with _translate_sqlite():
            row = self.conn.execute(
                "SELECT * FROM push_subscriptions "
                "WHERE household_id = ? AND member_id = ? AND subscription_id = ?",
                (household_id, member_id, subscription_id),
            ).fetchone()
        return _row_to_subscription(row) if row else None

    def list_subscriptions(
        self, household_id: str, *, member_id: str | None = None
    ) -> list[PushSubscription]:
        with _translate_sqlite():
            rows = self.conn.execute(
                "SELECT * FROM push_subscriptions "
                "WHERE household_id = ? AND (? IS NULL OR member_id = ?) "
                "ORDER BY member_id, subscription_id",
                (household_id, member_id, member_id),
            ).fetchall()
        return [_row_to_subscription(r) for r in rows]

    def delete_subscription(self, household_id: str, member_id: str, subscription_id: str) -> bool:
        return bool(
            self._write(
                "DELETE FROM push_subscriptions "
                "WHERE household_id = ? AND member_id = ? AND subscription_id = ?",
                (household_id, member_id, subscription_id),
            )
        )

    def record_delivery(self, subscription: PushSubscription, *, ok: bool, at: datetime) -> None:
        key = (subscription.household_id, subscription.member_id, subscription.subscription_id)
        where = "WHERE household_id = ? AND member_id = ? AND subscription_id = ?"
        if ok:
            self._write(
                f"UPDATE push_subscriptions SET last_ok_at = ?, failures = 0 {where}",
                (encode_instant(at), *key),
            )
        else:
            self._write(f"UPDATE push_subscriptions SET failures = failures + 1 {where}", key)

    def get_settings(self, household_id: str) -> ReminderSettings:
        with _translate_sqlite():
            row = self.conn.execute(
                "SELECT * FROM reminder_settings WHERE household_id = ?", (household_id,)
            ).fetchone()
        if row is None:
            return ReminderSettings()
        return ReminderSettings(
            enabled=bool(row["enabled"]),
            school_days=tuple(json.loads(row["school_days"])),
            school_day_time=row["school_day_time"],
            other_day_time=row["other_day_time"],
            no_school_dates=tuple(
                date.fromisoformat(d) for d in json.loads(row["no_school_dates"])
            ),
        )

    def put_settings(
        self, household_id: str, settings: ReminderSettings, *, updated_by: str, at: datetime
    ) -> None:
        self._write(
            "INSERT OR REPLACE INTO reminder_settings VALUES (?,?,?,?,?,?,?,?)",
            (
                household_id,
                int(settings.enabled),
                json.dumps(settings.school_days),
                settings.school_day_time,
                settings.other_day_time,
                json.dumps([d.isoformat() for d in settings.no_school_dates]),
                updated_by,
                encode_instant(at),
            ),
        )

    def claim_reminder(
        self, household_id: str, routine_id: str, due_on: date, *, at: datetime
    ) -> bool:
        return bool(
            self._write(
                "INSERT OR IGNORE INTO reminder_markers VALUES (?,?,?,?,?)",
                (
                    household_id,
                    routine_id,
                    due_on.isoformat(),
                    encode_instant(at),
                    _marker_expiry(at),
                ),
            )
        )

    def list_markers(self, household_id: str) -> dict[tuple[str, date], datetime]:
        with _translate_sqlite():
            rows = self.conn.execute(
                "SELECT * FROM reminder_markers WHERE household_id = ?", (household_id,)
            ).fetchall()
        return {
            (r["routine_id"], date.fromisoformat(r["due_on"])): _from_epoch(r["ttl"]) for r in rows
        }

    def extend_marker(
        self, household_id: str, routine_id: str, due_on: date, *, at: datetime
    ) -> None:
        self._write(
            "UPDATE reminder_markers SET ttl = ? "
            "WHERE household_id = ? AND routine_id = ? AND due_on = ?",
            (_marker_expiry(at), household_id, routine_id, due_on.isoformat()),
        )

    def count_test(
        self, household_id: str, member_id: str, day: date, *, limit: int, at: datetime
    ) -> bool:
        return bool(
            self._write(
                "INSERT INTO push_tests VALUES (?,?,?,1,?) "
                "ON CONFLICT DO UPDATE SET sent = sent + 1 WHERE sent < ?",
                (
                    household_id,
                    member_id,
                    day.isoformat(),
                    int((at + TEST_COUNT_TTL).timestamp()),
                    limit,
                ),
            )
        )


def _row_to_subscription(row: sqlite3.Row) -> PushSubscription:
    return PushSubscription(
        household_id=row["household_id"],
        member_id=row["member_id"],
        endpoint=row["endpoint"],
        p256dh=row["p256dh"],
        auth=row["auth"],
        created_at=decode_instant(row["created_at"]),
        label=row["label"],
        last_ok_at=decode_instant(row["last_ok_at"]) if row["last_ok_at"] else None,
        failures=row["failures"],
    )
