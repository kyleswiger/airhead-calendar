from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from airhead import admin
from airhead.repo.dynamo import DynamoEventRepo, DynamoMemberRepo
from airhead.repo.feedback import DynamoFeedbackRepo, Feedback
from airhead.triage import worker
from airhead.triage.outbox import DynamoOutboxRepo
from airhead.triage.paraphrase import Paraphrase
from conftest import TEST_TABLE
from fakes import make_event


@pytest.fixture
def table(dynamo_resource: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("AIRHEAD_TABLE", TEST_TABLE)
    return dynamo_resource


def test_add_and_list_members(table: Any, capsys: pytest.CaptureFixture[str]) -> None:
    rc = admin.main(
        ["add-member", "--household", "hh_f", "--id", "mem_kim", "--name", "Kim"]
        + ["--role", "adult", "--color", "#7aa2f7"]
    )
    assert rc == 0
    member = DynamoMemberRepo().get("hh_f", "mem_kim")
    assert member is not None and member.display_name == "Kim" and member.is_adult

    assert admin.main(["list-members", "--household", "hh_f"]) == 0
    assert "mem_kim\tadult\t#7aa2f7\tKim" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("member_id", "color"), [("Kim", "#7aa2f7"), ("mem_kim", "blue"), ("mem_KIM", "#7aa2f7")]
)
def test_add_member_rejects_bad_input(table: Any, member_id: str, color: str) -> None:
    rc = admin.main(
        ["add-member", "--household", "hh_f", "--id", member_id, "--name", "Kim"]
        + ["--role", "adult", "--color", color]
    )
    assert rc == 2
    assert DynamoMemberRepo().list("hh_f") == []


def test_move_event_between_households(table: Any) -> None:
    admin.main(
        ["add-member", "--household", "hh_f", "--id", "mem_kim", "--name", "Kim"]
        + ["--role", "adult", "--color", "#7aa2f7"]
    )
    events = DynamoEventRepo()
    events.put(
        make_event(
            "evt_real",
            title="Night market",
            start=datetime(2026, 10, 10, 22, tzinfo=UTC),
            end=datetime(2026, 10, 11, 1, tzinfo=UTC),
            owner="mem_alex",
        )
    )

    rc = admin.main(
        ["move-event", "--from", "hh_1", "--to", "hh_f", "--event", "evt_real"]
        + ["--owner", "mem_kim"]
    )
    assert rc == 0
    moved = events.get("hh_f", "evt_real")
    assert moved is not None and moved.owner_member_id == "mem_kim" and moved.deleted_at is None
    original = events.get("hh_1", "evt_real")
    assert original is not None and original.deleted_at is not None


def test_move_event_requires_target_member(table: Any) -> None:
    DynamoEventRepo().put(
        make_event(
            "evt_real",
            start=datetime(2026, 10, 10, 22, tzinfo=UTC),
            end=datetime(2026, 10, 11, 1, tzinfo=UTC),
        )
    )
    rc = admin.main(
        ["move-event", "--from", "hh_1", "--to", "hh_f", "--event", "evt_real"]
        + ["--owner", "mem_nobody"]
    )
    assert rc == 1


def test_list_feedback_newest_first(table: Any, capsys: pytest.CaptureFixture[str]) -> None:
    repo = DynamoFeedbackRepo()
    now = datetime.now(UTC).replace(microsecond=0)
    sent = {"surface": "phone", "notified": True, "triage_status": "held"}
    for i, extra in enumerate([{}, sent, {"source": "agent"}]):
        repo.put(
            Feedback(
                feedback_id=f"fb_{i}",
                household_id="hh_f",
                member_id="mem_kim",
                text=f"note {i}\nsecond line",
                created_at=now + timedelta(seconds=i),
                **{"source": "form", **extra},
            )
        )
    assert admin.main(["list-feedback", "--household", "hh_f", "--limit", "2"]) == 0
    newest, middle = ((now + timedelta(seconds=i)).isoformat() for i in (2, 1))
    assert capsys.readouterr().out == (
        f"{newest}\tmem_kim\tagent/-\tnot-notified\t-\tfb_2\n    note 2\n    second line\n"
        f"{middle}\tmem_kim\tform/phone\tnotified\theld\tfb_1\n    note 1\n    second line\n"
    )


