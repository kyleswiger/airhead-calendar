"""The reminders Lambda (docs/REMINDERS-CONTRACT.md § The job).

Runs every 15 minutes, and once for each test push the api function asks for. It is the
only function that reads the VAPID private key.
"""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from airhead.reminders.service import Counts, run_reminders, send_test
from airhead.reminders.webpush import (
    WebPushSender,
    b64url_encode,
    load_private_key,
    public_point,
)

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey

log = logging.getLogger("airhead.reminders.worker")


def handler(event: Any, context: Any) -> dict[str, int]:
    # Lambda leaves the root logger at WARNING, which would drop the run's summary line.
    level = os.environ.get("AIRHEAD_LOG_LEVEL", "INFO").upper()
    logging.getLogger("airhead").setLevel(
        level if level in logging.getLevelNamesMapping() else logging.INFO
    )

    # Imported here: `deps` brings FastAPI along, and the job itself has no use for it.
    from airhead.api import deps
    from airhead.api.reminders import get_reminder_repo

    settings = deps.get_settings()
    subject = os.environ.get("AIRHEAD_VAPID_SUBJECT")
    parameter = os.environ.get("AIRHEAD_VAPID_PRIVATE_KEY_PARAM")
    missing = [
        name
        for name, value in {
            "AIRHEAD_FAMILY_HOUSEHOLD_ID": settings.family_household_id,
            "AIRHEAD_VAPID_PUBLIC_KEY": settings.vapid_public_key,
            "AIRHEAD_VAPID_PRIVATE_KEY_PARAM": parameter,
            "AIRHEAD_VAPID_SUBJECT": subject,
        }.items()
        if not value
    ]
    key = None if missing else _private_key(parameter)
    if key is None:
        log.info("reminders_off", extra={"missing": missing or ["private key parameter"]})
        return Counts().as_dict()
    if b64url_encode(public_point(key)) != settings.vapid_public_key.rstrip("="):
        # Every push would be refused, and each one would already have used up its marker.
        log.error("reminders_key_mismatch")
        return Counts().as_dict()

    repo = get_reminder_repo()
    clock = deps.get_clock()
    sender = WebPushSender(key, subject=subject, clock=clock)
    test = event.get("test") if isinstance(event, dict) else None
    if test is not None:
        counts = send_test(
            settings.family_household_id,
            test["memberId"],
            test["subscriptionId"],
            repo=repo,
            sender=sender,
            clock=clock,
        )
    else:
        counts = run_reminders(
            settings.family_household_id,
            repo=repo,
            routines=deps.get_routine_repo(),
            members=deps.get_member_repo(),
            sender=sender,
            clock=clock,
            tz=settings.tz,
            time_left=_deadline(context),
        )
    log.info("reminders_test" if test is not None else "reminders_run", extra=counts.as_dict())
    return counts.as_dict()


def _deadline(context: Any) -> Callable[[], float]:
    if context is None:
        return lambda: math.inf
    return lambda: context.get_remaining_time_in_millis() / 1000


def _ssm_client() -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "ssm",
        config=Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 3}),
    )


def _private_key(parameter: str) -> EllipticCurvePrivateKey | None:
    """The key, or None while nobody has created the parameter yet."""
    from botocore.exceptions import ClientError

    try:
        return _load_private_key(parameter)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ParameterNotFound":
            return None
        raise


# Once per cold start. A failure is not cached, so a parameter created later is found.
@lru_cache(maxsize=1)
def _load_private_key(parameter: str) -> EllipticCurvePrivateKey:
    response = _ssm_client().get_parameter(Name=parameter, WithDecryption=True)
    return load_private_key(response["Parameter"]["Value"])
