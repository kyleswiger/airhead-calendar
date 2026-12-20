"""The agent's daily spend cap, enforced before any Bedrock call.

The public demo runs agent turns for anyone who opens the page; API Gateway's stage
throttle bounds the *rate* but not the *total*, and every turn is billed tokens. So each
household gets a number of agent turns (requests, not model calls) per local day
(`deps.get_turn_budget`), counted
from attempt rows in the turn repo - attempts, not stored turns, because a turn that
times out mid-loop has spent its tokens without ever being stored.

The check and the write are not atomic: concurrent requests can overshoot the cap by at
most the agent Lambda's reserved concurrency (3), which is noise next to the cap itself.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from airhead.api.errors import TooManyRequests
from airhead.repo.turns import TurnRepo

log = logging.getLogger("airhead.api.budget")

DEMO_EXHAUSTED = (
    "The demo assistant has used up today's conversations. "
    "The calendar still works - try the assistant again tomorrow."
)
FAMILY_EXHAUSTED = (
    "The assistant has reached today's limit. The calendar still works - "
    "the assistant will be back after midnight."
)


def day_start(now: datetime, tz: str) -> datetime:
    """The start of `now`'s day in the household's zone, as a UTC instant."""
    local = now.astimezone(ZoneInfo(tz))
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(UTC)


def spend_turn(
    turns: TurnRepo, household_id: str, *, limit: int, now: datetime, tz: str, demo: bool
) -> None:
    """Admit one model call or raise `TooManyRequests`. Records the call when admitted."""
    used = turns.count_attempts(household_id, since=day_start(now, tz))
    if used >= limit:
        log.warning("agent_turn_budget_exhausted", extra={"used": used, "limit": limit})
        raise TooManyRequests(
            DEMO_EXHAUSTED if demo else FAMILY_EXHAUSTED, code="turn_budget_exhausted"
        )
    turns.record_attempt(household_id, at=now)
