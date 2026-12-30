"""`/api/tasks` and the agent route, through the real Lambda entry point.

As in `test_api_feedback.py`, the realm hangs off the API Gateway event, which a
TestClient never builds. The task dependencies are the real ones, on the SQLite backend:
`agent_tasks` is called outside FastAPI's injection, where an override would not reach.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from anthropic.lib.tools import ToolError

from airhead.agent import task_tools
from airhead.api import deps
from airhead.api import tasks as tasks_api
from airhead.api.app import app
from airhead.handler import handler
from airhead.repo.tasks import DynamoTaskRepo, SqliteTaskRepo
from airhead.repo.turns import DynamoTurnRepo, SqliteTurnRepo, TurnRepo
from airhead.tasks.types import MAX_ITEMS_PER_LIST, MAX_LISTS_PER_OWNER
from conftest import TEST_TABLE
from fakes import HOUSEHOLD, RILEY, ROSTER, TZ
from test_agent_runner import FakeClient, FakeMessage, ToolUse, calls, says

FAMILY = "hh_family_test"
NOW = datetime(2026, 8, 4, 20, 15, 30, tzinfo=UTC)
CLAIMS = {"sub": "0f6e-test-sub", "token_use": "access"}
CASEY = replace(RILEY, member_id="mem_casey", display_name="Casey")
TASK_TOOLS = [
    "list_my_tasks",
    "create_task_list",
    "add_task",
    "set_task_done",
    "remove_task",
    "delete_task_list",
]


def clear_caches() -> None:
    for cached in (
        deps.get_settings,
        deps.sqlite_conn,
        deps._repos,
        tasks_api.get_task_repo,
    ):
        cached.cache_clear()


class World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.now = NOW
        monkeypatch.setattr(deps, "_utc_now", lambda: self.now)

    def model(self, *scripts: Any) -> FakeClient:
        client = FakeClient(*scripts)
        self.monkeypatch.setattr(deps, "_anthropic_client", lambda: client)
        return client

    def stored(self, household: str = FAMILY) -> list[Any]:
        return tasks_api.get_task_repo().list_all(household)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    for key, value in {
        "AIRHEAD_HOUSEHOLD_ID": HOUSEHOLD,
        "AIRHEAD_FAMILY_HOUSEHOLD_ID": FAMILY,
        "AIRHEAD_REPO_BACKEND": "sqlite",
        "AIRHEAD_SQLITE_PATH": ":memory:",
        "AIRHEAD_TZ": TZ,
    }.items():
        monkeypatch.setenv(key, value)
    app.dependency_overrides.clear()
    clear_caches()
    members = deps.get_member_repo()
    for member in [*ROSTER, CASEY]:
        members.put(member)
        members.put(replace(member, household_id=FAMILY))
    # Pinned: against the wall clock, a turn from `NOW` is past its 90 days.
    turns = SqliteTurnRepo(deps.sqlite_conn(), clock=lambda: NOW)
    app.dependency_overrides[deps.get_turn_repo] = lambda: turns
    yield World(monkeypatch)
    app.dependency_overrides.clear()
    deps.sqlite_conn().close()
    clear_caches()


def call(
    method: str,
    path: str = "",
    body: Any = None,
    *,
    member: str | None = "mem_alex",
    claims: dict[str, Any] | None = CLAIMS,
    base: str = "/family/api/tasks",
) -> tuple[int, Any]:
    headers = {"content-type": "application/json"}
    if member is not None:
        headers["x-airhead-member"] = member
    context: dict[str, Any] = {
        "http": {
            "method": method,
            "path": base + path,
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
            "rawPath": base + path,
            "rawQueryString": "",
            "headers": headers,
            "requestContext": context,
            "isBase64Encoded": False,
            "body": json.dumps(body) if body is not None else None,
        },
        None,
    )
    raw = response.get("body")
    return response["statusCode"], json.loads(raw) if raw else None


def make(member: str = "mem_alex", **body: Any) -> dict[str, Any]:
    status, made = call("POST", "", {"name": "Morning", **body}, member=member)
    assert status == 201, made
    return made


def listed(member: str) -> list[dict[str, Any]]:
    status, payload = call("GET", member=member)
    assert status == 200
    return payload["lists"]


def every_route(list_id: str, item_id: str) -> list[tuple[str, str, Any]]:
    """Every route that names a list."""
    return [
        ("PATCH", f"/{list_id}", {"name": "Mine now"}),
        ("PATCH", f"/{list_id}", {"adultsCanSee": True}),
        ("DELETE", f"/{list_id}", None),
        ("POST", f"/{list_id}/items", {"title": "Mine now"}),
        ("PATCH", f"/{list_id}/items/{item_id}", {"done": True}),
        ("DELETE", f"/{list_id}/items/{item_id}", None),
    ]


# --- the happy path ----------------------------------------------------------


def test_a_list_from_start_to_finish(world: World) -> None:
    status, made = call(
        "POST",
        "",
        {"name": " Morning ", "period": "morning", "items": ["Brush teeth", "Pack bag"]},
        member="mem_riley",
    )
    assert status == 201
    list_id = made["listId"]
    assert list_id.startswith("tl_") and len(list_id) == 15
    teeth, bag = made["items"]
    assert teeth["itemId"].startswith("ti_") and len(teeth["itemId"]) == 15
    assert made == {
        "listId": list_id,
        "ownerMemberId": "mem_riley",
        "name": "Morning",
        "period": "morning",
        "adultsCanSee": True,
        "canChangeSharing": False,
        "items": [
            {"itemId": teeth["itemId"], "title": "Brush teeth", "done": False},
            {"itemId": bag["itemId"], "title": "Pack bag", "done": False},
        ],
    }

    status, ticked = call(
        "PATCH", f"/{list_id}/items/{teeth['itemId']}", {"done": True}, member="mem_riley"
    )
    assert status == 200
    assert [i["done"] for i in ticked["items"]] == [True, False]
    status, added = call("POST", f"/{list_id}/items", {"title": "Shoes"}, member="mem_riley")
    assert status == 201
    shoes = added["items"][2]
    assert shoes["title"] == "Shoes"
    _, moved = call(
        "PATCH", f"/{list_id}/items/{shoes['itemId']}", {"position": 0}, member="mem_riley"
    )
    assert [i["title"] for i in moved["items"]] == ["Shoes", "Brush teeth", "Pack bag"]
    status, removed = call("DELETE", f"/{list_id}/items/{bag['itemId']}", member="mem_riley")
    assert status == 200
    assert [i["title"] for i in removed["items"]] == ["Shoes", "Brush teeth"]
    _, renamed = call(
        "PATCH", f"/{list_id}", {"name": "Bedtime", "period": "evening"}, member="mem_riley"
    )
    assert (renamed["name"], renamed["period"]) == ("Bedtime", "evening")

    status, payload = call("GET", member="mem_riley")
    assert status == 200
    assert payload == {"today": "2026-08-04", "lists": [renamed]}
    assert call("DELETE", f"/{list_id}", member="mem_riley") == (204, None)
    assert listed("mem_riley") == []
    assert world.stored() == []


def test_the_defaults(world: World) -> None:
    mine = make("mem_alex")
    assert (mine["period"], mine["adultsCanSee"], mine["canChangeSharing"], mine["items"]) == (
        "anytime",
        False,
        True,
        [],
    )


def test_ticks_reset_at_local_midnight(world: World) -> None:
    made = make("mem_riley", items=["Brush teeth"])
    item = f"/{made['listId']}/items/{made['items'][0]['itemId']}"
    call("PATCH", item, {"done": True}, member="mem_riley")
    # 11:59 PM in New York is already tomorrow in UTC.
    world.now = datetime(2026, 8, 5, 3, 59, tzinfo=UTC)
    _, before = call("GET", member="mem_riley")
    world.now = datetime(2026, 8, 5, 4, 0, tzinfo=UTC)
    _, after = call("GET", member="mem_riley")
    assert (before["today"], before["lists"][0]["items"][0]["done"]) == ("2026-08-04", True)
    assert (after["today"], after["lists"][0]["items"][0]["done"]) == ("2026-08-05", False)


# --- who may see what --------------------------------------------------------


def test_adults_see_a_childs_shared_list_and_siblings_do_not(world: World) -> None:
    made = make("mem_riley", items=["Brush teeth"])
    for adult in ("mem_alex", "mem_sam"):
        (seen,) = listed(adult)
        assert seen == {**made, "canChangeSharing": True}
    assert listed("mem_casey") == []


def test_an_adult_hides_a_childs_list_and_the_child_shares_it_again(world: World) -> None:
    made = make("mem_riley")
    path = f"/{made['listId']}"
    status, hidden = call("PATCH", path, {"adultsCanSee": False})
    assert (status, hidden["adultsCanSee"]) == (200, False)
    assert listed("mem_alex") == [] and listed("mem_sam") == []
    # No adult can take the privacy back.
    assert call("PATCH", path, {"adultsCanSee": True})[0] == 404
    (still,) = listed("mem_riley")
    assert (still["adultsCanSee"], still["canChangeSharing"]) == (False, True)

    status, shared = call("PATCH", path, {"adultsCanSee": True}, member="mem_riley")
    assert (status, shared) == (200, made)
    assert shared["canChangeSharing"] is False
    for adult in ("mem_alex", "mem_sam"):
        assert listed(adult) == [{**made, "canChangeSharing": True}]
    # Sharing again was the child's to do; hiding still is not.
    assert call("PATCH", path, {"adultsCanSee": False}, member="mem_riley")[0] == 403
    assert listed("mem_riley") == [made]


def test_a_sibling_cannot_share_a_hidden_list(world: World) -> None:
    made = make("mem_riley")
    path = f"/{made['listId']}"
    call("PATCH", path, {"adultsCanSee": False})
    assert call("PATCH", path, {"adultsCanSee": True}, member="mem_casey")[0] == 404
    assert listed("mem_alex") == []


@pytest.mark.parametrize(
    ("owner", "shared", "outsiders"),
    [
        ("mem_riley", True, ["mem_casey"]),
        ("mem_riley", False, ["mem_casey", "mem_alex", "mem_sam"]),
        ("mem_alex", True, ["mem_riley", "mem_casey"]),
        ("mem_alex", False, ["mem_sam", "mem_riley"]),
    ],
)
def test_no_access_is_a_404_on_every_route(
    world: World, owner: str, shared: bool, outsiders: list[str]
) -> None:
    made = make(owner, name="SECRETNAME", items=["SECRETTITLE"])
    if made["adultsCanSee"] != shared:
        call("PATCH", f"/{made['listId']}", {"adultsCanSee": shared}, member="mem_alex")
    (before,) = world.stored()
    assert before.adults_can_see is shared
    routes = every_route(made["listId"], made["items"][0]["itemId"])
    nowhere = every_route("tl_000000000000", "ti_000000000000")
    for outsider in outsiders:
        assert listed(outsider) == []
        for (method, path, body), (_, missing, _) in zip(routes, nowhere, strict=True):
            status, payload = call(method, path, body, member=outsider)
            assert status == 404, (outsider, method, path)
            # Word for word what a list that does not exist answers.
            assert (status, payload) == call(method, missing, body, member=outsider)
    assert world.stored() == [before]


@pytest.mark.parametrize("index", range(6))
def test_an_adult_may_do_everything_to_a_childs_shared_list(world: World, index: int) -> None:
    made = make("mem_riley", items=["Brush teeth"])
    method, path, body = every_route(made["listId"], made["items"][0]["itemId"])[index]
    status, _ = call(method, path, body, member="mem_sam")
    assert status in (200, 201, 204)


# --- creating for someone and sharing ----------------------------------------


def test_an_adult_makes_a_list_for_a_child(world: World) -> None:
    made = make("mem_alex", ownerMemberId="mem_riley", items=["Brush teeth"])
    assert made["ownerMemberId"] == "mem_riley"
    assert (made["adultsCanSee"], made["canChangeSharing"]) == (True, True)
    assert world.stored()[0].created_by == "mem_alex"
    assert [t["listId"] for t in listed("mem_riley")] == [made["listId"]]


@pytest.mark.parametrize(
    ("member", "body", "status"),
    [
        ("mem_alex", {"ownerMemberId": "mem_sam"}, 403),
        ("mem_riley", {"ownerMemberId": "mem_alex"}, 403),
        ("mem_riley", {"ownerMemberId": "mem_casey"}, 403),
        # A minor learns nothing about which ids exist.
        ("mem_riley", {"ownerMemberId": "mem_nobody"}, 403),
        ("mem_alex", {"ownerMemberId": "mem_nobody"}, 422),
        ("mem_riley", {"adultsCanSee": False}, 403),
        ("mem_alex", {"ownerMemberId": "mem_riley", "adultsCanSee": False}, 422),
    ],
)
def test_lists_that_may_not_be_made(
    world: World, member: str, body: dict[str, Any], status: int
) -> None:
    got, payload = call("POST", "", {"name": "List", **body}, member=member)
    assert got == status, payload
    assert world.stored() == []


@pytest.mark.parametrize("shared", [True, False])
def test_an_adult_chooses_for_their_own_list(world: World, shared: bool) -> None:
    made = make("mem_alex", adultsCanSee=shared)
    assert made["adultsCanSee"] is shared
    status, flipped = call("PATCH", f"/{made['listId']}", {"adultsCanSee": not shared})
    assert (status, flipped["adultsCanSee"]) == (200, not shared)


def test_sharing_changes_the_actor_may_not_make_are_403(world: World) -> None:
    childs = make("mem_riley")
    adults = make("mem_alex", adultsCanSee=True)
    for member, made in (("mem_riley", childs), ("mem_sam", adults)):
        path = f"/{made['listId']}"
        status, _ = call("PATCH", path, {"name": "New", "adultsCanSee": False}, member=member)
        assert status == 403
        # Saying what is already so is not a change; nor was the name above applied.
        status, same = call("PATCH", path, {"adultsCanSee": True}, member=member)
        assert (status, same["name"], same["canChangeSharing"]) == (200, "Morning", False)


# --- refusals ----------------------------------------------------------------


def test_limits_are_409(world: World) -> None:
    full = make("mem_riley", items=["x"] * MAX_ITEMS_PER_LIST)
    status, payload = call("POST", f"/{full['listId']}/items", {"title": "x"}, member="mem_riley")
    assert (status, payload["error"]["code"]) == (409, "limit_reached")
    body = {"name": "x", "items": ["x"] * (MAX_ITEMS_PER_LIST + 1)}
    assert call("POST", "", body, member="mem_riley")[0] == 409
    for _ in range(MAX_LISTS_PER_OWNER - 1):
        make("mem_riley")
    assert call("POST", "", {"name": "x"}, member="mem_riley")[0] == 409
    assert len(world.stored()) == MAX_LISTS_PER_OWNER


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "", {}),
        ("POST", "", {"name": " "}),
        ("POST", "", {"name": "x" * 61}),
        ("POST", "", {"name": "x", "period": "noon"}),
        ("POST", "", {"name": "x", "items": [""]}),
        ("POST", "", {"name": "x", "createdBy": "mem_sam"}),
        ("PATCH", "/{list}", {"name": ""}),
        ("PATCH", "/{list}", {"name": None}),
        ("PATCH", "/{list}", {"adultsCanSee": None}),
        ("PATCH", "/{list}", {"ownerMemberId": "mem_sam"}),
        ("POST", "/{list}/items", {"title": "x" * 121}),
        ("PATCH", "/{list}/items/{item}", {"title": None}),
        ("PATCH", "/{list}/items/{item}", {"done": None}),
        ("PATCH", "/{list}/items/{item}", {"position": "first"}),
    ],
)
def test_bad_bodies_are_422(world: World, method: str, path: str, body: dict[str, Any]) -> None:
    made = make(items=["Brush teeth"])
    before = world.stored()
    path = path.format(list=made["listId"], item=made["items"][0]["itemId"])
    status, payload = call(method, path, body)
    assert (status, payload["error"]["code"]) == (422, "validation_error")
    assert world.stored() == before


def test_an_empty_patch_changes_nothing(world: World) -> None:
    made = make(items=["Brush teeth"])
    item = f"/{made['listId']}/items/{made['items'][0]['itemId']}"
    assert call("PATCH", f"/{made['listId']}", {}) == (200, made)
    assert call("PATCH", item, {}) == (200, made)


@pytest.mark.parametrize("member", [None, "mem_nobody"])
def test_a_missing_or_unknown_member_is_401(world: World, member: str | None) -> None:
    assert call("GET", member=member)[0] == 401


def test_no_verified_claims_is_401(world: World) -> None:
    assert call("GET", claims=None)[0] == 401


# --- the demo ----------------------------------------------------------------


@pytest.mark.parametrize("member", ["mem_alex", "mem_nobody", None])
def test_the_demo_is_refused_on_every_route_before_the_roster_is_read(
    world: World, member: str | None
) -> None:
    made = make()

    class NoRoster:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError("the roster was read")

    app.dependency_overrides[deps.get_member_repo] = NoRoster
    try:
        for method, path, body in [
            ("GET", "", None),
            ("POST", "", {"name": "x"}),
            ("POST", "", {}),
            *every_route(made["listId"], "ti_000000000000"),
        ]:
            status, payload = call(
                method, path, body, member=member, claims=None, base="/api/tasks"
            )
            assert (status, payload["error"]["code"]) == (403, "forbidden")
    finally:
        del app.dependency_overrides[deps.get_member_repo]
    assert len(world.stored()) == 1 and world.stored(HOUSEHOLD) == []


# --- the agent, per realm ----------------------------------------------------


def turn(world: World, client: FakeClient, base: str, member: str, **body: Any) -> Any:
    status, payload = call(
        "POST",
        "/api/agent/turn",
        {"message": "hi", **body},
        member=member,
        claims=CLAIMS if base else None,
        base=base,
    )
    assert status == 200, payload
    return payload


def test_the_family_agent_has_the_tools_and_the_section(world: World) -> None:
    client = world.model(
        [
            FakeMessage(
                [ToolUse("create_task_list", {"name": "Am", "period": "morning", "items": ["x"]})],
                stop_reason="tool_use",
            ),
            says("Ok."),
        ]
    )
    # A client clock from another day must not date anything.
    payload = turn(world, client, "/family", "mem_riley", now="2020-01-01T00:00:00Z")
    (stored,) = world.stored()
    assert (stored.owner_member_id, stored.created_at) == ("mem_riley", NOW)
    assert payload["actions"] == [
        {
            "tool": "create_task_list",
            "status": "ok",
            "eventId": None,
            "detail": stored.list_id,
        }
    ]
    request = client.requests[0]
    # Meal tools may follow, so: present, in order, together.
    names = [t.name for t in request["tools"]]
    first = names.index(TASK_TOOLS[0])
    assert names[first : first + len(TASK_TOOLS)] == TASK_TOOLS
    assert {"type": "text", "text": task_tools.PROMPT} in request["system"]


def test_the_agent_of_an_adult_does_not_see_a_childs_shared_list(world: World) -> None:
    make("mem_riley", name="SECRETNAME", items=["SECRETTITLE"])
    make("mem_alex", name="Mine")
    client = world.model([calls("list_my_tasks"), says("Done.")])
    payload = turn(world, client, "/family", "mem_alex")
    assert payload["actions"] == []
    (turn_out,) = call("GET", "/api/agent/turns", base="/family")[1]["turns"]
    assert turn_out["reply"] == "Done."
    history = json.dumps(
        app.dependency_overrides[deps.get_turn_repo]()
        .latest(FAMILY, payload["conversationId"])
        .history
    )
    assert "Mine" in history and "SECRET" not in history


def test_deleting_a_list_through_the_agent_takes_a_yes(world: World) -> None:
    made = make("mem_riley")
    client = world.model(
        [calls("delete_task_list", list_id=made["listId"]), says("Sure?")], [says("Deleted.")]
    )
    asked = turn(world, client, "/family", "mem_riley")
    pending = asked["pendingConfirmation"]
    assert (pending["tool"], pending["eventId"]) == ("delete_task_list", None)
    assert '"Morning"' in pending["summary"]
    assert len(world.stored()) == 1
    answered = turn(
        world,
        client,
        "/family",
        "mem_riley",
        conversationId=asked["conversationId"],
        confirm={"callId": pending["callId"], "approved": True},
    )
    assert [(a["tool"], a["status"]) for a in answered["actions"]] == [("delete_task_list", "ok")]
    assert world.stored() == []


def test_the_demo_agent_has_neither(world: World) -> None:
    client = world.model([says("Hi.")])
    turn(world, client, "", "mem_alex")
    request = client.requests[0]
    assert not set(TASK_TOOLS) & {t.name for t in request["tools"]}
    assert "task" not in json.dumps(request["system"]).lower()


def test_agent_tasks_is_none_on_the_demo_and_own_only_in_the_family(world: World) -> None:
    from starlette.requests import Request

    demo = Request({"type": "http", "headers": []})
    assert tasks_api.agent_tasks(demo) is None
    event = {"requestContext": {"authorizer": {"jwt": {"claims": CLAIMS}}}}
    family = Request(
        {"type": "http", "headers": [], deps.FAMILY_SCOPE_KEY: True, "aws.event": event}
    )
    service = tasks_api.agent_tasks(family)
    assert service is not None
    assert (service.household_id, service.own_only) == (FAMILY, True)


def test_the_backend_follows_the_settings(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(tasks_api.get_task_repo(), SqliteTaskRepo)
    monkeypatch.setenv("AIRHEAD_REPO_BACKEND", "dynamodb")
    monkeypatch.setenv("AIRHEAD_TABLE", "some-table")
    deps.get_settings.cache_clear()
    tasks_api.get_task_repo.cache_clear()
    repo = tasks_api.get_task_repo()
    assert isinstance(repo, DynamoTaskRepo) and repo.table_name == "some-table"


# --- the turn log: a turn about a list is its member's alone -------------------


@pytest.fixture(params=["sqlite", "dynamo"])
def turn_log(request: pytest.FixtureRequest, world: World) -> TurnRepo:
    """The turn log on each backend, behind the same routes."""
    if request.param == "dynamo":
        resource = request.getfixturevalue("dynamo_resource")
        repo = DynamoTurnRepo(TEST_TABLE, resource=resource, clock=lambda: NOW)
        app.dependency_overrides[deps.get_turn_repo] = lambda: repo
    return app.dependency_overrides[deps.get_turn_repo]()


def log_of(member: str) -> list[dict[str, Any]]:
    status, payload = call("GET", "/api/agent/turns", base="/family", member=member)
    assert status == 200
    return payload["turns"]


def ask_to_delete(world: World, member: str, list_id: str) -> tuple[FakeClient, Any]:
    """A read, a gated delete and a reply that names everything."""
    client = world.model(
        [
            calls("list_my_tasks"),
            calls("delete_task_list", list_id=list_id),
            says("SECRETLIST has SECRETITEM on it. Delete it?"),
        ],
        [says("SECRETLIST stays.")],
        [says("It had SECRETITEM on it.")],
    )
    return client, turn(world, client, "/family", member, message="Delete my SECRETLIST list")


@pytest.mark.parametrize(
    ("owner", "others"),
    [("mem_alex", ("mem_sam", "mem_riley")), ("mem_riley", ("mem_alex", "mem_sam", "mem_casey"))],
)
def test_the_turn_log_shows_a_list_only_to_its_owner(
    world: World, turn_log: TurnRepo, owner: str, others: tuple[str, ...]
) -> None:
    made = make(owner, name="SECRETLIST", items=["SECRETITEM"])
    # Hidden from the adults: by the owner, or for a child by a parent.
    status, _ = call("PATCH", f"/{made['listId']}", {"adultsCanSee": False})
    assert status == 200
    _, asked = ask_to_delete(world, owner, made["listId"])
    assert "SECRETLIST" in asked["pendingConfirmation"]["summary"]

    for other in others:
        assert listed(other) == []
        assert log_of(other) == []
    (own,) = log_of(owner)
    assert own["message"] == "Delete my SECRETLIST list"
    assert own["pendingConfirmation"] == asked["pendingConfirmation"]


def test_a_read_alone_makes_a_turn_personal(world: World, turn_log: TurnRepo) -> None:
    make("mem_alex", name="SECRETLIST")
    client = world.model([calls("list_my_tasks"), says("You have SECRETLIST.")])
    assert turn(world, client, "/family", "mem_alex")["actions"] == []
    assert log_of("mem_sam") == []
    assert [t["reply"] for t in log_of("mem_alex")] == ["You have SECRETLIST."]


class Forgiving:
    """A tool as the SDK's runner calls it: anything it raises is an error result."""

    def __init__(self, tool: Any) -> None:
        self.name, self._tool = tool.name, tool

    def call(self, arguments: Any) -> Any:
        try:
            return self._tool.call(arguments)
        except ValueError as exc:
            raise ToolError(repr(exc)) from exc


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("add_task", {"title": "SECRETITEM"}),  # no list_id: the tool body never runs
        ("create_task_list", {"name": "SECRETLIST", "period": "noon", "items": []}),
        ("add_task", {"list_id": "tl_none", "title": "SECRETITEM"}),
    ],
)
def test_a_task_call_that_failed_is_personal_too(
    world: World, turn_log: TurnRepo, tool: str, args: dict[str, Any]
) -> None:
    client = world.model(
        [FakeMessage([ToolUse(tool, args)], stop_reason="tool_use"), says("SECRET did not work.")]
    )
    start = client.beta.messages.tool_runner
    client.beta.messages.tool_runner = lambda **kw: start(
        **{**kw, "tools": [Forgiving(t) for t in kw["tools"]]}
    )
    turn(world, client, "/family", "mem_alex")
    assert log_of("mem_sam") == []
    assert len(log_of("mem_alex")) == 1


