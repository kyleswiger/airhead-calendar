"""`POST /api/feedback` and the agent route, through the real Lambda entry point.

As in `test_api_family.py`: the realm, the verified `sub` and the family-only tool all
hang off the API Gateway event, which a TestClient never builds.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from airhead.agent.prompt import build_system
from airhead.api import deps
from airhead.api.app import app
from airhead.domain import Member, MemberRole
from airhead.feedback import FEEDBACK_DAILY_CAP, SnsFeedbackNotifier
from airhead.handler import handler
from airhead.repo.feedback import SqliteFeedbackRepo
from airhead.repo.sqlite import connect
from airhead.repo.turns import SqliteTurnRepo
from fakes import (
    HOUSEHOLD,
    ROSTER,
    TZ,
    InMemoryEventRepo,
    InMemoryMemberRepo,
    InMemoryRoutineRepo,
    InMemorySourceRepo,
)
from test_agent_runner import FakeClient, calls, says
from test_feedback import FakeSns

FAMILY = "hh_family_test"
NOW = datetime(2026, 8, 4, 20, 15, 30, tzinfo=UTC)
CLAIMS = {"sub": "0f6e-test-sub", "token_use": "access"}
PARENT, TEEN = (
    Member(
        member_id=f"mem_{name.lower()}",
        household_id=FAMILY,
        display_name=name,
        role=role,
        color="#7aa2f7",
    )
    for name, role in (("Parent", MemberRole.ADULT), ("Teen", MemberRole.MINOR))
)


class SpyMembers(InMemoryMemberRepo):
    reads = 0

    def get(self, household_id: str, member_id: str) -> Member | None:
        self.reads += 1
        return super().get(household_id, member_id)


@dataclass
class World:
    notes: SqliteFeedbackRepo
    members: SpyMembers
    sns: FakeSns
    monkeypatch: pytest.MonkeyPatch

    def stored(self, household: str = FAMILY) -> list[Any]:
        return self.notes.list_recent(household, limit=50)

    def model(self, *scripts: Any) -> FakeClient:
        client = FakeClient(*scripts)
        self.monkeypatch.setattr(deps, "_anthropic_client", lambda: client)
        return client

    def configure(self, **env: str) -> None:
        for key, value in env.items():
            self.monkeypatch.setenv(key, value)
        deps.get_settings.cache_clear()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setenv("AIRHEAD_HOUSEHOLD_ID", HOUSEHOLD)
    monkeypatch.setenv("AIRHEAD_FAMILY_HOUSEHOLD_ID", FAMILY)
    monkeypatch.delenv("AIRHEAD_FEEDBACK_TOPIC_ARN", raising=False)
    monkeypatch.delenv("AIRHEAD_FEEDBACK_OWNER_MEMBER_ID", raising=False)
    deps.get_settings.cache_clear()

    conn = connect(":memory:")
    notes = SqliteFeedbackRepo(conn, clock=lambda: NOW)
    members = SpyMembers([*ROSTER, PARENT, TEEN])
    sns = FakeSns()
    events, routines, sources = InMemoryEventRepo(), InMemoryRoutineRepo(), InMemorySourceRepo()
    turns = SqliteTurnRepo(conn, clock=lambda: NOW)
    app.dependency_overrides.clear()
    app.dependency_overrides.update(
        {
            deps.get_event_repo: lambda: events,
            deps.get_member_repo: lambda: members,
            deps.get_routine_repo: lambda: routines,
            deps.get_source_repo: lambda: sources,
            deps.get_turn_repo: lambda: turns,
            deps.get_feedback_repo: lambda: notes,
            deps.get_feedback_notifier: lambda: SnsFeedbackNotifier("test-topic", client=sns),
            deps.get_clock: lambda: lambda: NOW,
            deps.get_tz: lambda: TZ,
        }
    )
    yield World(notes=notes, members=members, sns=sns, monkeypatch=monkeypatch)
    app.dependency_overrides.clear()
    deps.get_settings.cache_clear()
    conn.close()


def post(
    path: str,
    body: Any,
    *,
    member: str | None = "mem_parent",
    claims: dict[str, Any] | None = CLAIMS,
    user_agent: str = "Mozilla/5.0 (iPhone)",
) -> tuple[int, Any]:
    headers = {"content-type": "application/json", "user-agent": user_agent}
    if member is not None:
        headers["x-airhead-member"] = member
    context: dict[str, Any] = {
        "http": {
            "method": "POST",
            "path": path,
            "protocol": "HTTP/1.1",
            "sourceIp": "203.0.113.7",
            "userAgent": user_agent,
        },
        "requestId": "req-test",
        "stage": "$default",
    }
    if claims is not None:
        context["authorizer"] = {"jwt": {"claims": claims, "scopes": None}}
    response = handler(
        {
            "version": "2.0",
            "routeKey": "$default",
            "rawPath": path,
            "rawQueryString": "",
            "headers": headers,
            "requestContext": context,
            "isBase64Encoded": False,
            "body": json.dumps(body),
        },
        None,
    )
    return response["statusCode"], json.loads(response["body"])


# --- the form ----------------------------------------------------------------


def test_a_note_is_stored_with_its_provenance(world: World) -> None:
    status, payload = post("/family/api/feedback", {"text": "  Too small. ", "surface": "phone"})
    assert status == 201
    (note,) = world.stored()
    assert payload == {"feedbackId": note.feedback_id, "createdAt": "2026-08-04T20:15:30Z"}
    assert note.feedback_id.startswith("fb_")
    assert (note.text, note.member_id, note.source) == ("Too small.", "mem_parent", "form")
    assert (note.surface, note.user_agent) == ("phone", "Mozilla/5.0 (iPhone)")
    assert note.cognito_sub == CLAIMS["sub"]
    assert note.notified is True
    assert world.sns.published[0]["Subject"] == "Airhead feedback from Parent"


def test_surface_is_optional_and_the_user_agent_is_truncated(world: World) -> None:
    status, _ = post("/family/api/feedback", {"text": "hi"}, user_agent="u" * 1000)
    assert status == 201
    (note,) = world.stored()
    assert note.surface is None
    assert note.user_agent == "u" * 300


def test_a_minor_may_send_one(world: World) -> None:
    status, _ = post("/family/api/feedback", {"text": "hi"}, member="mem_teen")
    assert status == 201
    assert world.stored()[0].member_id == "mem_teen"


def test_a_failed_publish_is_still_a_201(world: World) -> None:
    world.sns.error = RuntimeError("sns is down")
    status, _ = post("/family/api/feedback", {"text": "hi"})
    assert status == 201
    assert world.stored()[0].notified is False


@pytest.mark.parametrize("member", ["mem_alex", "mem_parent", "mem_nobody", None])
@pytest.mark.parametrize("body", [{"text": "hi"}, {"text": ""}, {}])
def test_the_demo_is_refused_before_anything_is_read(
    world: World, member: str | None, body: dict[str, str]
) -> None:
    status, payload = post("/api/feedback", body, member=member, claims=None)
    assert status == 403
    assert payload["error"]["code"] == "forbidden"
    assert world.members.reads == 0
    assert world.stored() == [] and world.stored(HOUSEHOLD) == []
    assert world.sns.published == []


@pytest.mark.parametrize(
    "body",
    [
        {"text": ""},
        {"text": " \n "},
        {"text": "x" * 2001},
        {"text": 42},
        {"text": None},
        {},
        {"text": "hi", "surface": "watch"},
        {"text": "hi", "memberId": "mem_teen"},
    ],
)
def test_bad_bodies_are_422(world: World, body: dict[str, Any]) -> None:
    status, payload = post("/family/api/feedback", body)
    assert status == 422
    assert payload["error"]["code"] == "validation_error"
    assert world.stored() == []


def test_the_cap_is_429_and_stores_nothing(world: World) -> None:
    for _ in range(FEEDBACK_DAILY_CAP):
        assert post("/family/api/feedback", {"text": "hi"})[0] == 201
    status, payload = post("/family/api/feedback", {"text": "one more"})
    assert status == 429
    assert payload["error"]["code"] == "rate_limited"
    assert len(world.stored()) == FEEDBACK_DAILY_CAP


@pytest.mark.parametrize("member", [None, "mem_nobody", "mem_alex"])
def test_a_missing_or_unknown_member_is_401(world: World, member: str | None) -> None:
    status, _ = post("/family/api/feedback", {"text": "hi"}, member=member)
    assert status == 401
    assert world.stored() == []


def test_no_verified_claims_is_401(world: World) -> None:
    status, _ = post("/family/api/feedback", {"text": "hi"}, claims=None)
    assert status == 401


# --- configuration -----------------------------------------------------------


def test_without_a_topic_there_is_no_notifier(world: World) -> None:
    assert deps.get_feedback_notifier() is None
    del app.dependency_overrides[deps.get_feedback_notifier]
    status, _ = post("/family/api/feedback", {"text": "hi"})
    assert status == 201
    assert world.stored()[0].notified is False


def test_a_topic_selects_the_sns_notifier(world: World) -> None:
    world.configure(AIRHEAD_FEEDBACK_TOPIC_ARN="test-topic")
    notifier = deps.get_feedback_notifier()
    assert isinstance(notifier, SnsFeedbackNotifier)
    assert deps.get_feedback_notifier() is notifier  # warm invocations reuse the client


# --- the agent, per realm ----------------------------------------------------


def test_the_family_agent_can_send_a_note(world: World) -> None:
    world.configure(AIRHEAD_FEEDBACK_OWNER_MEMBER_ID="mem_parent")
    client = world.model([calls("send_feedback", message="Too small."), says("Sent it.")])
    status, payload = post(
        "/family/api/agent/turn",
        # A client clock from another day must not date the note or pick its cap.
        {"message": "tell Parent it's too small", "now": "2020-01-01T00:00:00Z"},
        member="mem_teen",
    )
    assert status == 200
    (note,) = world.stored()
    assert payload["actions"] == [
        {"tool": "send_feedback", "status": "ok", "eventId": None, "detail": note.feedback_id}
    ]
    assert (note.source, note.surface, note.member_id) == ("agent", None, "mem_teen")
    assert (note.user_agent, note.cognito_sub) == ("Mozilla/5.0 (iPhone)", CLAIMS["sub"])
    assert note.created_at == NOW
    assert note.notified is True
    request = client.requests[0]
    assert "send_feedback" in [t.name for t in request["tools"]]
    assert "note to Parent" in json.dumps(request["system"])


def test_the_demo_agent_is_unchanged(world: World) -> None:
    world.configure(
        AIRHEAD_FEEDBACK_OWNER_MEMBER_ID="mem_alex", AIRHEAD_FEEDBACK_TOPIC_ARN="test-topic"
    )
    client = world.model([says("Hi.")])
    status, _ = post("/api/agent/turn", {"message": "hi"}, member="mem_alex", claims=None)
    assert status == 200
    request = client.requests[0]
    assert "send_feedback" not in [t.name for t in request["tools"]]
    assert request["system"] == build_system(ROSTER)
    assert "send_feedback" not in json.dumps(request["system"])


def test_the_form_and_the_agent_share_one_cap(world: World) -> None:
    for _ in range(FEEDBACK_DAILY_CAP):
        post("/family/api/feedback", {"text": "hi"})
    world.model([calls("send_feedback", message="one more"), says("I couldn't.")])
    status, payload = post("/family/api/agent/turn", {"message": "send a note"})
    assert status == 200
    assert payload["actions"] == [
        {"tool": "send_feedback", "status": "error", "eventId": None, "detail": "rate_limited"}
    ]
    assert len(world.stored()) == FEEDBACK_DAILY_CAP
