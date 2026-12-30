"""The reminders Lambda's entry point, in the environment Terraform sets."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives.asymmetric import ec

from airhead.api import deps
from airhead.api import reminders as api
from airhead.reminders import webpush, worker
from airhead.repo.dynamo import DynamoMemberRepo, DynamoRoutineRepo
from airhead.repo.reminders import DynamoReminderRepo
from conftest import TEST_TABLE
from test_reminders_service import ALEX, HOUSEHOLD, NAME, TZ, at, counts, device, member, routine

PARAMETER = "/airhead/reminders/vapid-private-key"
KEY = ec.generate_private_key(ec.SECP256R1())
PRIVATE = webpush.b64url_encode(KEY.private_numbers().private_value.to_bytes(32))
PUBLIC = webpush.b64url_encode(webpush.public_point(KEY))


@dataclass
class FakeSsm:
    value: str | None = PRIVATE
    code: str = "ParameterNotFound"
    asked: list[dict[str, Any]] = field(default_factory=list)

    def get_parameter(self, **kw: Any) -> dict[str, Any]:
        self.asked.append(kw)
        if self.value is None:
            raise ClientError({"Error": {"Code": self.code}}, "GetParameter")
        return {"Parameter": {"Value": self.value}}


@dataclass
class World:
    repo: DynamoReminderRepo
    ssm: FakeSsm
    pushed: list[str]
    monkeypatch: pytest.MonkeyPatch

    def run(self, event: Any = None, *, left: float = 60) -> dict[str, int]:
        context = SimpleNamespace(get_remaining_time_in_millis=lambda: left * 1000)
        return worker.handler(event or {"source": "aws.events", "detail": {}}, context)


def forget() -> None:
    deps.get_settings.cache_clear()
    deps._repos.cache_clear()
    api._build_repo.cache_clear()
    worker._load_private_key.cache_clear()


@pytest.fixture
def world(dynamo_resource: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    for name, value in {
        "AIRHEAD_TABLE": TEST_TABLE,
        "AIRHEAD_TZ": TZ,
        "AIRHEAD_FAMILY_HOUSEHOLD_ID": HOUSEHOLD,
        "AIRHEAD_VAPID_PUBLIC_KEY": PUBLIC,
        "AIRHEAD_VAPID_PRIVATE_KEY_PARAM": PARAMETER,
        "AIRHEAD_VAPID_SUBJECT": "https://calendar.example.com",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AIRHEAD_REPO_BACKEND", raising=False)
    ssm, pushed = FakeSsm(), []

    def fake_open(request: Any, timeout: float) -> int:
        pushed.append(request.full_url)
        return 201

    # Keyword defaults are bound when the class is made, so the seam is the class itself.
    real = webpush.WebPushSender
    monkeypatch.setattr(
        worker, "WebPushSender", lambda key, **kw: real(key, open_request=fake_open, **kw)
    )
    monkeypatch.setattr(worker, "_ssm_client", lambda: ssm)
    monkeypatch.setattr(deps, "_utc_now", lambda: at("17:00"))
    forget()

    DynamoMemberRepo(TEST_TABLE, resource=dynamo_resource).put(member(ALEX))
    DynamoRoutineRepo(TEST_TABLE, resource=dynamo_resource).put(routine())
    repo = DynamoReminderRepo(TEST_TABLE, resource=dynamo_resource)
    repo.add_subscription(DEVICE)
    yield World(repo, ssm, pushed, monkeypatch)
    forget()


point = webpush.b64url_encode(webpush.public_point(ec.generate_private_key(ec.SECP256R1())))
DEVICE = type(device(ALEX))(
    household_id=HOUSEHOLD,
    member_id=ALEX,
    endpoint="https://web.push.apple.com/private-1",
    p256dh=point,
    auth=webpush.b64url_encode(bytes(16)),
    created_at=datetime(2026, 9, 1, tzinfo=UTC),
)


def test_a_scheduled_run(world: World) -> None:
    assert world.run() == counts(due=1, sent=1)
    assert world.pushed == [DEVICE.endpoint]
    assert world.run() == counts(due=1, skipped=1)
    # Once per cold start, decrypted.
    assert world.ssm.asked == [{"Name": PARAMETER, "WithDecryption": True}]


def test_a_run_without_time_starts_nothing(world: World) -> None:
    assert world.run(left=20) == counts(due=1, skipped=1)
    assert world.pushed == []


def test_a_test_push(world: World) -> None:
    event = {"test": {"memberId": ALEX, "subscriptionId": DEVICE.subscription_id}}
    assert world.run(event) == counts(sent=1)
    assert world.pushed == [DEVICE.endpoint]
    assert world.repo.list_markers(HOUSEHOLD) == set()


@pytest.mark.parametrize(
    "name",
    [
        "AIRHEAD_FAMILY_HOUSEHOLD_ID",
        "AIRHEAD_VAPID_PUBLIC_KEY",
        "AIRHEAD_VAPID_PRIVATE_KEY_PARAM",
        "AIRHEAD_VAPID_SUBJECT",
    ],
)
def test_off_until_everything_is_set(
    world: World, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="airhead")
    world.monkeypatch.setenv(name, "")  # as Terraform leaves an empty variable
    assert world.run() == counts()
    assert world.pushed == [] and world.ssm.asked == []
    assert [r.message for r in caplog.records if r.name.startswith("airhead")] == ["reminders_off"]


def test_off_until_the_parameter_is_created(world: World) -> None:
    world.ssm.value = None
    assert world.run() == counts()
    world.ssm.value = PRIVATE  # no cold start needed
    assert world.run() == counts(due=1, sent=1)


def test_another_ssm_error_fails_the_run(world: World) -> None:
    world.ssm.value, world.ssm.code = None, "AccessDeniedException"
    with pytest.raises(ClientError):
        world.run()


def test_a_key_pair_that_does_not_match_uses_up_no_marker(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.monkeypatch.setenv("AIRHEAD_VAPID_PUBLIC_KEY", point)
    deps.get_settings.cache_clear()
    assert world.run() == counts()
    assert "reminders_key_mismatch" in caplog.messages
    assert world.repo.list_markers(HOUSEHOLD) == set()


def test_logs_carry_counts_and_nothing_private(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="airhead")
    world.run()
    (record,) = [r for r in caplog.records if r.name == "airhead.reminders.worker"]
    assert (record.message, record.due, record.sent) == ("reminders_run", 1, 1)
    logged = " ".join(str(vars(r)) for r in caplog.records if r.name.startswith("airhead"))
    for private in (NAME, "private-1", PRIVATE, PUBLIC, point):
        assert private not in logged
