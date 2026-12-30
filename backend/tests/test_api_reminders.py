"""`/api/reminders` through the real Lambda entry point, because the realm hangs off the
API Gateway event, which a TestClient never builds."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from airhead.api import deps
from airhead.api import reminders as api
from airhead.api.app import app
from airhead.domain import Member, MemberRole
from airhead.handler import handler
from airhead.reminders.launch import LambdaTestPushLauncher
from airhead.repo.reminders import SqliteReminderRepo, subscription_id_for
from airhead.repo.sqlite import connect
from fakes import HOUSEHOLD, ROSTER, TZ, InMemoryMemberRepo
from test_webpush import AUTH, UA_PUBLIC

FAMILY = "hh_family_test"
NOW = datetime(2026, 9, 2, 2, 30, tzinfo=UTC)  # still the 1st in New York
CLAIMS = {"sub": "0f6e-test-sub", "token_use": "access"}
PARENT, OTHER, TEEN = (
    Member(
        member_id=f"mem_{name.lower()}",
        household_id=FAMILY,
        display_name=name,
        role=role,
        color="#7aa2f7",
    )
    for name, role in (
        ("Parent", MemberRole.ADULT),
        ("Other", MemberRole.ADULT),
        ("Teen", MemberRole.MINOR),
    )
)
ENDPOINT = "https://web.push.apple.com/one"
DEVICE = {"endpoint": ENDPOINT, "keys": {"p256dh": UA_PUBLIC, "auth": AUTH}}
DEFAULTS = {
    "enabled": True,
    "schoolDays": [1, 2, 3, 4, 5],
    "schoolDayTime": "17:00",
    "otherDayTime": "10:00",
    "noSchoolDates": [],
}


class FakeLambda:
    def __init__(self) -> None:
        self.invoked: list[dict[str, Any]] = []
        self.error: Exception | None = None

    def invoke(self, **kw: Any) -> None:
        if self.error:
            raise self.error
        self.invoked.append(kw)


@dataclass
class World:
    repo: SqliteReminderRepo
    monkeypatch: pytest.MonkeyPatch
    aws: FakeLambda = field(default_factory=FakeLambda)
    now: datetime = NOW

    def configure(self, **env: str) -> None:
        for key, value in env.items():
            self.monkeypatch.setenv(key, value)
        deps.get_settings.cache_clear()

    def subscribe(self, member: str = "mem_parent", **changes: Any) -> str:
        status, body = call(
            "POST", "/family/api/reminders/subscriptions", {**DEVICE, **changes}, member=member
        )
        assert status == 201, body
        return body["subscriptionId"]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setenv("AIRHEAD_HOUSEHOLD_ID", HOUSEHOLD)
    monkeypatch.setenv("AIRHEAD_FAMILY_HOUSEHOLD_ID", FAMILY)
    monkeypatch.setenv("AIRHEAD_VAPID_PUBLIC_KEY", UA_PUBLIC)
    monkeypatch.setenv("AIRHEAD_REMINDERS_FUNCTION", "reminders-test")
    deps.get_settings.cache_clear()
    conn = connect(":memory:")
    world = World(SqliteReminderRepo(conn), monkeypatch)
    members = InMemoryMemberRepo([*ROSTER, PARENT, OTHER, TEEN])
    app.dependency_overrides.clear()
    app.dependency_overrides.update(
        {
            deps.get_member_repo: lambda: members,
            deps.get_clock: lambda: lambda: world.now,
            deps.get_tz: lambda: TZ,
            api.get_reminder_repo: lambda: world.repo,
            api.get_test_launcher: lambda: LambdaTestPushLauncher(
                "reminders-test", client=world.aws
            ),
        }
    )
    yield world
    app.dependency_overrides.clear()
    deps.get_settings.cache_clear()
    conn.close()


def call(
    method: str,
    path: str,
    body: Any = None,
    *,
    member: str | None = "mem_parent",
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
            "rawQueryString": "",
            "headers": headers,
            "requestContext": context,
            "isBase64Encoded": False,
            "body": None if body is None else json.dumps(body),
        },
        None,
    )
    return response["statusCode"], json.loads(response["body"]) if response["body"] else None


SOME_ID = subscription_id_for(ENDPOINT)
WRITES = [
    ("POST", "/api/reminders/subscriptions", DEVICE),
    ("DELETE", f"/api/reminders/subscriptions/{SOME_ID}", None),
    ("POST", f"/api/reminders/subscriptions/{SOME_ID}/test", None),
    ("PATCH", "/api/reminders/settings", {"enabled": False}),
]
ROUTES = [("GET", "/api/reminders/config", None), *WRITES]


# --- who may, and when -------------------------------------------------------


@pytest.mark.parametrize("member", ["mem_alex", "mem_parent", None])
@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_the_demo_is_refused_and_stores_nothing(
    world: World, method: str, path: str, body: Any, member: str | None
) -> None:
    status, payload = call(method, path, body, member=member, claims=None)
    assert (status, payload["error"]["code"]) == (403, "forbidden")
    assert world.repo.list_subscriptions(HOUSEHOLD) == []
    assert world.repo.list_subscriptions(FAMILY) == []
    assert world.aws.invoked == []


@pytest.mark.parametrize("unset", ["AIRHEAD_VAPID_PUBLIC_KEY", "AIRHEAD_REMINDERS_FUNCTION"])
def test_off_until_both_variables_are_set(world: World, unset: str) -> None:
    world.configure(**{unset: ""})
    status, config = call("GET", "/family/api/reminders/config")
    assert status == 200
    assert (config["enabled"], config["vapidPublicKey"]) == (False, None)
    for method, path, body in WRITES:
        status, payload = call(method, f"/family{path}", body)
        assert (status, payload["error"]["code"]) == (409, "conflict")
    assert world.repo.list_subscriptions(FAMILY) == []
    assert world.repo.get_settings(FAMILY).enabled is True


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_a_signed_in_household_and_a_known_member_are_needed(
    world: World, method: str, path: str, body: Any
) -> None:
    assert call(method, f"/family{path}", body, claims=None)[0] == 401
    assert call(method, f"/family{path}", body, member=None)[0] == 401
    assert call(method, f"/family{path}", body, member="mem_alex")[0] == 401


# --- config ------------------------------------------------------------------


def test_config(world: World) -> None:
    status, config = call("GET", "/family/api/reminders/config")
    assert status == 200
    assert config == {
        "enabled": True,
        "vapidPublicKey": UA_PUBLIC,
        "settings": DEFAULTS,
        "canEditSettings": True,
        "subscriptions": [],
    }


def test_config_lists_only_the_actors_own_devices(world: World) -> None:
    first = world.subscribe(label="  Parent's phone ")
    world.now += timedelta(minutes=1)
    second = world.subscribe(endpoint=f"{ENDPOINT}-2")
    world.subscribe("mem_other", endpoint=f"{ENDPOINT}-3")
    _, config = call("GET", "/family/api/reminders/config")
    assert config["subscriptions"] == [
        {
            "subscriptionId": first,
            "label": "Parent's phone",
            "createdAt": "2026-09-02T02:30:00Z",
        },
        {"subscriptionId": second, "label": None, "createdAt": "2026-09-02T02:31:00Z"},
    ]
    _, config = call("GET", "/family/api/reminders/config", member="mem_teen")
    assert (config["subscriptions"], config["canEditSettings"]) == ([], False)


# --- subscribing -------------------------------------------------------------


def test_subscribing(world: World) -> None:
    subscription_id = world.subscribe("mem_teen", label="Tablet")
    assert subscription_id == SOME_ID
    (stored,) = world.repo.list_subscriptions(FAMILY)
    assert (stored.member_id, stored.endpoint, stored.label) == ("mem_teen", ENDPOINT, "Tablet")
    assert (stored.p256dh, stored.auth, stored.created_at) == (UA_PUBLIC, AUTH, NOW)


def test_a_browsers_own_json_is_accepted(world: World) -> None:
    keys = {"p256dh": UA_PUBLIC + "=", "auth": AUTH + "=="}
    world.subscribe(expirationTime=None, keys=keys, label=None)
    (stored,) = world.repo.list_subscriptions(FAMILY)
    assert (stored.p256dh, stored.auth, stored.label) == (UA_PUBLIC, AUTH, None)


def test_subscribing_again_replaces(world: World) -> None:
    assert world.subscribe(label="old") == world.subscribe(label="new")
    (stored,) = world.repo.list_subscriptions(FAMILY)
    assert stored.label == "new"


def test_the_eleventh_device_is_refused(world: World) -> None:
    for n in range(10):
        world.subscribe(endpoint=f"{ENDPOINT}-{n}")
    body = {**DEVICE, "endpoint": f"{ENDPOINT}-10"}
    status, payload = call("POST", "/family/api/reminders/subscriptions", body)
    assert (status, payload["error"]["code"]) == (422, "validation_error")
    assert "10 devices" in payload["error"]["message"]
    world.subscribe(endpoint=f"{ENDPOINT}-3")


@pytest.mark.parametrize(
    "changes",
    [
        {"endpoint": "https://example.com/x"},
        {"endpoint": "http://web.push.apple.com/x"},
        {"endpoint": "https://web.push.apple.com:8443/x"},
        {"endpoint": "https://web.push.apple.com@169.254.169.254/x"},
        {"endpoint": f"{ENDPOINT}{'x' * 2048}"},
        {"endpoint": None},
        {"keys": {"p256dh": UA_PUBLIC[:-2], "auth": AUTH}},
        {"keys": {"p256dh": "A" + UA_PUBLIC[1:], "auth": AUTH}},
        {"keys": {"p256dh": "B" + "A" * 86, "auth": AUTH}},
        {"keys": {"p256dh": UA_PUBLIC, "auth": AUTH[:-2]}},
        {"keys": {"p256dh": UA_PUBLIC, "auth": "!" * 22}},
        {"keys": {"p256dh": UA_PUBLIC}},
        {"keys": None},
        {"label": "x" * 61},
    ],
)
def test_a_bad_subscription_is_422(world: World, changes: dict[str, Any]) -> None:
    status, payload = call("POST", "/family/api/reminders/subscriptions", {**DEVICE, **changes})
    assert (status, payload["error"]["code"]) == (422, "validation_error")
    assert "example.com" not in json.dumps(payload)
    assert world.repo.list_subscriptions(FAMILY) == []


def test_unsubscribing(world: World) -> None:
    path = f"/family/api/reminders/subscriptions/{world.subscribe()}"
    assert call("DELETE", path, member="mem_other")[0] == 404
    assert call("DELETE", path) == (204, None)
    assert call("DELETE", path)[0] == 404
    assert call("DELETE", "/family/api/reminders/subscriptions/nonsense")[0] == 404


# --- the test push -----------------------------------------------------------


def test_a_test_push_is_handed_to_the_reminders_function(world: World) -> None:
    subscription_id = world.subscribe()
    path = f"/family/api/reminders/subscriptions/{subscription_id}/test"
    assert call("POST", path) == (202, {})
    (invoked,) = world.aws.invoked
    assert (invoked["FunctionName"], invoked["InvocationType"]) == ("reminders-test", "Event")
    assert json.loads(invoked["Payload"]) == {
        "test": {"memberId": "mem_parent", "subscriptionId": subscription_id}
    }


def test_another_members_device_cannot_be_tested(world: World) -> None:
    path = f"/family/api/reminders/subscriptions/{world.subscribe()}/test"
    assert call("POST", path, member="mem_other")[0] == 404
    assert call("POST", "/family/api/reminders/subscriptions/nonsense/test")[0] == 404
    assert world.aws.invoked == []


def test_five_tests_per_local_day(world: World) -> None:
    path = f"/family/api/reminders/subscriptions/{world.subscribe()}/test"
    assert [call("POST", path)[0] for _ in range(6)] == [202] * 5 + [429]
    world.now = datetime(2026, 9, 2, 3, 59, tzinfo=UTC)  # 23:59 in New York
    status, payload = call("POST", path)
    assert (status, payload["error"]["code"]) == (429, "rate_limited")
    world.now = datetime(2026, 9, 2, 4, 0, tzinfo=UTC)
    assert call("POST", path)[0] == 202
    assert len(world.aws.invoked) == 6


def test_a_test_that_cannot_start_is_502(world: World) -> None:
    path = f"/family/api/reminders/subscriptions/{world.subscribe()}/test"
    world.aws.error = RuntimeError("throttled")
    status, payload = call("POST", path)
    assert (status, payload["error"]["code"]) == (502, "upstream_error")


# --- settings ----------------------------------------------------------------


def test_patching_any_subset(world: World) -> None:
    path = "/family/api/reminders/settings"
    assert call("PATCH", path, {}) == (200, DEFAULTS)
    expected = dict(DEFAULTS)
    for change, stored in [
        ({"enabled": False}, None),
        ({"schoolDays": [5, 1]}, {"schoolDays": [1, 5]}),
        ({"schoolDayTime": "16:15", "otherDayTime": "08:00"}, None),
        (
            {"noSchoolDates": ["2026-11-26", "2026-09-07", "2026-09-07"]},
            {"noSchoolDates": ["2026-09-07", "2026-11-26"]},
        ),
    ]:
        expected |= stored or change
        assert call("PATCH", path, change) == (200, expected)
    _, config = call("GET", "/family/api/reminders/config", member="mem_teen")
    assert config["settings"] == expected
    assert world.repo.get_settings(FAMILY).no_school_dates[0] == date(2026, 9, 7)


def test_a_minor_may_not_change_the_settings(world: World) -> None:
    status, _ = call(
        "PATCH", "/family/api/reminders/settings", {"enabled": False}, member="mem_teen"
    )
    assert status == 403
    assert world.repo.get_settings(FAMILY).enabled is True


@pytest.mark.parametrize(
    "body",
    [
        {"enabled": None},
        {"enabled": "yes"},
        {"schoolDays": [0]},
        {"schoolDays": [8]},
        {"schoolDays": ["1"]},
        {"schoolDays": None},
        {"schoolDayTime": "17:10"},
        {"schoolDayTime": "05:45"},
        {"otherDayTime": "21:00"},
        {"otherDayTime": 10},
        {"noSchoolDates": ["2026-02-30"]},
        {"noSchoolDates": ["2026-09-07T00:00:00"]},
        {"noSchoolDates": [20260907]},
        {"noSchoolDates": [(date(2026, 1, 1) + timedelta(days=n)).isoformat() for n in range(121)]},
        {"quietHours": True},
    ],
)
def test_bad_settings_are_422(world: World, body: dict[str, Any]) -> None:
    status, payload = call("PATCH", "/family/api/reminders/settings", body)
    assert (status, payload["error"]["code"]) == (422, "validation_error")
    _, config = call("GET", "/family/api/reminders/config")
    assert config["settings"] == DEFAULTS


# --- wiring ------------------------------------------------------------------


def test_the_sqlite_backend_shares_the_process_connection(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AIRHEAD_REPO_BACKEND", "sqlite")
    for cached in (deps.get_settings, deps.sqlite_conn, api._build_repo):
        cached.cache_clear()
    try:
        repo = api.get_reminder_repo()
        assert isinstance(repo, SqliteReminderRepo)
        assert repo.conn is deps.sqlite_conn()
        assert api.get_reminder_repo() is repo
    finally:
        deps.sqlite_conn().close()
        for cached in (deps.sqlite_conn, api._build_repo):
            cached.cache_clear()


def test_the_launcher_needs_a_function_name(world: World) -> None:
    assert isinstance(api.get_test_launcher(), LambdaTestPushLauncher)
    world.configure(AIRHEAD_REMINDERS_FUNCTION="")
    assert api.get_test_launcher() is None
