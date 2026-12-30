"""`/api/meals` and the agent route, through the real Lambda entry point.

As in `test_api_family.py`, the realm hangs off the API Gateway event, which a TestClient
never builds. The repositories are the real ones, wired by `deps` from the environment, on
both backends: `agent_meals` is called with a request rather than resolved by FastAPI, so
an override would not reach it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import pytest

from airhead.agent.prompt import build_system
from airhead.api import deps
from airhead.api import meals as meals_api
from airhead.api.app import app
from airhead.domain import Member
from airhead.handler import handler
from airhead.repo.meals import DynamoMealRepo, SqliteMealRepo
from airhead.repo.seed import roster
from conftest import TEST_TABLE
from fakes import HOUSEHOLD, TZ, make_event
from test_agent_runner import FakeClient, calls, says

FAMILY = "hh_family_test"
NOW = datetime(2026, 8, 4, 20, 15, 30, tzinfo=UTC)
CLAIMS = {"sub": "0f6e-test-sub", "token_use": "access"}
MEALS = "/family/api/meals"
WEEK = {"start": "2026-08-03", "end": "2026-08-09"}
TACOS = {"date": "2026-08-06", "title": "Tacos"}
TOOLS = ["clear_meal", "get_meals", "portion_plan", "set_meal"]


def clear_caches() -> None:
    for cached in (deps.get_settings, deps.sqlite_conn, deps._repos):
        cached.cache_clear()
    meals_api._sqlite_repo.cache_clear()
    meals_api._dynamo_repo.cache_clear()


@dataclass
class World:
    monkeypatch: pytest.MonkeyPatch

    def stored(self, household: str = FAMILY) -> list[Any]:
        return meals_api.get_meal_repo().list_range(household, date.min, date.max)

    def model(self, *scripts: Any) -> FakeClient:
        client = FakeClient(*scripts)
        self.monkeypatch.setattr(deps, "_anthropic_client", lambda: client)
        return client


@pytest.fixture(params=["sqlite", "dynamodb"])
def world(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    if request.param == "dynamodb":
        request.getfixturevalue("dynamo_resource")
    monkeypatch.setenv("AIRHEAD_REPO_BACKEND", request.param)
    monkeypatch.setenv("AIRHEAD_SQLITE_PATH", ":memory:")
    monkeypatch.setenv("AIRHEAD_TABLE", TEST_TABLE)
    monkeypatch.setenv("AIRHEAD_HOUSEHOLD_ID", HOUSEHOLD)
    monkeypatch.setenv("AIRHEAD_FAMILY_HOUSEHOLD_ID", FAMILY)
    clear_caches()
    for household in (HOUSEHOLD, FAMILY):
        for member in roster(household):
            deps.get_member_repo().put(member)
    app.dependency_overrides.clear()
    app.dependency_overrides.update({deps.get_clock: lambda: lambda: NOW, deps.get_tz: lambda: TZ})
    # `agent_meals` asks for the clock itself.
    monkeypatch.setattr(deps, "_utc_now", lambda: NOW)
    # The repository drops expired rows by its own clock; unpinned, these tests would start
    # to fail once their dates are 400 days old.
    meals_api.get_meal_repo()._clock = lambda: NOW
    yield World(monkeypatch)
    app.dependency_overrides.clear()
    if request.param == "sqlite":
        deps.sqlite_conn().close()
    clear_caches()


def send(
    method: str,
    path: str,
    body: Any = None,
    *,
    query: dict[str, str] | None = None,
    member: str | None = "mem_alex",
    claims: dict[str, Any] | None = CLAIMS,
) -> tuple[int, Any]:
    headers = {"content-type": "application/json"}
    if member is not None:
        headers["x-airhead-member"] = member
    context: dict[str, Any] = {
        "http": {
            "method": method,
            "path": path,
            "protocol": "HTTP/1.1",
            "sourceIp": "203.0.113.7",
            "userAgent": "test",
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
            "rawQueryString": urlencode(query or {}),
            "headers": headers,
            "requestContext": context,
            "isBase64Encoded": False,
            "body": None if body is None else json.dumps(body),
        },
        None,
    )
    return response["statusCode"], json.loads(response["body"]) if response["body"] else None


# --- setting a meal ----------------------------------------------------------


def test_create_fills_in_the_defaults(world: World) -> None:
    status, payload = send("POST", MEALS, {**TACOS, "title": "  Tacos "})
    assert status == 200
    assert payload == {
        "date": "2026-08-06",
        "title": "Tacos",
        "kind": "fresh",
        "servings": None,
        "eaters": None,
        "leftoverPortions": None,
        "leftoverFrom": None,
        "note": None,
    }
    (meal,) = world.stored()
    assert (meal.updated_by, meal.updated_at) == ("mem_alex", NOW)
    assert world.stored(HOUSEHOLD) == []


def test_every_field_comes_back(world: World) -> None:
    body = {
        "date": "2026-08-07",
        "title": "Chili",
        "kind": "leftover",
        "servings": 6,
        "eaters": 4,
        "leftoverFrom": "2026-08-05",
        "note": "Warm the bowls",
    }
    status, payload = send("POST", MEALS, body)
    assert status == 200
    assert payload == {**body, "leftoverPortions": 2}
    assert send("GET", MEALS, query=WEEK) == (200, {"meals": [payload]})


def test_a_second_post_replaces_the_day_whole(world: World) -> None:
    send("POST", MEALS, {**TACOS, "servings": 6, "note": "Extra lime"})
    status, payload = send(
        "POST", MEALS, {**TACOS, "title": "Chili", "servings": None}, member="mem_sam"
    )
    assert status == 200
    assert (payload["title"], payload["servings"], payload["note"]) == ("Chili", None, None)
    (meal,) = world.stored()
    assert meal.updated_by == "mem_sam"


def test_leftover_portions_never_go_below_zero(world: World) -> None:
    _, payload = send("POST", MEALS, {**TACOS, "servings": 2, "eaters": 4})
    assert payload["leftoverPortions"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"title": ""},
        {"title": "   "},
        {"title": "x" * 81},
        {"title": None},
        {"date": "someday"},
        {"date": None},
        {"date": "2025-06-01"},  # already older than the 400 days a meal is kept
        {"kind": "frozen"},
        {"kind": None},
        {"servings": 0},
        {"servings": 51},
        {"servings": 2.5},
        {"eaters": 0},
        {"eaters": 21},
        {"note": "x" * 201},
        {"updatedBy": "mem_sam"},
        {"leftoverFrom": "2026-08-05"},  # the kind is fresh
        {"kind": "leftover", "leftoverFrom": "2026-08-06"},
        {"kind": "leftover", "leftoverFrom": "2026-08-07"},
    ],
)
def test_bad_bodies_are_422_and_store_nothing(world: World, change: dict[str, Any]) -> None:
    status, payload = send("POST", MEALS, {**TACOS, **change})
    assert status == 422
    assert payload["error"]["code"] == "validation_error"
    assert world.stored() == []


def test_the_limits_themselves_are_allowed(world: World) -> None:
    body = {**TACOS, "title": "x" * 80, "servings": 50, "eaters": 20, "note": "y" * 200}
    assert send("POST", MEALS, body)[0] == 200
    assert send("POST", MEALS, {"date": "9999-12-31", "title": "Tacos"})[0] == 200


def test_an_error_never_quotes_the_meal(world: World) -> None:
    _, payload = send("POST", MEALS, {**TACOS, "title": "Secret " * 20})
    assert "Secret" not in json.dumps(payload)


# json.dumps sends these escaped, which is how half an emoji arrives from a phone.
@pytest.mark.parametrize("half", ["\ud83c", "\udf2e"])
@pytest.mark.parametrize("field", ["title", "note"])
def test_half_an_emoji_is_stored_as_a_question_mark(world: World, field: str, half: str) -> None:
    status, payload = send("POST", MEALS, {**TACOS, field: f" Tacos {half} "})
    assert (status, payload[field]) == (200, "Tacos ?")
    status, payload = send("PATCH", f"{MEALS}/2026-08-06", {field: f"Chili {half}"})
    assert (status, payload[field]) == (200, "Chili ?")
    assert send("GET", MEALS, query=WEEK) == (200, {"meals": [payload]})


def test_text_is_measured_after_cleaning(world: World) -> None:
    assert send("POST", MEALS, {**TACOS, "title": "x" * 79 + "\ud83c"})[0] == 200
    assert send("POST", MEALS, {**TACOS, "title": "x" * 80 + "\ud83c"})[0] == 422


def test_a_whole_emoji_round_trips(world: World) -> None:
    body = {"title": "Tacos \U0001f32e", "note": "\U0001f468\u200d\U0001f373 cooks"}
    assert send("POST", MEALS, {**TACOS, **body})[0] == 200
    status, payload = send("PATCH", f"{MEALS}/2026-08-06", body)
    assert (status, payload["title"], payload["note"]) == (200, body["title"], body["note"])
    assert send("GET", MEALS, query=WEEK) == (200, {"meals": [payload]})


# --- changing and clearing ---------------------------------------------------


def test_patch_changes_only_what_it_names(world: World) -> None:
    send("POST", MEALS, {**TACOS, "servings": 6, "eaters": 4, "note": "Extra lime"})
    status, payload = send("PATCH", f"{MEALS}/2026-08-06", {"title": "Chili"}, member="mem_sam")
    assert status == 200
    assert payload["title"] == "Chili"
    assert (payload["servings"], payload["note"]) == (6, "Extra lime")
    assert world.stored()[0].updated_by == "mem_sam"


def test_patch_null_clears_an_optional_field(world: World) -> None:
    send(
        "POST",
        MEALS,
        {
            **TACOS,
            "kind": "leftover",
            "servings": 6,
            "eaters": 4,
            "leftoverFrom": "2026-08-05",
            "note": "Extra lime",
        },
    )
    cleared = {"servings": None, "eaters": None, "leftoverFrom": None, "note": None}
    status, payload = send("PATCH", f"{MEALS}/2026-08-06", cleared)
    assert status == 200
    assert payload == {**TACOS, "kind": "leftover", "leftoverPortions": None, **cleared}
    assert send("GET", MEALS, query=WEEK)[1] == {"meals": [payload]}


def test_switching_a_leftover_to_fresh_drops_its_source_day(world: World) -> None:
    send("POST", MEALS, {**TACOS, "kind": "leftover", "leftoverFrom": "2026-08-05"})
    status, payload = send("PATCH", f"{MEALS}/2026-08-06", {"kind": "fresh"})
    assert status == 200
    assert (payload["kind"], payload["leftoverFrom"]) == ("fresh", None)


@pytest.mark.parametrize(
    "body",
    [
        {"title": None},
        {"title": " "},
        {"kind": None},
        {"servings": 51},
        {"date": "2026-08-07"},
        {"leftoverFrom": "2026-08-05"},
        {"kind": "fresh", "leftoverFrom": "2026-08-05"},
        {"kind": "leftover", "leftoverFrom": "2026-08-06"},
    ],
)
def test_a_bad_patch_is_422_and_changes_nothing(world: World, body: dict[str, Any]) -> None:
    send("POST", MEALS, TACOS)
    before = world.stored()
    status, payload = send("PATCH", f"{MEALS}/2026-08-06", body)
    assert status == 422
    assert payload["error"]["code"] == "validation_error"
    assert world.stored() == before


def test_delete_clears_the_day(world: World) -> None:
    send("POST", MEALS, TACOS)
    assert send("DELETE", f"{MEALS}/2026-08-06") == (204, None)
    assert send("GET", MEALS, query=WEEK) == (200, {"meals": []})


@pytest.mark.parametrize(("method", "body"), [("PATCH", {"title": "Chili"}), ("DELETE", None)])
def test_an_empty_day_is_404(world: World, method: str, body: Any) -> None:
    status, payload = send(method, f"{MEALS}/2026-08-06", body)
    assert status == 404
    assert payload["error"]["code"] == "not_found"
    assert send(method, f"{MEALS}/someday", body)[0] == 422
    assert world.stored() == []


# --- reading -----------------------------------------------------------------


def test_a_range_is_inclusive_and_in_date_order(world: World) -> None:
    for day in ("2026-08-09", "2026-08-02", "2026-08-03", "2026-08-10", "2026-08-06"):
        send("POST", MEALS, {**TACOS, "date": day})
    status, payload = send("GET", MEALS, query=WEEK)
    assert status == 200
    assert [m["date"] for m in payload["meals"]] == ["2026-08-03", "2026-08-06", "2026-08-09"]


@pytest.mark.parametrize(
    "query",
    [
        {},
        {"start": "2026-08-03"},
        {"end": "2026-08-09"},
        {"start": "2026-08-09", "end": "2026-08-03"},
        {"start": "2026-08-01", "end": "2026-09-02"},  # 32 days apart
        {"start": "soon", "end": "2026-08-03"},
    ],
)
def test_a_bad_range_is_422(world: World, query: dict[str, str]) -> None:
    status, payload = send("GET", MEALS, query=query)
    assert status == 422
    assert payload["error"]["code"] == "validation_error"


def test_a_single_day_and_31_days_apart_are_allowed(world: World) -> None:
    for end in ("2026-08-01", "2026-09-01"):
        assert send("GET", MEALS, query={"start": "2026-08-01", "end": end})[0] == 200


# --- who may -----------------------------------------------------------------


def test_a_minor_reads_but_does_not_write(world: World) -> None:
    send("POST", MEALS, TACOS)
    before = world.stored()
    assert len(send("GET", MEALS, query=WEEK, member="mem_riley")[1]["meals"]) == 1
    for method, path, body in (
        ("POST", MEALS, {**TACOS, "title": "Chili"}),
        ("PATCH", f"{MEALS}/2026-08-06", {"title": "Chili"}),
        ("PATCH", f"{MEALS}/2026-08-07", {"title": "Chili"}),
        ("DELETE", f"{MEALS}/2026-08-06", None),
    ):
        status, payload = send(method, path, body, member="mem_riley")
        assert (status, payload["error"]["code"]) == (403, "forbidden")
    assert world.stored() == before


ROUTES = [
    ("GET", "", None),
    ("POST", "", TACOS),
    ("POST", "", {}),
    ("PATCH", "/2026-08-06", {"title": "Chili"}),
    ("DELETE", "/2026-08-06", None),
]


@pytest.mark.parametrize(("method", "suffix", "body"), ROUTES)
@pytest.mark.parametrize("member", ["mem_alex", None])
def test_the_demo_is_refused_before_anything_is_read(
    world: World, method: str, suffix: str, body: Any, member: str | None
) -> None:
    def unreachable(*_: Any) -> Member:
        raise AssertionError("the roster was read")

    world.monkeypatch.setattr(type(deps.get_member_repo()), "get", unreachable)
    status, payload = send(
        method, f"/api/meals{suffix}", body, query=WEEK, member=member, claims=None
    )
    assert (status, payload["error"]["code"]) == (403, "forbidden")
    assert world.stored() == [] and world.stored(HOUSEHOLD) == []


@pytest.mark.parametrize(("method", "suffix", "body"), ROUTES)
def test_a_member_and_a_sign_in_are_required(
    world: World, method: str, suffix: str, body: Any
) -> None:
    path = MEALS + suffix
    assert send(method, path, body, query=WEEK, member=None)[0] == 401
    assert send(method, path, body, query=WEEK, member="mem_nobody")[0] == 401
    assert send(method, path, body, query=WEEK, claims=None)[0] == 401


# --- the calendar is untouched -----------------------------------------------


def test_the_agenda_is_unchanged_by_a_stored_meal(world: World) -> None:
    start = datetime(2026, 8, 6, 20, 0, tzinfo=UTC)
    event = make_event("ev_1", start=start, end=start + timedelta(hours=1))
    event.household_id = FAMILY
    deps.get_event_repo().put(event)

    def agenda() -> tuple[int, Any]:
        return send("GET", "/family/api/agenda", query=WEEK)

    before = agenda()
    assert before[0] == 200
    assert any(day["rows"] for day in before[1]["days"])
    assert send("POST", MEALS, {**TACOS, "title": "Chili"})[0] == 200
    assert agenda() == before


# --- the agent, per realm ----------------------------------------------------


def test_the_family_agent_plans_a_meal(world: World) -> None:
    client = world.model([calls("set_meal", date="2026-08-06", title="Tacos"), says("Done.")])
    status, payload = send("POST", "/family/api/agent/turn", {"message": "tacos on thursday"})
    assert status == 200
    assert payload["actions"] == [
        {"tool": "set_meal", "status": "ok", "eventId": None, "detail": "2026-08-06"}
    ]
    (meal,) = world.stored()
    assert (meal.title, meal.updated_by, meal.updated_at) == ("Tacos", "mem_alex", NOW)
    request = client.requests[0]
    assert set(TOOLS) <= {t.name for t in request["tools"]}
    assert "## Meals" in json.dumps(request["system"])


def test_the_demo_agent_is_unchanged(world: World) -> None:
    client = world.model([says("Hi.")])
    status, _ = send("POST", "/api/agent/turn", {"message": "what's for dinner"}, claims=None)
    assert status == 200
    request = client.requests[0]
    assert not set(TOOLS) & {t.name for t in request["tools"]}
    assert request["system"] == build_system(roster(HOUSEHOLD))


def test_the_repository_follows_the_configured_connection(world: World) -> None:
    repo = meals_api.get_meal_repo()
    assert meals_api.get_meal_repo() is repo  # warm invocations reuse it
    if deps.get_settings().backend == "sqlite":
        assert isinstance(repo, SqliteMealRepo) and repo.conn is deps.sqlite_conn()
        repo.conn.close()
        deps.sqlite_conn.cache_clear()
        assert meals_api.get_meal_repo().conn is deps.sqlite_conn()
    else:
        assert isinstance(repo, DynamoMealRepo) and repo.table_name == TEST_TABLE
