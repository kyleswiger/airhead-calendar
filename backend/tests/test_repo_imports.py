"""Import persistence, held to one contract across both backends."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest

from airhead.imports.types import (
    Confidence,
    DraftEvent,
    ImportErrorCode,
    ImportJob,
    ImportSource,
    ImportStatus,
    SourceKindIn,
    SourceStatus,
)
from airhead.repo import encode_instant
from airhead.repo.base import RepoError
from airhead.repo.imports import (
    DynamoImportRepo,
    ImportRepo,
    SqliteImportRepo,
    expires_at,
    new_import_id,
)
from airhead.repo.sqlite import connect
from conftest import TEST_TABLE

HOUSEHOLD = "hh_1"
NOW = datetime(2026, 8, 5, 14, 30, 0, 123456, tzinfo=UTC)


@dataclass(frozen=True)
class Backend:
    imports: ImportRepo
    name: str
    raw: Any  # sqlite3.Connection | dynamodb.Table


@pytest.fixture(params=["sqlite", "dynamo"])
def backend(request: pytest.FixtureRequest) -> Iterator[Backend]:
    if request.param == "sqlite":
        conn = connect(":memory:")
        yield Backend(SqliteImportRepo(conn, clock=lambda: NOW), "sqlite", conn)
        conn.close()
    else:
        resource = request.getfixturevalue("dynamo_resource")
        yield Backend(
            DynamoImportRepo(TEST_TABLE, resource=resource, clock=lambda: NOW),
            "dynamo",
            resource.Table(TEST_TABLE),
        )


def make_job(at: datetime = NOW, **kw: Any) -> ImportJob:
    fields: dict[str, Any] = {
        "import_id": new_import_id(at),
        "household_id": HOUSEHOLD,
        "status": ImportStatus.QUEUED,
        "created_at": at,
        "updated_at": at,
        "created_by": "mem_alex",
    }
    return ImportJob(**{**fields, **kw})


FULL = {
    "note": "Orchestra and chess club only \u2013 caf\u00e9",
    "for_member_id": "mem_riley",
    "summary": "Kept the music events.",
    "error_code": ImportErrorCode.TIMEOUT,
    "error_message": "Too slow.",
    "cognito_sub": "sub-1",
    "sources": [
        ImportSource(
            kind=SourceKindIn.URL,
            label="example.org/calendar",
            status=SourceStatus.FAILED,
            detail="The site refused.",
            url="https://example.org/calendar?x=1",
        ),
        ImportSource(
            kind=SourceKindIn.FILE,
            label="calendar.pdf",
            object_key="imports/hh_1/imp_1/0",
            content_type="application/pdf",
            size=12,
        ),
    ],
    "drafts": [
        DraftEvent(
            draft_id="d_1",
            title="Fall break",
            all_day=True,
            start_date=date(2026, 10, 12),
            end_date=date(2026, 10, 16),
        ),
        DraftEvent(
            draft_id="d_2",
            title="Orchestra concert",
            all_day=False,
            start_date=date(2026, 12, 10),
            start_time=time(18, 30),
            end_time=time(20, 0),
            location="Auditorium",
            involves=["mem_riley"],
            tier="T1",
            source_label="calendar.pdf",
            confidence=Confidence.LOW,
            note="Hard to read.",
            duplicate_of_event_id="evt_1",
            event_id="evt_2",
            selected_by_default=False,
        ),
    ],
}


def test_every_field_survives(backend: Backend) -> None:
    job = make_job(**FULL)
    backend.imports.create(job)
    assert backend.imports.get(HOUSEHOLD, job.import_id) == job


def test_optional_fields_may_be_absent(backend: Backend) -> None:
    job = make_job()
    backend.imports.create(job)
    assert backend.imports.get(HOUSEHOLD, job.import_id) == job


def test_get_is_household_scoped_and_unknown_is_none(backend: Backend) -> None:
    job = make_job()
    backend.imports.create(job)
    assert backend.imports.get("hh_2", job.import_id) is None
    assert backend.imports.get(HOUSEHOLD, new_import_id(NOW)) is None


def test_newest_first_with_a_limit_and_one_household(backend: Backend) -> None:
    jobs = [make_job(NOW - timedelta(milliseconds=5 - i)) for i in range(5)]
    for job in jobs:
        backend.imports.create(job)
    backend.imports.create(make_job(household_id="hh_2"))
    found = backend.imports.list_recent(HOUSEHOLD, limit=3)
    assert found == [jobs[4], jobs[3], jobs[2]]


def test_ttl_is_epoch_seconds_ninety_days_out(backend: Backend) -> None:
    backend.imports.create(make_job())
    if backend.name == "sqlite":
        (row,) = backend.raw.execute("SELECT * FROM imports").fetchall()
    else:
        (row,) = backend.raw.scan()["Items"]
    assert int(row["ttl"]) == int((NOW + timedelta(days=90)).timestamp())


def test_expired_imports_are_filtered_on_read(backend: Backend) -> None:
    old, live = make_job(NOW - timedelta(days=90)), make_job(NOW - timedelta(days=89))
    backend.imports.create(old)
    backend.imports.create(live)
    assert backend.imports.list_recent(HOUSEHOLD) == [live]
    assert backend.imports.get(HOUSEHOLD, old.import_id) is None


def test_count_since_is_inclusive_and_per_household(backend: Backend) -> None:
    midnight = datetime(2026, 8, 5, 4, 0, tzinfo=UTC)
    backend.imports.create(make_job(midnight - timedelta(milliseconds=1)))
    backend.imports.create(make_job(midnight))
    backend.imports.create(make_job(midnight + timedelta(hours=1)))
    backend.imports.create(make_job(midnight, household_id="hh_2"))
    assert backend.imports.count_since(HOUSEHOLD, since=midnight) == 2


def test_save_replaces_everything(backend: Backend) -> None:
    job = make_job(**FULL)
    backend.imports.create(job)
    bare = make_job(import_id=job.import_id, updated_at=NOW + timedelta(seconds=1))
    assert backend.imports.save(bare, read_at=NOW) is True
    assert backend.imports.get(HOUSEHOLD, job.import_id) == bare


def test_save_refuses_a_stale_copy(backend: Backend) -> None:
    job = make_job()
    backend.imports.create(job)
    first = replace(job, note="first", updated_at=NOW + timedelta(seconds=1))
    second = replace(job, note="second", updated_at=NOW + timedelta(seconds=2))
    assert backend.imports.save(first, read_at=job.updated_at) is True
    assert backend.imports.save(second, read_at=job.updated_at) is False
    assert backend.imports.get(HOUSEHOLD, job.import_id) == first


def test_save_never_creates_a_row(backend: Backend) -> None:
    job = make_job()
    assert backend.imports.save(job, read_at=job.updated_at) is False
    assert backend.imports.list_recent(HOUSEHOLD) == []


def test_only_one_claim_wins(backend: Backend) -> None:
    job = make_job()
    backend.imports.create(job)
    at = NOW + timedelta(seconds=3)
    assert backend.imports.claim(HOUSEHOLD, job.import_id, at=at) is True
    assert backend.imports.claim(HOUSEHOLD, job.import_id, at=at) is False
    assert backend.imports.get(HOUSEHOLD, job.import_id) == replace(
        job, status=ImportStatus.READING, updated_at=at
    )


@pytest.mark.parametrize("status", [s for s in ImportStatus if s is not ImportStatus.QUEUED])
def test_only_a_queued_import_can_be_claimed(backend: Backend, status: ImportStatus) -> None:
    job = make_job(status=status)
    backend.imports.create(job)
    assert backend.imports.claim(HOUSEHOLD, job.import_id, at=NOW) is False
    assert backend.imports.get(HOUSEHOLD, job.import_id) == job


def test_claiming_an_unknown_import_creates_nothing(backend: Backend) -> None:
    assert backend.imports.claim(HOUSEHOLD, new_import_id(NOW), at=NOW) is False
    assert backend.imports.list_recent(HOUSEHOLD) == []


def test_dynamo_item_matches_the_contract(dynamo_resource: Any) -> None:
    job = make_job(**FULL)
    DynamoImportRepo(TEST_TABLE, resource=dynamo_resource).create(job)
    (item,) = dynamo_resource.Table(TEST_TABLE).scan()["Items"]
    assert (item["PK"], item["SK"]) == ("HH#hh_1", f"IMPORT#{job.import_id}")
    assert set(item) == {
        "PK",
        "SK",
        "entity",
        "importId",
        "householdId",
        "status",
        "createdAt",
        "updatedAt",
        "createdBy",
        "forMemberId",
        "note",
        "sourcesJson",
        "summary",
        "errorCode",
        "errorMessage",
        "draftsJson",
        "appliedCount",
        "cognitoSub",
        "ttl",
    }
    assert item["createdAt"] == encode_instant(NOW)
    assert item["appliedCount"] == 1
    assert item["ttl"] == expires_at(job)


def test_dynamo_walks_every_page(dynamo_resource: Any) -> None:
    """Imports past the 1 MB query page must still count toward the cap and be listed."""
    repo = DynamoImportRepo(TEST_TABLE, resource=dynamo_resource, clock=lambda: NOW)
    for i in range(6):
        repo.create(make_job(NOW - timedelta(seconds=i), note="x" * 300_000))
    assert repo.count_since(HOUSEHOLD, since=NOW - timedelta(minutes=1)) == 6
    assert len(repo.list_recent(HOUSEHOLD, limit=6)) == 6


def test_storage_errors_are_translated(dynamo_resource: Any) -> None:
    sqlite = SqliteImportRepo(":memory:")
    sqlite.conn.close()
    with pytest.raises(RepoError):
        sqlite.create(make_job())
    missing = DynamoImportRepo("no-such-table", resource=dynamo_resource)
    with pytest.raises(RepoError):
        missing.create(make_job())
    with pytest.raises(RepoError):
        missing.save(make_job(), read_at=NOW)


def test_ids_sort_by_time_and_do_not_collide() -> None:
    first, second = new_import_id(NOW), new_import_id(NOW + timedelta(milliseconds=1))
    assert first < second and new_import_id(NOW) != first
    assert first.startswith("imp_") and len(first) == 24
    assert int(first[4:16], 16) == int(NOW.timestamp() * 1000)
