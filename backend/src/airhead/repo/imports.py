"""Calendar imports (docs/IMPORT-CONTRACT.md § Storage).

    PK = HH#<hh>   SK = IMPORT#<importId>

An import id starts with its creation time in fixed-width hex, so a descending query is
newest first and the daily cap is a key-range COUNT. The proposed events live inside
the item as one JSON string: they are only ever read and replaced together.

*Optimistic writes.* An import is written by the person's taps and by the worker, and a
full replace based on an old read would silently undo the other one's change. `save`
therefore takes the `updated_at` the caller read, and refuses when the row has moved on.

As in `feedback.py`: `ttl` is **epoch seconds**, both backends filter expired rows on
read, and nothing here imports boto3 at module scope.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from airhead.imports.types import (
    RETENTION_DAYS,
    Confidence,
    DraftEvent,
    ImportErrorCode,
    ImportJob,
    ImportSource,
    ImportStatus,
    SourceKindIn,
    SourceStatus,
)
from airhead.repo import decode_instant, encode_instant
from airhead.repo.base import RepoError

IMPORT_TTL = timedelta(days=RETENTION_DAYS)

DEFAULT_TABLE = "airhead"
DEFAULT_LIMIT = 10

_SK_PREFIX = "IMPORT#"
_ID_PREFIX = "imp_"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _id_floor(at: datetime) -> str:
    """The smallest id an import created at `at` can have."""
    # Integer arithmetic: a float timestamp can land a millisecond early, which would
    # put an import made at exactly local midnight on the wrong day of the cap.
    millis = (at - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)
    return f"{_ID_PREFIX}{millis:012x}"


def new_import_id(at: datetime) -> str:
    return f"{_id_floor(at)}{uuid.uuid4().hex[:8]}"


def expires_at(job: ImportJob) -> int:
    return int((job.created_at + IMPORT_TTL).timestamp())


def stored_size(job: ImportJob) -> int:
    """Bytes this import takes as a DynamoDB item, whose limit is 400 KB. DynamoDB counts
    attribute names and UTF-8, so a page of accented text weighs more than it looks."""
    return sum(len(f"{k}{v}".encode()) for k, v in _job_to_item(job).items())


@runtime_checkable
class ImportRepo(Protocol):
    def create(self, job: ImportJob) -> None: ...

    def get(self, household_id: str, import_id: str) -> ImportJob | None:
        """The import as last written, or None when unknown or expired."""
        ...

    def list_recent(self, household_id: str, *, limit: int = DEFAULT_LIMIT) -> list[ImportJob]:
        """Newest first, expired imports excluded."""
        ...

    def count_since(self, household_id: str, *, since: datetime) -> int:
        """How many imports were created at or after `since`. Backs the daily cap."""
        ...

    def save(self, job: ImportJob, *, read_at: datetime) -> bool:
        """Fully replace an import, if its `updated_at` is still `read_at`.

        False when someone else wrote it since (or it is gone); nothing is written then.
        """
        ...

    def claim(self, household_id: str, import_id: str, *, at: datetime) -> bool:
        """Atomically move `queued` to `reading`. False when it was not queued."""
        ...


# --- JSON columns -------------------------------------------------------------


def _dump(rows: list[dict[str, Any]]) -> str:
    # Absent rather than null, and unescaped: a DynamoDB item stops at 400 KB and 300
    # drafts have to fit in one.
    compact = [{k: v for k, v in row.items() if v is not None} for row in rows]
    return json.dumps(compact, ensure_ascii=False, separators=(",", ":"))


def _sources_to_json(sources: list[ImportSource]) -> str:
    return _dump(
        [
            {
                "kind": s.kind.value,
                "label": s.label,
                "status": s.status.value,
                "detail": s.detail,
                "url": s.url,
                "objectKey": s.object_key,
                "contentType": s.content_type,
                "size": s.size,
            }
            for s in sources
        ]
    )


def _sources_from_json(raw: str) -> list[ImportSource]:
    return [
        ImportSource(
            kind=SourceKindIn(s["kind"]),
            label=s["label"],
            status=SourceStatus(s["status"]),
            detail=s.get("detail"),
            url=s.get("url"),
            object_key=s.get("objectKey"),
            content_type=s.get("contentType"),
            size=s.get("size"),
        )
        for s in json.loads(raw)
    ]


def _drafts_to_json(drafts: list[DraftEvent]) -> str:
    return _dump(
        [
            {
                "draftId": d.draft_id,
                "title": d.title,
                "allDay": d.all_day,
                "startDate": d.start_date.isoformat(),
                "endDate": d.end_date.isoformat() if d.end_date else None,
                "startTime": d.start_time.isoformat() if d.start_time else None,
                "endTime": d.end_time.isoformat() if d.end_time else None,
                "location": d.location,
                "involves": list(d.involves),
                "tier": d.tier,
                "sourceLabel": d.source_label,
                "confidence": d.confidence.value,
                "note": d.note,
                "duplicateOfEventId": d.duplicate_of_event_id,
                "eventId": d.event_id,
                "selectedByDefault": d.selected_by_default,
            }
            for d in drafts
        ]
    )


def _drafts_from_json(raw: str) -> list[DraftEvent]:
    return [
        DraftEvent(
            draft_id=d["draftId"],
            title=d["title"],
            all_day=d["allDay"],
            start_date=date.fromisoformat(d["startDate"]),
            end_date=date.fromisoformat(d["endDate"]) if d.get("endDate") else None,
            start_time=time.fromisoformat(d["startTime"]) if d.get("startTime") else None,
            end_time=time.fromisoformat(d["endTime"]) if d.get("endTime") else None,
            location=d.get("location"),
            involves=list(d["involves"]),
            tier=d["tier"],
            source_label=d.get("sourceLabel"),
            confidence=Confidence(d["confidence"]),
            note=d.get("note"),
            duplicate_of_event_id=d.get("duplicateOfEventId"),
            event_id=d.get("eventId"),
            selected_by_default=d["selectedByDefault"],
        )
        for d in json.loads(raw)
    ]


# --- DynamoDB -----------------------------------------------------------------


def _key(household_id: str, import_id: str) -> dict[str, str]:
    return {"PK": f"HH#{household_id}", "SK": f"{_SK_PREFIX}{import_id}"}


@contextmanager
def _translate_dynamo() -> Iterator[None]:
    # Imported inside the guard so the module stays importable without botocore.
    from botocore.exceptions import ClientError

    try:
        yield
    except ClientError as exc:  # Nothing above the repo layer may see a botocore type.
        raise RepoError(str(exc)) from exc


class DynamoImportRepo:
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
            from airhead.repo.dynamo import dynamo_resource

            resource = self._resource or dynamo_resource()
            self._table = resource.Table(self.table_name)
        return self._table

    def create(self, job: ImportJob) -> None:
        with _translate_dynamo():
            self.table.put_item(Item=_job_to_item(job))

    def get(self, household_id: str, import_id: str) -> ImportJob | None:
        # Consistent, because the client applies batch after batch: a read that missed
        # the previous batch would only have to be refused by `save`.
        with _translate_dynamo():
            item = self.table.get_item(Key=_key(household_id, import_id), ConsistentRead=True).get(
                "Item"
            )
        if not item or int(item["ttl"]) <= int(self._clock().timestamp()):
            return None
        return _item_to_job(item)

    def list_recent(self, household_id: str, *, limit: int = DEFAULT_LIMIT) -> list[ImportJob]:
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"HH#{household_id}")
            & Key("SK").begins_with(_SK_PREFIX),
            "ScanIndexForward": False,
            "Limit": limit,
        }
        now = int(self._clock().timestamp())
        found: list[ImportJob] = []
        with _translate_dynamo():
            while len(found) < limit:
                response = self.table.query(**kwargs)
                live = [i for i in response.get("Items", []) if int(i["ttl"]) > now]
                found.extend(_item_to_job(i) for i in live)
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    break
                kwargs["ExclusiveStartKey"] = last_key
        return found[:limit]

    def count_since(self, household_id: str, *, since: datetime) -> int:
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            # `~` sorts after every character of an id.
            "KeyConditionExpression": Key("PK").eq(f"HH#{household_id}")
            & Key("SK").between(f"{_SK_PREFIX}{_id_floor(since)}", f"{_SK_PREFIX}~"),
            "Select": "COUNT",
            # The cap also stops a looping model, whose calls are milliseconds apart.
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

    def save(self, job: ImportJob, *, read_at: datetime) -> bool:
        from boto3.dynamodb.conditions import Attr

        return self._conditional(
            self.table.put_item,
            Item=_job_to_item(job),
            ConditionExpression=Attr("updatedAt").eq(encode_instant(read_at)),
        )

    def claim(self, household_id: str, import_id: str, *, at: datetime) -> bool:
        return self._conditional(
            self.table.update_item,
            Key=_key(household_id, import_id),
            UpdateExpression="SET #status = :reading, updatedAt = :at",
            ConditionExpression="#status = :queued",
            ExpressionAttributeNames={"#status": "status"},  # a DynamoDB reserved word
            ExpressionAttributeValues={
                ":reading": ImportStatus.READING.value,
                ":queued": ImportStatus.QUEUED.value,
                ":at": encode_instant(at),
            },
        )

    def _conditional(self, write: Callable[..., Any], **kwargs: Any) -> bool:
        from botocore.exceptions import ClientError

        with _translate_dynamo():
            try:
                write(**kwargs)
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    return False
                raise
        return True


def _job_to_item(job: ImportJob) -> dict[str, Any]:
    item: dict[str, Any] = {
        **_key(job.household_id, job.import_id),
        "entity": "import",
        "importId": job.import_id,
        "householdId": job.household_id,
        "status": job.status.value,
        "createdAt": encode_instant(job.created_at),
        "updatedAt": encode_instant(job.updated_at),
        "createdBy": job.created_by,
        "note": job.note,
        "sourcesJson": _sources_to_json(job.sources),
        "draftsJson": _drafts_to_json(job.drafts),
        "appliedCount": job.applied_count,
        "ttl": expires_at(job),
    }
    optional = {
        "forMemberId": job.for_member_id,
        "summary": job.summary,
        "errorCode": job.error_code.value if job.error_code else None,
        "errorMessage": job.error_message,
        "cognitoSub": job.cognito_sub,
    }
    item.update({k: v for k, v in optional.items() if v is not None})
    return item


def _item_to_job(item: dict[str, Any]) -> ImportJob:
    return ImportJob(
        import_id=item["importId"],
        household_id=item["householdId"],
        status=ImportStatus(item["status"]),
        created_at=decode_instant(item["createdAt"]),
        updated_at=decode_instant(item["updatedAt"]),
        created_by=item["createdBy"],
        note=item["note"],
        for_member_id=item.get("forMemberId"),
        sources=_sources_from_json(item["sourcesJson"]),
        summary=item.get("summary"),
        error_code=ImportErrorCode(item["errorCode"]) if item.get("errorCode") else None,
        error_message=item.get("errorMessage"),
        drafts=_drafts_from_json(item["draftsJson"]),
        cognito_sub=item.get("cognitoSub"),
    )


# --- SQLite -------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS imports (
    household_id  TEXT NOT NULL,
    import_id     TEXT NOT NULL,
    status        TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    created_by    TEXT NOT NULL,
    for_member_id TEXT,
    note          TEXT NOT NULL,
    sources_json  TEXT NOT NULL,
    summary       TEXT,
    error_code    TEXT,
    error_message TEXT,
    drafts_json   TEXT NOT NULL,
    applied_count INTEGER NOT NULL,
    cognito_sub   TEXT,
    ttl           INTEGER NOT NULL,
    PRIMARY KEY (household_id, import_id)
);
"""


