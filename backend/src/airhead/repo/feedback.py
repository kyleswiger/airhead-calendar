"""Feedback notes to the maintainer (docs/FEEDBACK-CONTRACT.md).

    PK = HH#<hh>   SK = FEEDBACK#<createdAt>#<feedbackId>

`<createdAt>` is `airhead.repo.encode_instant`, so a descending query is newest first
and the daily cap is a key-range COUNT rather than a read of every note.

As in `turns.py`: `ttl` is **epoch seconds** (DynamoDB silently ignores an ISO string),
both backends filter expired rows on read because DynamoDB's sweep runs late, and
nothing here imports boto3 at module scope - `airhead.api.deps` imports `FeedbackRepo`
for its type.
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from airhead.repo import decode_instant, encode_instant
from airhead.repo.base import RepoError

FeedbackSource = Literal["form", "agent"]
FeedbackSurface = Literal["phone", "kiosk"]

FEEDBACK_TTL = timedelta(days=365)

DEFAULT_TABLE = "airhead"
DEFAULT_LIMIT = 20

_SK_PREFIX = "FEEDBACK#"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def new_feedback_id() -> str:
    return f"fb_{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True, slots=True)
class Feedback:
    feedback_id: str
    household_id: str
    member_id: str
    text: str
    source: FeedbackSource
    created_at: datetime
    surface: FeedbackSurface | None = None
    user_agent: str | None = None
    cognito_sub: str | None = None
    # Whether the notification went out. Written False first: a note is stored before
    # anything is sent, so a crash in between leaves the honest answer behind.
    notified: bool = False

    def expires_at(self) -> int:
        return int((self.created_at + FEEDBACK_TTL).timestamp())


@runtime_checkable
class FeedbackRepo(Protocol):
    def put(self, note: Feedback) -> None: ...

    def mark_notified(self, note: Feedback) -> None:
        """Record that the notification for an already stored note went out."""
        ...

    def count_since(self, household_id: str, *, since: datetime) -> int:
        """How many notes were stored at or after `since`. Backs the daily cap."""
        ...

    def list_recent(self, household_id: str, *, limit: int = DEFAULT_LIMIT) -> list[Feedback]:
        """Newest first, expired notes excluded."""
        ...


# --- DynamoDB -----------------------------------------------------------------


def _pk(household_id: str) -> str:
    return f"HH#{household_id}"


def _sk(note: Feedback) -> str:
    return f"{_SK_PREFIX}{encode_instant(note.created_at)}#{note.feedback_id}"


@contextmanager
def _translate_dynamo() -> Iterator[None]:
    # Imported inside the guard so the module stays importable without botocore.
    from botocore.exceptions import ClientError

    try:
        yield
    except ClientError as exc:  # Nothing above the repo layer may see a botocore type.
        raise RepoError(str(exc)) from exc


class DynamoFeedbackRepo:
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
        # Built lazily so importing this module never needs credentials.
        if self._table is None:
            import boto3

            resource = self._resource or boto3.resource("dynamodb")
            self._table = resource.Table(self.table_name)
        return self._table

    def put(self, note: Feedback) -> None:
        with _translate_dynamo():
            self.table.put_item(Item=_note_to_item(note))

    def mark_notified(self, note: Feedback) -> None:
        with _translate_dynamo():
            self.table.update_item(
                Key={"PK": _pk(note.household_id), "SK": _sk(note)},
                UpdateExpression="SET notified = :yes",
                # An update on a missing key would create a stub row with no text or ttl.
                ConditionExpression="attribute_exists(PK)",
                ExpressionAttributeValues={":yes": True},
            )

    def count_since(self, household_id: str, *, since: datetime) -> int:
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            # `~` sorts after every character of an encoded instant.
            "KeyConditionExpression": Key("PK").eq(_pk(household_id))
            & Key("SK").between(f"{_SK_PREFIX}{encode_instant(since)}", f"{_SK_PREFIX}~"),
            "Select": "COUNT",
            # The cap exists to stop a looping model, whose calls are milliseconds apart:
            # an eventually consistent count could miss the notes it just wrote.
            "ConsistentRead": True,
        }
        total = 0
        with _translate_dynamo():
            while True:
                response = self.table.query(**kwargs)
                total += int(response.get("Count", 0))
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    return total
                kwargs["ExclusiveStartKey"] = last_key

    def list_recent(self, household_id: str, *, limit: int = DEFAULT_LIMIT) -> list[Feedback]:
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(household_id))
            & Key("SK").begins_with(_SK_PREFIX),
            "ScanIndexForward": False,  # newest first; the SK is a fixed-width instant
            "Limit": limit,
        }
        now = int(self._clock().timestamp())
        found: list[Feedback] = []
        with _translate_dynamo():
            while len(found) < limit:
                response = self.table.query(**kwargs)
                live = [i for i in response.get("Items", []) if int(i["ttl"]) > now]
                found.extend(_item_to_note(i) for i in live)
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    break
                kwargs["ExclusiveStartKey"] = last_key
        return found[:limit]


def _note_to_item(note: Feedback) -> dict[str, Any]:
    item: dict[str, Any] = {
        "PK": _pk(note.household_id),
        "SK": _sk(note),
        "entity": "feedback",
        "feedbackId": note.feedback_id,
        "householdId": note.household_id,
        "memberId": note.member_id,
        "text": note.text,
        "source": note.source,
        "createdAt": encode_instant(note.created_at),
        "notified": note.notified,
        "ttl": note.expires_at(),
    }
    optional = {
        "surface": note.surface,
        "userAgent": note.user_agent,
        "cognitoSub": note.cognito_sub,
    }
    item.update({k: v for k, v in optional.items() if v is not None})
    return item


def _item_to_note(item: dict[str, Any]) -> Feedback:
    return Feedback(
        feedback_id=item["feedbackId"],
        household_id=item["householdId"],
        member_id=item["memberId"],
        text=item["text"],
        source=item["source"],
        created_at=decode_instant(item["createdAt"]),
        surface=item.get("surface"),
        user_agent=item.get("userAgent"),
        cognito_sub=item.get("cognitoSub"),
        notified=bool(item.get("notified")),
    )


# --- SQLite -------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
    household_id TEXT NOT NULL,
    feedback_id  TEXT NOT NULL,
    member_id    TEXT NOT NULL,
    text         TEXT NOT NULL,
    source       TEXT NOT NULL,
    surface      TEXT,
    user_agent   TEXT,
    cognito_sub  TEXT,
    created_at   TEXT NOT NULL,
    notified     INTEGER NOT NULL,
    ttl          INTEGER NOT NULL,
    PRIMARY KEY (household_id, feedback_id)
);
CREATE INDEX IF NOT EXISTS idx_feedback_recent
    ON feedback (household_id, created_at, feedback_id);
"""