def test_the_rest_of_the_conversation_stays_personal(world: World, turn_log: TurnRepo) -> None:
    """Neither turn below calls a task tool, and both still speak of the list."""
    made = make("mem_alex", name="SECRETLIST", items=["SECRETITEM"], adultsCanSee=False)
    client, asked = ask_to_delete(world, "mem_alex", made["listId"])
    conversation = asked["conversationId"]
    declined = {"callId": asked["pendingConfirmation"]["callId"], "approved": False}
    world.now += timedelta(seconds=1)
    turn(world, client, "/family", "mem_alex", conversationId=conversation, confirm=declined)
    world.now += timedelta(seconds=1)
    turn(world, client, "/family", "mem_alex", conversationId=conversation, message="What was it?")
    assert len(world.stored()) == 1
    assert log_of("mem_sam") == []
    assert len(log_of("mem_alex")) == 3


def test_a_personal_conversation_is_closed_to_everyone_else(
    world: World, turn_log: TurnRepo
) -> None:
    """On a shared screen: no replay into another member's turn, no answering the gate."""
    made = make("mem_alex", name="SECRETLIST", items=["SECRETITEM"], adultsCanSee=False)
    client, asked = ask_to_delete(world, "mem_alex", made["listId"])
    before = len(client.requests)
    confirm = {"callId": asked["pendingConfirmation"]["callId"], "approved": True}
    for body in ({}, {"confirm": confirm}):
        status, payload = call(
            "POST",
            "/api/agent/turn",
            {"message": "go on", "conversationId": asked["conversationId"], **body},
            member="mem_sam",
            base="/family",
        )
        assert status == 404
        assert "SECRET" not in json.dumps(payload)
    assert len(client.requests) == before  # the model was never asked
    assert len(world.stored()) == 1

    # Sam's own conversation starts from nothing.
    sams = world.model([says("Hello.")])
    turn(world, sams, "/family", "mem_sam")
    assert "SECRET" not in json.dumps(sams.requests[0]["messages"], default=str)


def test_a_turn_without_a_task_tool_is_listed_as_before(world: World, turn_log: TurnRepo) -> None:
    make("mem_alex", name="Mine")
    client = world.model([says("Nothing on Thursday.")], [says("Nothing on Friday.")])
    turn(world, client, "/family", "mem_riley", message="thursday?")
    turn(world, client, "/family", "mem_alex", message="friday?")
    for adult in ("mem_alex", "mem_sam"):
        assert {t["message"] for t in log_of(adult)} == {"thursday?", "friday?"}
    assert [t["message"] for t in log_of("mem_riley")] == ["thursday?"]