@contextmanager
def _translate_sqlite() -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as exc:  # Nothing above the repo layer may see a sqlite3 type.
        raise RepoError(str(exc)) from exc


class SqliteImportRepo:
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
        # Owned by this module, like the feedback table, so an existing database gains
        # it without a migration step.
        with _translate_sqlite():
            self.conn.executescript(_SCHEMA)
            self.conn.commit()

    def create(self, job: ImportJob) -> None:
        row = _job_to_row(job)
        with _translate_sqlite():
            self.conn.execute(
                f"INSERT INTO imports ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                tuple(row.values()),
            )
            self.conn.commit()

    def get(self, household_id: str, import_id: str) -> ImportJob | None:
        with _translate_sqlite():
            row = self.conn.execute(
                "SELECT * FROM imports WHERE household_id = ? AND import_id = ? AND ttl > ?",
                (household_id, import_id, int(self._clock().timestamp())),
            ).fetchone()
        return _row_to_job(row) if row else None

    def list_recent(self, household_id: str, *, limit: int = DEFAULT_LIMIT) -> list[ImportJob]:
        with _translate_sqlite():
            rows = self.conn.execute(
                "SELECT * FROM imports WHERE household_id = ? AND ttl > ? "
                "ORDER BY import_id DESC LIMIT ?",
                (household_id, int(self._clock().timestamp()), limit),
            ).fetchall()
        return [_row_to_job(r) for r in rows]

    def count_since(self, household_id: str, *, since: datetime) -> int:
        with _translate_sqlite():
            row = self.conn.execute(
                "SELECT COUNT(*) FROM imports WHERE household_id = ? AND import_id >= ?",
                (household_id, _id_floor(since)),
            ).fetchone()
        return int(row[0])

    def save(self, job: ImportJob, *, read_at: datetime) -> bool:
        row = _job_to_row(job)
        return self._update(
            f"UPDATE imports SET {', '.join(f'{c} = ?' for c in row)} "
            "WHERE household_id = ? AND import_id = ? AND updated_at = ?",
            (*row.values(), job.household_id, job.import_id, encode_instant(read_at)),
        )

    def claim(self, household_id: str, import_id: str, *, at: datetime) -> bool:
        return self._update(
            "UPDATE imports SET status = ?, updated_at = ? "
            "WHERE household_id = ? AND import_id = ? AND status = ?",
            (
                ImportStatus.READING.value,
                encode_instant(at),
                household_id,
                import_id,
                ImportStatus.QUEUED.value,
            ),
        )

    def _update(self, sql: str, args: tuple[Any, ...]) -> bool:
        with _translate_sqlite():
            cur = self.conn.execute(sql, args)
            self.conn.commit()
        return cur.rowcount > 0


