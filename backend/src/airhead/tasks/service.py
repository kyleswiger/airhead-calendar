"""The rules of personal task lists (docs/TASKS-CONTRACT.md).

Both ways in, the HTTP routes and the agent's tools, go through `TaskService`, and every
read and write in it goes through `_may_open`. A list the actor may not open is
indistinguishable from one that does not exist: it is left out of the listing and is a
404 by id, because "there is one, but not for you" is itself a disclosure.

Log lines carry ids and the operation, never a name or a title (PRD §13).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

from airhead.api.errors import Conflict, Forbidden, InvalidRequest, NotFound
from airhead.domain import Member
from airhead.repo.base import MemberRepo
from airhead.repo.tasks import TaskListConflict, TaskRepo
from airhead.tasks.types import (
    MAX_ITEMS_PER_LIST,
    MAX_LISTS_PER_OWNER,
    MAX_NAME,
    MAX_TITLE,
    Period,
    TaskItem,
    TaskList,
    new_item_id,
    new_list_id,
)

log = logging.getLogger("airhead.tasks")

WRITE_ATTEMPTS = 3
LIMIT_REACHED = "limit_reached"

_PERIOD_ORDER = {Period.MORNING: 0, Period.ANYTIME: 1, Period.EVENING: 2}


@dataclass(frozen=True, slots=True)
class OpenList:
    """A list the actor may open, and whether they may also change who else can."""

    task_list: TaskList
    can_change_sharing: bool


def _clean(text: str, label: str, limit: int) -> str:
    # Half an emoji, cut by a length limit, is a lone surrogate, which no store can encode.
    value = text.encode("utf-8", "replace").decode().strip()
    if not value:
        raise InvalidRequest(f"`{label}` may not be empty.")
    if len(value) > limit:
        raise InvalidRequest(f"`{label}` is too long; keep it to {limit} characters.")
    return value


def _no_room_for_items() -> Conflict:
    return Conflict(f"A list holds at most {MAX_ITEMS_PER_LIST} items.", code=LIMIT_REACHED)


def _position_of(task_list: TaskList, item_id: str) -> int:
    for index, item in enumerate(task_list.items):
        if item.item_id == item_id:
            return index
    raise NotFound("No such item.")


@dataclass(frozen=True, slots=True)
class TaskService:
    """One household's task lists, for one request.

    `own_only` narrows every method to lists the actor owns. The agent's service is built
    with it, so no tool can reach a child's list even when the speaker could open that
    list in the app.

    Holds the *server* clock on purpose: the agent's `ToolContext.now` comes from the
    client, and which day a tick counts for is not the client's to choose.
    """

    household_id: str
    repo: TaskRepo
    members: MemberRepo
    clock: Callable[[], datetime]
    tz: str
    own_only: bool = False

    def today(self) -> date:
        return self.clock().astimezone(ZoneInfo(self.tz)).date()

    # --- access ---------------------------------------------------------------

    def _may_open(self, actor: Member, task_list: TaskList) -> bool:
        if task_list.owner_member_id == actor.member_id:
            return True
        return not self.own_only and actor.is_adult and task_list.adults_can_see

    def _load(self, actor: Member, list_id: str) -> TaskList:
        stored = self.repo.get(self.household_id, list_id)
        if stored is None or not self._may_open(actor, stored):
            raise NotFound("No such list.")
        return stored

    def _may_change_sharing(self, actor: Member, owner: Member | None, *, shared: bool) -> bool:
        """Whether the actor may flip who else sees a list that is now `shared` or not.

        An adult's list is its owner's call alone. A minor's is hidden by an adult, as
        privacy granted, and shared again by the minor, whom no adult can then overrule:
        by then no adult can open it.
        """
        if owner is None:
            return False
        if owner.is_adult:
            return owner.member_id == actor.member_id
        return actor.is_adult or (owner.member_id == actor.member_id and not shared)

    def _opened(self, actor: Member, task_list: TaskList) -> OpenList:
        owner_id = task_list.owner_member_id
        owner = (
            actor if owner_id == actor.member_id else self.members.get(self.household_id, owner_id)
        )
        return OpenList(
            task_list,
            self._may_change_sharing(actor, owner, shared=task_list.adults_can_see),
        )

    # --- reads ----------------------------------------------------------------

    def lists(self, actor: Member) -> list[OpenList]:
        """Every list the actor may open: their own first, then by owner's name."""
        stored = self.repo.list_all(
            self.household_id, owner_member_id=actor.member_id if self.own_only else None
        )
        roster = {m.member_id: m for m in self.members.list(self.household_id)}

        def order(t: TaskList) -> tuple[bool, str, str, int, datetime, str]:
            owner = roster.get(t.owner_member_id)
            return (
                t.owner_member_id != actor.member_id,
                owner.display_name.casefold() if owner else "",
                t.owner_member_id,
                _PERIOD_ORDER[t.period],
                t.created_at,
                t.list_id,
            )

        return [
            OpenList(
                t,
                self._may_change_sharing(
                    actor, roster.get(t.owner_member_id), shared=t.adults_can_see
                ),
            )
            for t in sorted((t for t in stored if self._may_open(actor, t)), key=order)
        ]

    def get(self, actor: Member, list_id: str) -> OpenList:
        return self._opened(actor, self._load(actor, list_id))

    # --- writes ---------------------------------------------------------------

    def _change(
        self, actor: Member, list_id: str, op: str, change: Callable[[TaskList], TaskList]
    ) -> OpenList:
        """Apply `change` to the stored list, again from a fresh read if it loses a race.

        Access is part of what is read again: sharing may be what the other write changed.
        """
        for _ in range(WRITE_ATTEMPTS):
            stored = self._load(actor, list_id)
            changed = change(stored)
            if changed == stored:
                return self._opened(actor, stored)
            try:
                saved = self.repo.put(replace(changed, updated_at=self.clock()))
            except TaskListConflict:
                continue
            self._log(op, actor, list_id)
            return self._opened(actor, saved)
        raise self._lost_race(op, actor, list_id)

    def _log(self, op: str, actor: Member, list_id: str) -> None:
        log.info(
            "task_list_written", extra={"op": op, "actor": actor.member_id, "list_id": list_id}
        )

    def _lost_race(self, op: str, actor: Member, list_id: str) -> Conflict:
        log.warning(
            "task_list_race_lost", extra={"op": op, "actor": actor.member_id, "list_id": list_id}
        )
        return Conflict("Someone else is changing this list right now. Try again.")

    def create(
        self,
        actor: Member,
        *,
        name: str,
        period: Period = Period.ANYTIME,
        items: Sequence[str] = (),
        owner_member_id: str | None = None,
        adults_can_see: bool | None = None,
    ) -> OpenList:
        owner = self._owner_for_new_list(actor, owner_member_id or actor.member_id)
        shared = not owner.is_adult if adults_can_see is None else adults_can_see
        if not owner.is_adult and not shared:
            if not actor.is_adult:
                raise Forbidden("Only an adult can hide this list from the other adults.")
            # Made hidden, it would vanish from the adult who just made it.
            raise InvalidRequest("A list made for a child starts out shared with the adults.")

        name = _clean(name, "name", MAX_NAME)
        titles = [_clean(title, "items", MAX_TITLE) for title in items]
        if len(titles) > MAX_ITEMS_PER_LIST:
            raise _no_room_for_items()
        # Not atomic with the write below: two creates at the same instant can overshoot
        # by one. The limit keeps the screen readable; it guards nothing.
        owned = self.repo.list_all(self.household_id, owner_member_id=owner.member_id)
        if len(owned) >= MAX_LISTS_PER_OWNER:
            raise Conflict(
                f"One person can have at most {MAX_LISTS_PER_OWNER} lists.", code=LIMIT_REACHED
            )

        now = self.clock()
        saved = self.repo.put(
            TaskList(
                list_id=new_list_id(),
                household_id=self.household_id,
                owner_member_id=owner.member_id,
                name=name,
                period=period,
                adults_can_see=shared,
                items=tuple(TaskItem(item_id=new_item_id(), title=title) for title in titles),
                created_by=actor.member_id,
                created_at=now,
                updated_at=now,
            )
        )
        self._log("create", actor, saved.list_id)
        return OpenList(saved, self._may_change_sharing(actor, owner, shared=shared))

    def _owner_for_new_list(self, actor: Member, owner_id: str) -> Member:
        if owner_id == actor.member_id:
            return actor
        if self.own_only or not actor.is_adult:
            raise Forbidden("You can only make lists for yourself.")
        owner = self.members.get(self.household_id, owner_id)
        if owner is None:
            raise InvalidRequest("Unknown member id in `ownerMemberId`.")
        if owner.is_adult:
            raise Forbidden("You can only make lists for yourself or a child.")
        return owner

    def update(
        self,
        actor: Member,
        list_id: str,
        *,
        name: str | None = None,
        period: Period | None = None,
        adults_can_see: bool | None = None,
    ) -> OpenList:
        def change(stored: TaskList) -> TaskList:
            shared = stored.adults_can_see if adults_can_see is None else adults_can_see
            if (
                shared != stored.adults_can_see
                and not self._opened(actor, stored).can_change_sharing
            ):
                raise Forbidden("You can't change who sees this list.")
            return replace(
                stored,
                name=stored.name if name is None else _clean(name, "name", MAX_NAME),
                period=stored.period if period is None else period,
                adults_can_see=shared,
            )

        return self._change(actor, list_id, "update", change)

    def delete(self, actor: Member, list_id: str) -> None:
        for _ in range(WRITE_ATTEMPTS):
            stored = self._load(actor, list_id)
            try:
                self.repo.delete(stored)
            except TaskListConflict:
                continue
            self._log("delete", actor, list_id)
            return
        raise self._lost_race("delete", actor, list_id)

    def add_item(self, actor: Member, list_id: str, title: str) -> OpenList:
        def change(stored: TaskList) -> TaskList:
            item = TaskItem(item_id=new_item_id(), title=_clean(title, "title", MAX_TITLE))
            if len(stored.items) >= MAX_ITEMS_PER_LIST:
                raise _no_room_for_items()
            return replace(stored, items=(*stored.items, item))

        return self._change(actor, list_id, "add_item", change)

    def update_item(
        self,
        actor: Member,
        list_id: str,
        item_id: str,
        *,
        title: str | None = None,
        done: bool | None = None,
        position: int | None = None,
    ) -> OpenList:
        today = self.today()

        def change(stored: TaskList) -> TaskList:
            index = _position_of(stored, item_id)
            item = stored.items[index]
            if title is not None:
                item = replace(item, title=_clean(title, "title", MAX_TITLE))
            if done is not None:
                item = replace(item, done_on=today if done else None)
            others = [i for i in stored.items if i.item_id != item_id]
            at = index if position is None else max(0, min(position, len(others)))
            return replace(stored, items=(*others[:at], item, *others[at:]))

        return self._change(actor, list_id, "update_item", change)

    def remove_item(self, actor: Member, list_id: str, item_id: str) -> OpenList:
        def change(stored: TaskList) -> TaskList:
            _position_of(stored, item_id)
            return replace(stored, items=tuple(i for i in stored.items if i.item_id != item_id))

        return self._change(actor, list_id, "remove_item", change)