@contextmanager
def _translate_sqlite() -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as exc:  # Nothing above the repo layer may see a sqlite3 type.
        raise RepoError(str(exc)) from exc


class SqliteFeedbackRepo:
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
        # Owned by this module, like the turn log, so an existing database gains the
        # table without a migration step.
        with _translate_sqlite():
            self.conn.executescript(_SCHEMA)
            self.conn.commit()

    def put(self, note: Feedback) -> None:
        with _translate_sqlite():
            self.conn.execute(
                """
                INSERT OR REPLACE INTO feedback (
                    household_id, feedback_id, member_id, text, source, surface,
                    user_agent, cognito_sub, created_at, notified, ttl
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    note.household_id,
                    note.feedback_id,
                    note.member_id,
                    note.text,
                    note.source,
                    note.surface,
                    note.user_agent,
                    note.cognito_sub,
                    encode_instant(note.created_at),
                    int(note.notified),
                    note.expires_at(),
                ),
            )
            self.conn.commit()

    def mark_notified(self, note: Feedback) -> None:
        with _translate_sqlite():
            self.conn.execute(
                "UPDATE feedback SET notified = 1 WHERE household_id = ? AND feedback_id = ?",
                (note.household_id, note.feedback_id),
            )
            self.conn.commit()

    def count_since(self, household_id: str, *, since: datetime) -> int:
        with _translate_sqlite():
            row = self.conn.execute(
                "SELECT COUNT(*) FROM feedback WHERE household_id = ? AND created_at >= ?",
                (household_id, encode_instant(since)),
            ).fetchone()
        return int(row[0])

    def list_recent(self, household_id: str, *, limit: int = DEFAULT_LIMIT) -> list[Feedback]:
        with _translate_sqlite():
            rows = self.conn.execute(
                "SELECT * FROM feedback WHERE household_id = ? AND ttl > ? "
                "ORDER BY created_at DESC, feedback_id DESC LIMIT ?",
                (household_id, int(self._clock().timestamp()), limit),
            ).fetchall()
        return [_row_to_note(r) for r in rows]


def _row_to_note(row: sqlite3.Row) -> Feedback:
    return Feedback(
        feedback_id=row["feedback_id"],
        household_id=row["household_id"],
        member_id=row["member_id"],
        text=row["text"],
        source=row["source"],
        created_at=decode_instant(row["created_at"]),
        surface=row["surface"],
        user_agent=row["user_agent"],
        cognito_sub=row["cognito_sub"],
        notified=bool(row["notified"]),
    )