def _job_to_row(job: ImportJob) -> dict[str, Any]:
    return {
        "household_id": job.household_id,
        "import_id": job.import_id,
        "status": job.status.value,
        "created_at": encode_instant(job.created_at),
        "updated_at": encode_instant(job.updated_at),
        "created_by": job.created_by,
        "for_member_id": job.for_member_id,
        "note": job.note,
        "sources_json": _sources_to_json(job.sources),
        "summary": job.summary,
        "error_code": job.error_code.value if job.error_code else None,
        "error_message": job.error_message,
        "drafts_json": _drafts_to_json(job.drafts),
        "applied_count": job.applied_count,
        "cognito_sub": job.cognito_sub,
        "ttl": expires_at(job),
    }


def _row_to_job(row: sqlite3.Row) -> ImportJob:
    return ImportJob(
        import_id=row["import_id"],
        household_id=row["household_id"],
        status=ImportStatus(row["status"]),
        created_at=decode_instant(row["created_at"]),
        updated_at=decode_instant(row["updated_at"]),
        created_by=row["created_by"],
        note=row["note"],
        for_member_id=row["for_member_id"],
        sources=_sources_from_json(row["sources_json"]),
        summary=row["summary"],
        error_code=ImportErrorCode(row["error_code"]) if row["error_code"] else None,
        error_message=row["error_message"],
        drafts=_drafts_from_json(row["drafts_json"]),
        cognito_sub=row["cognito_sub"],
    )