def test_list_feedback_rejects_a_bad_limit(table: Any) -> None:
    with pytest.raises(SystemExit):
        admin.main(["list-feedback", "--household", "hh_f", "--limit", "0"])


@pytest.fixture
def note(table: Any) -> Feedback:
    admin.main(
        ["add-member", "--household", "hh_f", "--id", "mem_kim", "--name", "Kim"]
        + ["--role", "adult", "--color", "#7aa2f7"]
    )
    stored = Feedback(
        feedback_id="fb_1",
        household_id="hh_f",
        member_id="mem_kim",
        text="moon please",
        source="form",
        created_at=datetime.now(UTC),
    )
    DynamoFeedbackRepo().put(stored)
    return stored


def statuses() -> list[str | None]:
    return [n.triage_status for n in DynamoFeedbackRepo().list_recent("hh_f")]


def test_triage_feedback(
    note: Feedback, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    said = Paraphrase("idea", True, "agenda", "Show the moon phase", "A wish for a moon icon.")
    monkeypatch.setattr(worker, "build_paraphraser", lambda: lambda text, *, time_left: said)
    since = note.created_at.date()
    capsys.readouterr()

    assert admin.main(["triage-feedback", "--household", "hh_f", "--dry-run"]) == 0
    assert capsys.readouterr().out == "fb_1\tpublished\n"
    assert statuses() == [None]
    assert DynamoOutboxRepo().list_since(since) == []

    assert admin.main(["triage-feedback", "--household", "hh_f"]) == 0
    assert capsys.readouterr().out == "fb_1\tpublished\n"
    assert statuses() == ["published"]
    assert [r.title for r in DynamoOutboxRepo().list_since(since)] == ["Show the moon phase"]


@pytest.mark.parametrize("status", ["manual", "held", "private", "noted"])
def test_mark_feedback(note: Feedback, status: str) -> None:
    args = ["mark-feedback", "--household", "hh_f", "--id", "fb_1", "--status", status]
    assert admin.main(args) == 0
    assert statuses() == [status]
    assert DynamoFeedbackRepo().list_untriaged("hh_f") == []


def test_mark_feedback_retry_puts_a_held_note_back_in_the_queue(
    note: Feedback, capsys: pytest.CaptureFixture[str]
) -> None:
    DynamoFeedbackRepo().mark_triage(note, status="held", at=note.created_at, attempts=2)
    args = ["mark-feedback", "--household", "hh_f", "--id", "fb_1", "--status", "retry"]
    assert admin.main(args) == 0
    assert DynamoFeedbackRepo().list_untriaged("hh_f") == [note]
    assert capsys.readouterr().err == ""


def test_triage_feedback_fails_when_the_model_cannot_be_reached(
    note: Feedback, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down(text: str, *, time_left: float) -> Paraphrase:
        raise ConnectionError(text)

    monkeypatch.setattr(worker, "build_paraphraser", lambda: down)
    capsys.readouterr()
    assert admin.main(["triage-feedback", "--household", "hh_f"]) == 1
    assert capsys.readouterr().out == "fb_1\terror\tConnectionError\n"
    assert DynamoFeedbackRepo().list_untriaged("hh_f") == [note]


@pytest.mark.parametrize("again", ["held", "retry"])
def test_mark_feedback_says_a_published_note_is_still_out(
    note: Feedback, again: str, capsys: pytest.CaptureFixture[str]
) -> None:
    DynamoFeedbackRepo().mark_triage(note, status="published", at=note.created_at, attempts=0)
    args = ["mark-feedback", "--household", "hh_f", "--id", "fb_1", "--status", again]
    assert admin.main(args) == 0
    assert "already published" in capsys.readouterr().err


def test_mark_feedback_rejects_an_unknown_note_or_status(note: Feedback) -> None:
    args = ["mark-feedback", "--household", "hh_f", "--id", "fb_2", "--status", "manual"]
    assert admin.main(args) == 1
    with pytest.raises(SystemExit):
        admin.main([*args[:-1], "published"])
    assert statuses() == [None]
