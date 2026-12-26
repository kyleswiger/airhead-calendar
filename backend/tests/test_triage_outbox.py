"""The outbox is public: exactly these attributes, and nothing that says whose note it was."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from airhead.repo.base import RepoError
from airhead.triage.outbox import (
    DynamoOutboxRepo,
    InMemoryOutboxRepo,
    OutboxRecord,
    OutboxRepo,
    device_class,
)
from conftest import TEST_TABLE

NOW = datetime(2026, 8, 5, 2, 30, tzinfo=UTC)


def make_record(feedback_id: str = "fb_1", **kw: Any) -> OutboxRecord:
    fields: dict[str, Any] = {
        "created_at": NOW,
        "created_date": date(2026, 8, 4),
        "kind": "idea",
        "area": "agenda",
        "title": "Show the moon phase",
        "summary": "A family member would like to see the moon phase.",
        "via": "form",
        "device_class": "phone",
        "ttl": int((NOW + timedelta(days=365)).timestamp()),
    }
    return OutboxRecord(feedback_id=feedback_id, **{**fields, **kw})


@pytest.fixture(params=["memory", "dynamo"])
def outbox(request: pytest.FixtureRequest) -> OutboxRepo:
    if request.param == "memory":
        return InMemoryOutboxRepo()
    resource = request.getfixturevalue("dynamo_resource")
    return DynamoOutboxRepo(TEST_TABLE, resource=resource, clock=lambda: NOW)


def test_the_stored_item_is_the_contract_and_nothing_else(dynamo_resource: Any) -> None:
    DynamoOutboxRepo(TEST_TABLE, resource=dynamo_resource).put(make_record(surface="phone"))
    (item,) = dynamo_resource.Table(TEST_TABLE).scan()["Items"]
    assert item == {
        "PK": "OUTBOX#FEEDBACK",
        "SK": "2026-08-05T02:30:00.000000Z#fb_1",
        "entity": "feedback_outbox",
        "feedbackId": "fb_1",
        "createdDate": "2026-08-04",
        "kind": "idea",
        "area": "agenda",
        "title": "Show the moon phase",
        "summary": "A family member would like to see the moon phase.",
        "via": "form",
        "surface": "phone",
        "deviceClass": "phone",
        "ttl": int((NOW + timedelta(days=365)).timestamp()),
    }


def test_an_unknown_surface_is_absent(dynamo_resource: Any) -> None:
    DynamoOutboxRepo(TEST_TABLE, resource=dynamo_resource).put(make_record())
    assert "surface" not in dynamo_resource.Table(TEST_TABLE).scan()["Items"][0]


def test_list_since_is_inclusive_and_oldest_first(outbox: OutboxRepo) -> None:
    day = datetime(2026, 8, 5, tzinfo=UTC)
    before = make_record("fb_before", created_at=day - timedelta(microseconds=1))
    first = make_record("fb_first", created_at=day, surface="kiosk")
    last = make_record("fb_last", created_at=day + timedelta(days=3))
    for record in (last, before, first):
        outbox.put(record)
    assert outbox.list_since(date(2026, 8, 5)) == [first, last]


def test_writing_a_record_twice_keeps_one(outbox: OutboxRepo) -> None:
    outbox.put(make_record())
    outbox.put(replace(make_record(), title="Show the moon"))
    assert [r.title for r in outbox.list_since(date(2026, 8, 1))] == ["Show the moon"]


def test_expired_records_are_filtered_and_every_page_is_read(dynamo_resource: Any) -> None:
    repo = DynamoOutboxRepo(TEST_TABLE, resource=dynamo_resource, clock=lambda: NOW)
    repo.put(make_record("fb_old", ttl=int(NOW.timestamp())))
    for i in range(6):  # past the 1 MB query page
        repo.put(make_record(f"fb_{i}", summary="x" * 300_000))
    found = repo.list_since(date(2026, 8, 5))
    assert [r.feedback_id for r in found] == [f"fb_{i}" for i in range(6)]


def test_dynamo_errors_are_translated(dynamo_resource: Any) -> None:
    with pytest.raises(RepoError):
        DynamoOutboxRepo("no-such-table", resource=dynamo_resource).put(make_record())


@pytest.mark.parametrize(
    ("agent", "expected"),
    [
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148", "phone"),
        ("Mozilla/5.0 (Linux; Android 15; Pixel 9) Chrome/130 Mobile Safari/537.36", "phone"),
        ("Mozilla/5.0 (Linux; Android 15; SM-X210) Chrome/130 Safari/537.36", "tablet"),
        ("Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) Version/18.0 Mobile/15E148", "tablet"),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Version/18.0 Safari", "desktop"),
        ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130", "desktop"),
        ("Mozilla/5.0 (X11; CrOS x86_64 16000.0.0) Chrome/130", "desktop"),
        ("curl/8.5.0", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_device_class(agent: str | None, expected: str) -> None:
    assert device_class(agent) == expected
