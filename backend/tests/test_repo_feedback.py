"""Feedback persistence, held to one contract across both backends."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from airhead.repo import encode_instant
from airhead.repo.base import RepoError
from airhead.repo.feedback import (
    DynamoFeedbackRepo,
    Feedback,
    FeedbackRepo,
    SqliteFeedbackRepo,
    new_feedback_id,
)
from airhead.repo.sqlite import connect
from conftest import TEST_TABLE

HOUSEHOLD = "hh_1"
NOW = datetime(2026, 8, 5, 14, 30, tzinfo=UTC)


@dataclass(frozen=True)
class Backend:
    notes: FeedbackRepo
    name: str
    raw: Any  # sqlite3.Connection | dynamodb.Table


@pytest.fixture(params=["sqlite", "dynamo"])
def backend(request: pytest.FixtureRequest):
    if request.param == "sqlite":
        conn = connect(":memory:")
        yield Backend(SqliteFeedbackRepo(conn, clock=lambda: NOW), "sqlite", conn)
        conn.close()
    else:
        resource = request.getfixturevalue("dynamo_resource")
        yield Backend(
            DynamoFeedbackRepo(TEST_TABLE, resource=resource, clock=lambda: NOW),
            "dynamo",
            resource.Table(TEST_TABLE),
        )


def make_note(feedback_id: str = "fb_1", **kw: Any) -> Feedback:
    fields: dict[str, Any] = {
        "household_id": HOUSEHOLD,
        "member_id": "mem_alex",
        "text": "The week view is too small.",
        "source": "form",
        "created_at": NOW,
    }
    return Feedback(feedback_id=feedback_id, **{**fields, **kw})


def raw_rows(backend: Backend) -> list[dict[str, Any]]:
    if backend.name == "sqlite":
        return [dict(r) for r in backend.raw.execute("SELECT * FROM feedback").fetchall()]
    return backend.raw.scan()["Items"]


def test_every_field_survives(backend: Backend) -> None:
    note = make_note(
        surface="phone",
        user_agent="Mozilla/5.0",
        cognito_sub="sub-1",
        triage_status="held",
        triaged_at=NOW + timedelta(minutes=1),
        triage_attempts=2,
        created_at=NOW.replace(microsecond=123456),
    )
    backend.notes.put(note)
    assert backend.notes.list_recent(HOUSEHOLD) == [note]


def test_optional_fields_may_be_absent(backend: Backend) -> None:
    note = make_note(source="agent")
    backend.notes.put(note)
    assert backend.notes.list_recent(HOUSEHOLD) == [note]


def test_newest_first_with_a_limit_and_one_household(backend: Backend) -> None:
    for i in range(5):
        # Sub-second apart: the fixed-width key is what keeps these in order.
        backend.notes.put(
            make_note(f"fb_{i}", created_at=NOW - timedelta(milliseconds=500 * (5 - i)))
        )
    backend.notes.put(make_note("fb_other", household_id="hh_2"))
    ids = [n.feedback_id for n in backend.notes.list_recent(HOUSEHOLD, limit=3)]
    assert ids == ["fb_4", "fb_3", "fb_2"]


def test_ttl_is_epoch_seconds_a_year_out(backend: Backend) -> None:
    backend.notes.put(make_note())
    (row,) = raw_rows(backend)
    assert int(row["ttl"]) == int((NOW + timedelta(days=365)).timestamp())


def test_expired_notes_are_filtered_on_read(backend: Backend) -> None:
    backend.notes.put(make_note("fb_old", created_at=NOW - timedelta(days=365)))
    backend.notes.put(make_note("fb_live", created_at=NOW - timedelta(days=364)))
    assert [n.feedback_id for n in backend.notes.list_recent(HOUSEHOLD)] == ["fb_live"]


def test_count_since_is_inclusive_and_per_household(backend: Backend) -> None:
    since = NOW - timedelta(hours=1)
    backend.notes.put(make_note("fb_before", created_at=since - timedelta(microseconds=1)))
    backend.notes.put(make_note("fb_at", created_at=since))
    backend.notes.put(make_note("fb_after", created_at=NOW))
    backend.notes.put(make_note("fb_other", household_id="hh_2"))
    assert backend.notes.count_since(HOUSEHOLD, since=since) == 2


def test_mark_notified(backend: Backend) -> None:
    note = make_note()
    backend.notes.put(note)
    backend.notes.mark_notified(note)
    assert backend.notes.list_recent(HOUSEHOLD) == [replace(note, notified=True)]


def test_untriaged_notes_are_oldest_first(backend: Backend) -> None:
    for i in (2, 0, 3, 1):
        backend.notes.put(make_note(f"fb_{i}", created_at=NOW - timedelta(minutes=9 - i)))
    backend.notes.put(make_note("fb_done", triage_status="noted", triaged_at=NOW))
    backend.notes.put(make_note("fb_old", created_at=NOW - timedelta(days=365)))
    backend.notes.put(make_note("fb_other", household_id="hh_2"))
    found = backend.notes.list_untriaged(HOUSEHOLD, limit=3)
    assert [n.feedback_id for n in found] == ["fb_0", "fb_1", "fb_2"]


def test_mark_triage(backend: Backend) -> None:
    note = make_note(notified=True)
    backend.notes.put(note)
    backend.notes.mark_triage(note, status="published", at=NOW, attempts=1)
    done = replace(note, triage_status="published", triaged_at=NOW, triage_attempts=1)
    assert backend.notes.list_recent(HOUSEHOLD) == [done]
    assert backend.notes.list_untriaged(HOUSEHOLD) == []


def test_a_failed_attempt_leaves_the_note_untriaged(backend: Backend) -> None:
    note = make_note()
    backend.notes.put(note)
    backend.notes.mark_triage(note, status=None, at=NOW, attempts=1)
    assert backend.notes.list_untriaged(HOUSEHOLD) == [replace(note, triage_attempts=1)]


def test_clear_triage(backend: Backend) -> None:
    note = make_note(notified=True)
    backend.notes.put(note)
    backend.notes.mark_triage(note, status="held", at=NOW, attempts=2)
    backend.notes.clear_triage(note)
    assert backend.notes.list_untriaged(HOUSEHOLD) == [note]


def test_triage_never_brings_a_note_back(backend: Backend) -> None:
    with pytest.raises(RepoError):
        backend.notes.mark_triage(make_note(), status="published", at=NOW, attempts=0)
    with pytest.raises(RepoError):
        backend.notes.clear_triage(make_note())
    assert raw_rows(backend) == []


def test_the_notification_and_triage_do_not_undo_each_other(backend: Backend) -> None:
    """They run in different functions, each holding the note as it was first stored."""
    note = make_note()
    backend.notes.put(note)
    backend.notes.mark_triage(note, status="noted", at=NOW, attempts=0)
    backend.notes.mark_notified(note)
    (stored,) = backend.notes.list_recent(HOUSEHOLD)
    assert (stored.triage_status, stored.notified) == ("noted", True)


def test_sqlite_gains_the_triage_columns_on_an_existing_table() -> None:
    conn = connect(":memory:")
    SqliteFeedbackRepo(conn).put(make_note())
    for column in ("triage_status", "triaged_at", "triage_attempts"):
        conn.execute(f"ALTER TABLE feedback DROP COLUMN {column}")
    repo = SqliteFeedbackRepo(conn, clock=lambda: NOW)
    assert repo.list_untriaged(HOUSEHOLD) == [make_note()]
    conn.close()


def test_dynamo_item_matches_the_contract(dynamo_resource: Any) -> None:
    DynamoFeedbackRepo(TEST_TABLE, resource=dynamo_resource).put(make_note())
    (item,) = dynamo_resource.Table(TEST_TABLE).scan()["Items"]
    created = encode_instant(NOW)
    assert item == {
        "PK": "HH#hh_1",
        "SK": f"FEEDBACK#{created}#fb_1",
        "entity": "feedback",
        "feedbackId": "fb_1",
        "householdId": "hh_1",
        "memberId": "mem_alex",
        "text": "The week view is too small.",
        "source": "form",
        "createdAt": created,
        "notified": False,
        "ttl": int((NOW + timedelta(days=365)).timestamp()),
    }


def test_dynamo_mark_notified_never_creates_a_stub_row(dynamo_resource: Any) -> None:
    repo = DynamoFeedbackRepo(TEST_TABLE, resource=dynamo_resource)
    with pytest.raises(RepoError):
        repo.mark_notified(make_note())
    assert dynamo_resource.Table(TEST_TABLE).scan()["Items"] == []


def test_dynamo_walks_every_page(dynamo_resource: Any) -> None:
    """Notes past the 1 MB query page must still count toward the cap and be listed."""
    repo = DynamoFeedbackRepo(TEST_TABLE, resource=dynamo_resource, clock=lambda: NOW)
    for i in range(6):
        repo.put(make_note(f"fb_{i}", text="x" * 300_000, created_at=NOW + timedelta(seconds=i)))
    assert repo.count_since(HOUSEHOLD, since=NOW) == 6
    assert len(repo.list_recent(HOUSEHOLD, limit=6)) == 6
    assert len(repo.list_untriaged(HOUSEHOLD, limit=6)) == 6


def test_sqlite_errors_are_translated() -> None:
    repo = SqliteFeedbackRepo(":memory:")
    repo.conn.close()
    with pytest.raises(RepoError):
        repo.put(make_note())


def test_feedback_id_shape() -> None:
    first, second = new_feedback_id(), new_feedback_id()
    assert first != second
    assert first.startswith("fb_") and len(first) == 15
    int(first[3:], 16)
