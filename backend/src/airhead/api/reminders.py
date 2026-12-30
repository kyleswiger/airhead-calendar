"""Routine push reminders: the `/api/reminders` routes (docs/REMINDERS-CONTRACT.md § HTTP).

These routes keep subscriptions and settings. They never push: the private key belongs to
the reminders function, which a test push is handed to.

The demo is open to the internet, so its refusal is a *route* dependency - FastAPI resolves
those first, before the actor lookup touches the roster.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import date, datetime
from functools import lru_cache
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from fastapi import status as http_status
from pydantic import ConfigDict, Field, StrictBool, StrictInt, StringConstraints, model_validator

from airhead.api import deps
from airhead.api.deps import Actor, Clock, DemoRealm, HouseholdId, Tz
from airhead.api.errors import (
    Conflict,
    Forbidden,
    InvalidRequest,
    NotFound,
    TooManyRequests,
    UpstreamError,
)
from airhead.api.schemas import Wire
from airhead.reminders.launch import LambdaTestPushLauncher, TestPushLauncher
from airhead.reminders.schedule import SettingsError, clean_settings
from airhead.repo.reminders import (
    MAX_SUBSCRIPTIONS,
    DynamoReminderRepo,
    PushSubscription,
    ReminderRepo,
    ReminderSettings,
    SqliteReminderRepo,
)

log = logging.getLogger("airhead.api.reminders")

TEST_PUSHES_PER_DAY = 5
MAX_LABEL = 60

_SUBSCRIPTION_ID = re.compile(r"ps_[0-9a-f]{16}")


# --- wiring ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _build_repo(backend: str, table_name: str) -> ReminderRepo:
    if backend == "sqlite":
        return SqliteReminderRepo(deps.sqlite_conn())
    return DynamoReminderRepo(table_name)


def get_reminder_repo() -> ReminderRepo:
    settings = deps.get_settings()
    return _build_repo(settings.backend, settings.table_name)


@lru_cache(maxsize=1)
def _lambda_launcher(function_name: str) -> TestPushLauncher:
    return LambdaTestPushLauncher(function_name)


def get_test_launcher() -> TestPushLauncher | None:
    function_name = deps.get_settings().reminders_function
    return _lambda_launcher(function_name) if function_name else None


def _enabled_key() -> str | None:
    """The public key when reminders are on, which takes both variables, else None."""
    settings = deps.get_settings()
    return settings.vapid_public_key if settings.reminders_function else None


def _family_only(demo: DemoRealm) -> None:
    if demo:
        raise Forbidden("Reminders are not available on the public demo.")


def _switched_on(_actor: Actor) -> None:
    if _enabled_key() is None:
        raise Conflict("Reminders are not set up yet.")


router = APIRouter(
    prefix="/api/reminders", tags=["reminders"], dependencies=[Depends(_family_only)]
)
SWITCHED_ON = [Depends(_switched_on)]

Repo = Annotated[ReminderRepo, Depends(get_reminder_repo)]


# --- wire models ----------------------------------------------------------------------


class ReminderSettingsOut(Wire):
    enabled: bool
    school_days: list[int]
    school_day_time: str
    other_day_time: str
    no_school_dates: list[date]


class SubscriptionOut(Wire):
    subscription_id: str
    label: str | None
    created_at: datetime


class ReminderConfigOut(Wire):
    enabled: bool
    vapid_public_key: str | None
    settings: ReminderSettingsOut
    can_edit_settings: bool
    subscriptions: list[SubscriptionOut]


class SubscriptionCreated(Wire):
    subscription_id: str


# A browser's own `PushSubscription.toJSON()` also carries `expirationTime`, and may grow
# more. Unknown fields are dropped here instead of refused, unlike the rest of the API.
_LENIENT = ConfigDict(extra="ignore")


class SubscriptionKeysIn(Wire):
    model_config = _LENIENT

    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class SubscriptionIn(Wire):
    model_config = _LENIENT

    endpoint: str = Field(max_length=2048)
    keys: SubscriptionKeysIn
    label: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_LABEL)] | None = (
        None
    )


# Not a bare `date`, which would also take a number or a midnight timestamp.
IsoDate = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]


class ReminderSettingsPatch(Wire):
    enabled: StrictBool | None = None
    school_days: Annotated[list[StrictInt], Field(max_length=7)] | None = None
    school_day_time: str | None = None
    other_day_time: str | None = None
    no_school_dates: list[IsoDate] | None = None

    @model_validator(mode="after")
    def _no_nulls(self) -> ReminderSettingsPatch:
        # Leaving a field out keeps it; null means nothing.
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("null is not a setting")
        return self


def _settings_out(settings: ReminderSettings) -> ReminderSettingsOut:
    return ReminderSettingsOut.model_validate(settings, from_attributes=True)


# --- routes ---------------------------------------------------------------------------


@router.get("/config", response_model=ReminderConfigOut)
def get_config(actor: Actor, household_id: HouseholdId, repo: Repo) -> ReminderConfigOut:
    key = _enabled_key()
    own = repo.list_subscriptions(household_id, member_id=actor.member_id)
    return ReminderConfigOut(
        enabled=key is not None,
        vapid_public_key=key,
        settings=_settings_out(repo.get_settings(household_id)),
        can_edit_settings=actor.is_adult,
        subscriptions=[
            SubscriptionOut(
                subscription_id=s.subscription_id, label=s.label, created_at=s.created_at
            )
            for s in sorted(own, key=lambda s: (s.created_at, s.subscription_id))
        ],
    )


@router.post(
    "/subscriptions",
    response_model=SubscriptionCreated,
    status_code=http_status.HTTP_201_CREATED,
    dependencies=SWITCHED_ON,
)
def subscribe(
    body: SubscriptionIn, actor: Actor, household_id: HouseholdId, repo: Repo, clock: Clock
) -> SubscriptionCreated:
    # Imported here: it loads the `cryptography` package, which no other route needs.
    from airhead.reminders import webpush

    if webpush.endpoint_host(body.endpoint) is None:
        raise InvalidRequest("That push service is not supported.")
    try:
        point = webpush.public_point(webpush.load_public_key(body.keys.p256dh))
        secret = webpush.load_auth_secret(body.keys.auth)
    except ValueError:
        raise InvalidRequest("The device sent keys that cannot be used.") from None

    subscription = PushSubscription(
        household_id=household_id,
        member_id=actor.member_id,
        endpoint=body.endpoint,
        # Re-encoded, so what is stored has one spelling whatever the browser padded.
        p256dh=webpush.b64url_encode(point),
        auth=webpush.b64url_encode(secret),
        created_at=clock(),
        label=body.label or None,
    )
    if not repo.add_subscription(subscription):
        raise InvalidRequest(
            f"Reminders are already on for {MAX_SUBSCRIPTIONS} devices. Turn one off first."
        )
    return SubscriptionCreated(subscription_id=subscription.subscription_id)


def _no_such_device() -> NotFound:
    return NotFound("That device does not have reminders on.")


@router.delete(
    "/subscriptions/{subscription_id}",
    status_code=http_status.HTTP_204_NO_CONTENT,
    dependencies=SWITCHED_ON,
)
def unsubscribe(subscription_id: str, actor: Actor, household_id: HouseholdId, repo: Repo) -> None:
    if not _SUBSCRIPTION_ID.fullmatch(subscription_id) or not repo.delete_subscription(
        household_id, actor.member_id, subscription_id
    ):
        raise _no_such_device()


@router.post(
    "/subscriptions/{subscription_id}/test",
    status_code=http_status.HTTP_202_ACCEPTED,
    dependencies=SWITCHED_ON,
)
def test_push(
    subscription_id: str,
    actor: Actor,
    household_id: HouseholdId,
    repo: Repo,
    launcher: Annotated[TestPushLauncher | None, Depends(get_test_launcher)],
    clock: Clock,
    tz: Tz,
) -> dict[str, Any]:
    if (
        not _SUBSCRIPTION_ID.fullmatch(subscription_id)
        or repo.get_subscription(household_id, actor.member_id, subscription_id) is None
    ):
        raise _no_such_device()
    if launcher is None:
        raise Conflict("Reminders are not set up yet.")
    now = clock()
    if not repo.count_test(
        household_id,
        actor.member_id,
        now.astimezone(ZoneInfo(tz)).date(),
        limit=TEST_PUSHES_PER_DAY,
        at=now,
    ):
        raise TooManyRequests("That is enough test reminders for today. Try again tomorrow.")
    try:
        launcher.launch(member_id=actor.member_id, subscription_id=subscription_id)
    except Exception as exc:
        log.error("reminder_test_not_started", extra={"error_type": type(exc).__name__})
        raise UpstreamError("The test reminder could not be sent. Please try again.") from exc
    return {}


@router.patch("/settings", response_model=ReminderSettingsOut, dependencies=SWITCHED_ON)
def update_settings(
    body: ReminderSettingsPatch,
    actor: Actor,
    household_id: HouseholdId,
    repo: Repo,
    clock: Clock,
) -> ReminderSettingsOut:
    if not actor.is_adult:
        raise Forbidden("Only an adult can change the household's reminder settings.")
    current = repo.get_settings(household_id)
    if not body.model_fields_set:
        return _settings_out(current)
    try:
        changed = clean_settings(replace(current, **_changes(body)))
    except SettingsError as exc:
        raise InvalidRequest(str(exc)) from None
    repo.put_settings(household_id, changed, updated_by=actor.member_id, at=clock())
    return _settings_out(changed)


def _changes(body: ReminderSettingsPatch) -> dict[str, Any]:
    changes = body.model_dump(include=body.model_fields_set)
    if "school_days" in changes:
        changes["school_days"] = tuple(changes["school_days"])
    if "no_school_dates" in changes:
        try:
            changes["no_school_dates"] = tuple(map(date.fromisoformat, changes["no_school_dates"]))
        except ValueError:
            raise SettingsError("A no-school date is not a real date.") from None
    return changes
