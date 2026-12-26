"""What triage is willing to say in public (docs/FEEDBACK-TRIAGE-CONTRACT.md § Storage).

    PK = OUTBOX#FEEDBACK   SK = <createdAt>#<feedbackId>

One partition for every household, and nothing in it that says which: the CI role may query
this key and no other, so whatever is stored here should be read as published.

As in `airhead.repo.feedback`: `ttl` is **epoch seconds**, expired rows are filtered on
read, and nothing here imports boto3 at module scope.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Protocol

from airhead.repo import decode_instant, encode_instant
from airhead.repo.feedback import DEFAULT_TABLE, _translate_dynamo

PARTITION = "OUTBOX#FEEDBACK"


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class OutboxRecord:
    feedback_id: str
    created_at: datetime  # only ever stored as part of the sort key
    created_date: date  # household-local
    kind: str
    area: str
    title: str
    summary: str
    via: str
    device_class: str
    ttl: int
    surface: str | None = None


class OutboxRepo(Protocol):
    def put(self, record: OutboxRecord) -> None: ...

    def list_since(self, since: date) -> list[OutboxRecord]:
        """Records of notes created on or after `since` (UTC), oldest first."""
        ...


def device_class(user_agent: str | None) -> str:
    """`phone`, `tablet`, `desktop` or `unknown`: as much as a stranger needs to know.

    An iPad asking for desktop sites calls itself a Macintosh, and counts as one here.
    """
    agent = (user_agent or "").lower()
    if "ipad" in agent:  # before "mobile", which an iPad also says
        return "tablet"
    if "iphone" in agent or "ipod" in agent:
        return "phone"
    if "android" in agent:
        return "phone" if "mobile" in agent else "tablet"
    if any(hint in agent for hint in ("macintosh", "windows", "x11", "cros", "linux")):
        return "desktop"
    return "unknown"


class DynamoOutboxRepo:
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
        if self._table is None:
            import boto3

            resource = self._resource or boto3.resource("dynamodb")
            self._table = resource.Table(self.table_name)
        return self._table

    def put(self, record: OutboxRecord) -> None:
        with _translate_dynamo():
            self.table.put_item(Item=_record_to_item(record))

    def list_since(self, since: date) -> list[OutboxRecord]:
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            # A bare date sorts before every instant of that day.
            "KeyConditionExpression": Key("PK").eq(PARTITION) & Key("SK").gte(since.isoformat()),
        }
        now = int(self._clock().timestamp())
        found: list[OutboxRecord] = []
        with _translate_dynamo():
            while True:
                response = self.table.query(**kwargs)
                live = [i for i in response.get("Items", []) if int(i["ttl"]) > now]
                found.extend(_item_to_record(i) for i in live)
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    return found
                kwargs["ExclusiveStartKey"] = last_key


class InMemoryOutboxRepo:
    """For tests."""

    def __init__(self) -> None:
        self.records: dict[tuple[datetime, str], OutboxRecord] = {}

    def put(self, record: OutboxRecord) -> None:
        self.records[(record.created_at, record.feedback_id)] = record

    def list_since(self, since: date) -> list[OutboxRecord]:
        return [
            record
            for (created_at, _), record in sorted(self.records.items())
            if created_at.astimezone(UTC).date() >= since
        ]


def _record_to_item(record: OutboxRecord) -> dict[str, Any]:
    item: dict[str, Any] = {
        "PK": PARTITION,
        "SK": f"{encode_instant(record.created_at)}#{record.feedback_id}",
        "entity": "feedback_outbox",
        "feedbackId": record.feedback_id,
        "createdDate": record.created_date.isoformat(),
        "kind": record.kind,
        "area": record.area,
        "title": record.title,
        "summary": record.summary,
        "via": record.via,
        "deviceClass": record.device_class,
        "ttl": record.ttl,
    }
    if record.surface is not None:
        item["surface"] = record.surface
    return item


def _item_to_record(item: dict[str, Any]) -> OutboxRecord:
    return OutboxRecord(
        feedback_id=item["feedbackId"],
        created_at=decode_instant(item["SK"].partition("#")[0]),
        created_date=date.fromisoformat(item["createdDate"]),
        kind=item["kind"],
        area=item["area"],
        title=item["title"],
        summary=item["summary"],
        via=item["via"],
        surface=item.get("surface"),
        device_class=item["deviceClass"],
        ttl=int(item["ttl"]),
    )
