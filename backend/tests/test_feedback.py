"""`FeedbackChannel.send`, the code path the form and the agent share, and its notifier."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from airhead.api.errors import InvalidRequest, TooManyRequests
from airhead.domain import Member, MemberRole
from airhead.feedback import (
    FEEDBACK_DAILY_CAP,
    MAX_SUBJECT,
    FeedbackChannel,
    SnsFeedbackNotifier,
    subject_for,
)
from airhead.repo.base import RepoError
from airhead.repo.feedback import SqliteFeedbackRepo
from fakes import ALEX, HOUSEHOLD, TZ

# 4:15 PM on Aug 4 in New York.
NOW = datetime(2026, 8, 4, 20, 15, tzinfo=UTC)
TOPIC = "test-topic"
SECRET = "the gate code is wrong"


class FakeSns:
    def __init__(self, error: Exception | None = None) -> None:
        self.published: list[dict[str, Any]] = []
        self.error = error

    def publish(self, **kwargs: Any) -> dict[str, str]:
        if self.error is not None:
            raise self.error
        self.published.append(kwargs)
        return {"MessageId": "m-1"}


class Clock:
    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def repo(clock: Clock, sqlite_conn: Any) -> SqliteFeedbackRepo:
    return SqliteFeedbackRepo(sqlite_conn, clock=clock)


def channel(repo: Any, clock: Clock, sns: FakeSns | None = None, **kw: Any) -> FeedbackChannel:
    return FeedbackChannel(
        household_id=HOUSEHOLD,
        repo=repo,
        clock=clock,
        tz=TZ,
        notifier=SnsFeedbackNotifier(TOPIC, client=sns) if sns else None,
        **kw,
    )


# --- validation --------------------------------------------------------------


def test_text_is_trimmed_before_it_is_stored(repo: Any, clock: Clock) -> None:
    note = channel(repo, clock).send("  too small\n", sender=ALEX, source="form")
    assert note.text == "too small"
    assert repo.list_recent(HOUSEHOLD) == [note]


@pytest.mark.parametrize("text", ["", "  \n ", "x" * 2001])
def test_out_of_bounds_text_is_refused_and_not_stored(repo: Any, clock: Clock, text: str) -> None:
    sns = FakeSns()
    with pytest.raises(InvalidRequest):
        channel(repo, clock, sns).send(text, sender=ALEX, source="form")
    assert repo.list_recent(HOUSEHOLD) == [] and sns.published == []


def test_bounds_apply_after_trimming(repo: Any, clock: Clock) -> None:
    note = channel(repo, clock).send(f"  {'x' * 2000}  ", sender=ALEX, source="form")
    assert len(note.text) == 2000


def test_half_an_emoji_does_not_lose_the_note(repo: Any, clock: Clock) -> None:
    note = channel(repo, clock).send("love it \ud83d", sender=ALEX, source="form")
    assert note.text == "love it ?"
    assert repo.list_recent(HOUSEHOLD) == [note]


# --- the cap -----------------------------------------------------------------


def test_cap_is_twenty_combined_and_resets_at_local_midnight(repo: Any, clock: Clock) -> None:
    ch = channel(repo, clock, sns := FakeSns())
    assert FEEDBACK_DAILY_CAP == 20
    for i in range(FEEDBACK_DAILY_CAP):
        ch.send(f"note {i}", sender=ALEX, source="agent" if i % 2 else "form")

    # 11:59:59 PM in New York: already Aug 5 in UTC, still the same household day.
    clock.at = datetime(2026, 8, 5, 3, 59, 59, tzinfo=UTC)
    for source in ("form", "agent"):
        with pytest.raises(TooManyRequests) as refused:
            ch.send("one more", sender=ALEX, source=source)
        assert refused.value.code == "rate_limited"
    assert len(sns.published) == FEEDBACK_DAILY_CAP
    assert len(repo.list_recent(HOUSEHOLD, limit=50)) == FEEDBACK_DAILY_CAP

    clock.at += timedelta(seconds=1)
    ch.send("new day", sender=ALEX, source="form")


# --- notification ------------------------------------------------------------


def test_a_published_note_is_marked_notified(repo: Any, clock: Clock) -> None:
    sns = FakeSns()
    note = channel(repo, clock, sns, user_agent="Mozilla/5.0 (iPhone)").send(
        "The week view is too small.", sender=ALEX, source="form", surface="phone"
    )
    assert note.notified is True
    assert repo.list_recent(HOUSEHOLD) == [note]
    assert sns.published == [
        {
            "TopicArn": TOPIC,
            "Subject": "Airhead feedback from Alex",
            "Message": (
                "The week view is too small.\n"
                "\n"
                "From: Alex\n"
                "When: Tue, Aug 4, 2026 at 4:15 PM EDT\n"
                "Via: form (phone)\n"
                "Device: Mozilla/5.0 (iPhone)\n"
                f"Id: {note.feedback_id}"
            ),
        }
    ]


def test_unknown_surface_and_device_are_left_out_of_the_message(repo: Any, clock: Clock) -> None:
    sns = FakeSns()
    channel(repo, clock, sns).send("hi", sender=ALEX, source="agent")
    message = sns.published[0]["Message"]
    assert "Via: agent\n" in message
    assert "Device" not in message


def test_no_notifier_stores_and_reports_not_notified(repo: Any, clock: Clock) -> None:
    note = channel(repo, clock).send("hi", sender=ALEX, source="form")
    assert note.notified is False
    assert repo.list_recent(HOUSEHOLD) == [note]


def test_a_failed_publish_keeps_the_note_and_logs_no_text(
    repo: Any, clock: Clock, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `airhead` stops propagating once the app configures logging; caplog needs it back.
    monkeypatch.setattr(logging.getLogger("airhead"), "propagate", True)
    sns = FakeSns(error=RuntimeError(f"rejected: {SECRET}"))
    with caplog.at_level(logging.INFO, logger="airhead"):
        note = channel(repo, clock, sns).send(SECRET, sender=ALEX, source="form")
    assert note.notified is False
    assert repo.list_recent(HOUSEHOLD) == [note]

    assert {r.msg for r in caplog.records} == {"feedback_notify_failed", "feedback_saved"}
    assert not any(SECRET in str(r.__dict__) for r in caplog.records)
    assert all(r.exc_info is None for r in caplog.records)


def test_the_note_is_stored_before_it_is_sent(repo: Any, clock: Clock) -> None:
    seen: list[int] = []

    class Peek:
        def notify(self, note: Any, **_: Any) -> None:
            seen.append(len(repo.list_recent(HOUSEHOLD)))

    FeedbackChannel(household_id=HOUSEHOLD, repo=repo, clock=clock, tz=TZ, notifier=Peek()).send(
        "hi", sender=ALEX, source="form"
    )
    assert seen == [1]


def test_failing_to_record_the_notification_is_not_an_error(
    repo: Any, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_note: Any) -> None:
        raise RepoError("throttled")

    monkeypatch.setattr(repo, "mark_notified", broken)
    sns = FakeSns()
    note = channel(repo, clock, sns).send("hi", sender=ALEX, source="form")
    assert len(sns.published) == 1
    assert note.feedback_id


def test_a_network_error_recording_the_notification_is_not_an_error(
    repo: Any, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Not a RepoError: botocore's connection errors are not wrapped by the repo.
    def broken(_note: Any) -> None:
        raise ConnectionError("endpoint unreachable")

    monkeypatch.setattr(repo, "mark_notified", broken)
    sns = FakeSns()
    note = channel(repo, clock, sns).send("hi", sender=ALEX, source="form")
    assert len(sns.published) == 1
    assert note.notified is True


def test_a_failed_store_raises_and_sends_nothing(
    repo: Any, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_note: Any) -> None:
        raise RepoError("down")

    monkeypatch.setattr(repo, "put", broken)
    sns = FakeSns()
    with pytest.raises(RepoError):
        channel(repo, clock, sns).send("hi", sender=ALEX, source="form")
    assert sns.published == []


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Zoë", "Airhead feedback from Zoe"),
        ("Alex\r\nBcc: x", "Airhead feedback from Alex Bcc: x"),
        ("小明", "Airhead feedback from a family member"),
    ],
)
def test_subject_is_ascii_and_one_line(name: str, expected: str) -> None:
    assert subject_for(_named(name)) == expected


def test_subject_is_bounded() -> None:
    assert len(subject_for(_named("a" * 300))) == MAX_SUBJECT


def _named(name: str) -> Member:
    return Member(
        member_id="mem_x",
        household_id=HOUSEHOLD,
        display_name=name,
        role=MemberRole.ADULT,
        color="#7aa2f7",
    )


def test_the_real_sns_client_gives_up_well_inside_the_lambda_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    config = SnsFeedbackNotifier(TOPIC).client.meta.config
    attempts = config.retries["total_max_attempts"]
    assert (config.connect_timeout + config.read_timeout) * attempts <= 10
