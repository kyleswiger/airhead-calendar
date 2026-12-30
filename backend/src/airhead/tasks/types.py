"""What a personal task list is (docs/TASKS-CONTRACT.md).

Frozen on purpose: a change is a new value, so the service can retry a lost write from
a fresh read without carrying anything over from the attempt before.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

MAX_LISTS_PER_OWNER = 10
MAX_ITEMS_PER_LIST = 30
MAX_NAME = 60
MAX_TITLE = 120


class Period(StrEnum):
    MORNING = "morning"
    EVENING = "evening"
    ANYTIME = "anytime"


@dataclass(frozen=True, slots=True)
class TaskItem:
    item_id: str
    title: str
    # The household-local day it was last ticked. It is a tick only while that is today,
    # which is the whole of the daily reset: no job ever clears it.
    done_on: date | None = None

    def is_done(self, today: date) -> bool:
        return self.done_on == today


@dataclass(frozen=True, slots=True)
class TaskList:
    list_id: str
    household_id: str
    owner_member_id: str
    name: str
    period: Period
    adults_can_see: bool
    created_by: str
    created_at: datetime
    updated_at: datetime
    items: tuple[TaskItem, ...] = ()
    # The stored revision this value was read at. 0 = never stored.
    rev: int = 0


def new_list_id() -> str:
    return f"tl_{uuid.uuid4().hex[:12]}"


def new_item_id() -> str:
    return f"ti_{uuid.uuid4().hex[:12]}"
