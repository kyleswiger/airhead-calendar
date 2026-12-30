"""The reminder job and the test push, with everything they touch passed in
(docs/REMINDERS-CONTRACT.md § The job).

Log lines carry ids, counts, statuses and hosts. Never a routine's name, a key, or the path
of an endpoint: whoever holds that address can push to the phone behind it.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from airhead.domain import Member, Routine
from airhead.reminders.schedule import may_remind
from airhead.reminders.webpush import Delivery, Outcome, Sender, endpoint_host
from airhead.repo.base import MemberRepo, RepoError, RoutineRepo
from airhead.repo.reminders import PushSubscription, ReminderRepo
from airhead.routines.service import visible_to

log = logging.getLogger("airhead.reminders")

TITLE = "Airhead"
URL = "/?tab=routines"
TEST_BODY = "Reminders are on for this device."
TEST_TAG = "reminders-test"

# Sends wait on somebody else's server for up to 10 s each. One hanging device must not
# keep the others waiting, or the job would be killed between a marker and its push.
_PARALLEL_SENDS = 10
# Three full rounds of timeouts. A routine that is not started keeps no marker, so the
# next run takes it.
MIN_ROUTINE_SECONDS = 35.0


@dataclass(slots=True)
class Counts:
    due: int = 0  # routines due today or earlier
    skipped: int = 0  # of those, not reminded in this run: done before, or nobody to tell
    errors: int = 0  # of those, not reminded because the marker could not be written
    # Devices, not routines:
    sent: int = 0
    failed: int = 0
    dropped: int = 0  # the push service no longer knows the device; its row was deleted

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


def run_reminders(
    household_id: str,
    *,
    repo: ReminderRepo,
    routines: RoutineRepo,
    members: MemberRepo,
    sender: Sender,
    clock: Callable[[], datetime],
    tz: str,
    time_left: Callable[[], float] = lambda: math.inf,
) -> Counts:
    now = clock()
    local = now.astimezone(ZoneInfo(tz))
    counts = Counts()
    if not may_remind(repo.get_settings(household_id), local):
        return counts

    today = local.date()
    due = [
        r
        for r in routines.list(household_id)
        if not r.is_deleted and not r.paused and r.due_on is not None and r.due_on <= today
    ]
    counts.due = len(due)
    if not due:
        return counts

    markers = repo.list_markers(household_id)
    roster = {m.member_id: m for m in members.list(household_id)}
    devices = repo.list_subscriptions(household_id)
    for routine in due:
        assert routine.due_on is not None  # filtered above
        if (routine.routine_id, routine.due_on) in markers:
            counts.skipped += 1
            continue
        recipients = _recipients(routine, roster)
        targets = [d for d in devices if d.member_id in recipients and endpoint_host(d.endpoint)]
        if not targets or time_left() < MIN_ROUTINE_SECONDS:
            counts.skipped += 1
            continue
        # The marker comes first: a crash after it loses this reminder, and one before it
        # would send twice. So no marker, for whatever reason, means no push.
        try:
            claimed = repo.claim_reminder(household_id, routine.routine_id, routine.due_on, at=now)
        except RepoError as exc:
            counts.errors += 1
            log.error(
                "reminder_not_claimed",
                extra={"routine_id": routine.routine_id, "error_type": type(exc).__name__},
            )
            continue
        if not claimed:
            counts.skipped += 1
            continue
        payload = {
            "title": TITLE,
            "body": routine.name,
            "tag": f"routine-{routine.routine_id}",
            "url": URL,
        }
        gone = _deliver(targets, payload, repo=repo, sender=sender, at=now, counts=counts)
        devices = [d for d in devices if d.subscription_id not in gone]
    return counts


def send_test(
    household_id: str,
    member_id: str,
    subscription_id: str,
    *,
    repo: ReminderRepo,
    sender: Sender,
    clock: Callable[[], datetime],
) -> Counts:
    """Push the fixed test message to one device. Leaves no marker."""
    counts = Counts()
    device = repo.get_subscription(household_id, member_id, subscription_id)
    if device is not None:  # Turned off since the request that asked for this.
        payload = {"title": TITLE, "body": TEST_BODY, "tag": TEST_TAG, "url": URL}
        _deliver([device], payload, repo=repo, sender=sender, at=clock(), counts=counts)
    return counts


def _recipients(routine: Routine, roster: dict[str, Member]) -> set[str]:
    named = {routine.owner_member_id, *routine.involves}
    return {m for m in named if m in roster and visible_to(roster[m], routine)}


def _deliver(
    targets: Iterable[PushSubscription],
    payload: dict[str, str],
    *,
    repo: ReminderRepo,
    sender: Sender,
    at: datetime,
    counts: Counts,
) -> set[str]:
    """Send to every device at once and keep the books. Returns the ids that are gone."""
    # Two members can share a tablet. It is one device, so it buzzes once.
    by_device: defaultdict[str, list[PushSubscription]] = defaultdict(list)
    for target in targets:
        by_device[target.subscription_id].append(target)

    def send(rows: list[PushSubscription]) -> Delivery:
        try:
            return sender.send(rows[0], payload)
        except Exception as exc:
            return Delivery(Outcome.FAILED, error_type=type(exc).__name__)

    with ThreadPoolExecutor(max_workers=_PARALLEL_SENDS) as pool:
        deliveries = list(pool.map(send, by_device.values()))

    gone: set[str] = set()
    for (subscription_id, rows), delivery in zip(by_device.items(), deliveries, strict=True):
        if delivery.outcome is Outcome.SENT:
            counts.sent += 1
        elif delivery.outcome is Outcome.GONE:
            counts.dropped += 1
            gone.add(subscription_id)
        else:
            counts.failed += 1
            log.warning(
                "reminder_push_failed",
                extra={
                    "subscription_id": subscription_id,
                    "host": endpoint_host(rows[0].endpoint),
                    "status": delivery.status,
                    "error_type": delivery.error_type,
                },
            )
        for row in rows:
            _record(row, delivery, repo=repo, at=at)
    return gone


def _record(row: PushSubscription, delivery: Delivery, *, repo: ReminderRepo, at: datetime) -> None:
    try:
        if delivery.outcome is Outcome.GONE:
            repo.delete_subscription(row.household_id, row.member_id, row.subscription_id)
        else:
            repo.record_delivery(row, ok=delivery.outcome is Outcome.SENT, at=at)
    except RepoError as exc:  # The push itself is done; the next routine still matters.
        log.warning(
            "reminder_delivery_not_recorded",
            extra={"subscription_id": row.subscription_id, "error_type": type(exc).__name__},
        )
