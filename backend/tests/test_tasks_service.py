"""The rules of task lists, where a route or a tool would only blur them."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from airhead.api.errors import ApiError, Conflict, Forbidden, InvalidRequest, NotFound
from airhead.domain import Member, MemberRole
from airhead.repo.tasks import SqliteTaskRepo
from airhead.tasks.service import WRITE_ATTEMPTS, TaskService
from airhead.tasks.types import MAX_ITEMS_PER_LIST, MAX_LISTS_PER_OWNER, Period, TaskList
from fakes import ALEX, HOUSEHOLD, RILEY, ROSTER, SAM, TZ, InMemoryMemberRepo

CASEY = replace(RILEY, member_id="mem_casey", display_name="Casey")
# 11:30 PM on Aug 5 in New York, which is already Aug 6 in UTC.
LATE = datetime(2026, 8, 6, 3, 30, tzinfo=UTC)


class RacingRepo(SqliteTaskRepo):
    """Runs `rival` between the service's read and its write, `times` times."""

    rival: Callable[[TaskList], None] | None = None
    times = 0

    def _race(self, task_list: TaskList) -> None:
        if self.rival is None or not self.times:
            return
        self.times -= 1
        rival, self.rival = self.rival, None
        rival(task_list)
        self.rival = rival

    def put(self, task_list: TaskList) -> TaskList:
        self._race(task_list)
        return super().put(task_list)

    def delete(self, task_list: TaskList) -> None:
        self._race(task_list)
        super().delete(task_list)


class World:
    def __init__(self, conn: Any) -> None:
        self.now = LATE
        self.repo = RacingRepo(conn)
        self.members = InMemoryMemberRepo([*ROSTER, CASEY])
        self.app = self.service()

    def service(self, *, own_only: bool = False) -> TaskService:
        return TaskService(
            household_id=HOUSEHOLD,
            repo=self.repo,
            members=self.members,
            clock=lambda: self.now,
            tz=TZ,
            own_only=own_only,
        )

    def make(self, actor: Member, name: str = "List", **kw: Any) -> TaskList:
        return self.app.create(actor, name=name, **kw).task_list

    def names(self, actor: Member) -> list[str]:
        return [o.task_list.name for o in self.app.lists(actor)]


@pytest.fixture
def world(sqlite_conn: Any) -> World:
    return World(sqlite_conn)


# --- who may open what -------------------------------------------------------


@pytest.mark.parametrize(
    ("owner", "shared", "openers"),
    [
        (RILEY, True, {"mem_riley", "mem_alex", "mem_sam"}),
        (RILEY, False, {"mem_riley"}),
        (ALEX, True, {"mem_alex", "mem_sam"}),
        (ALEX, False, {"mem_alex"}),
    ],
)
def test_who_may_open_a_list(world: World, owner: Member, shared: bool, openers: set[str]) -> None:
    made = world.make(owner)
    # Straight to the store: how the sharing came about is another test's business.
    world.repo.put(replace(made, adults_can_see=shared))
    for actor in [*ROSTER, CASEY]:
        listed = [o.task_list.list_id for o in world.app.lists(actor)]
        if actor.member_id in openers:
            assert listed == [made.list_id]
            assert world.app.get(actor, made.list_id).task_list.list_id == made.list_id
        else:
            assert listed == []
            with pytest.raises(NotFound):
                world.app.get(actor, made.list_id)


def test_own_only_reaches_no_shared_list_of_a_child(world: World) -> None:
    made = world.make(RILEY, items=["Brush teeth"])
    agent = world.service(own_only=True)
    item_id = made.items[0].item_id
    assert agent.lists(ALEX) == []
    for call in (
        lambda: agent.get(ALEX, made.list_id),
        lambda: agent.update(ALEX, made.list_id, name="x"),
        lambda: agent.add_item(ALEX, made.list_id, "x"),
        lambda: agent.update_item(ALEX, made.list_id, item_id, done=True),
        lambda: agent.remove_item(ALEX, made.list_id, item_id),
        lambda: agent.delete(ALEX, made.list_id),
    ):
        with pytest.raises(NotFound):
            call()
    with pytest.raises(Forbidden):
        agent.create(ALEX, name="x", owner_member_id="mem_riley")
    assert world.repo.get(HOUSEHOLD, made.list_id) == made


def test_order_is_own_first_then_owner_then_period_then_age(world: World) -> None:
    for owner, name, period in [
        (RILEY, "riley evening", Period.EVENING),
        (RILEY, "riley anytime", Period.ANYTIME),
        (RILEY, "riley morning 1", Period.MORNING),
        (CASEY, "casey evening", Period.EVENING),
        (SAM, "sam evening", Period.EVENING),
        (SAM, "sam morning", Period.MORNING),
        (RILEY, "riley morning 2", Period.MORNING),
    ]:
        world.now += timedelta(minutes=1)
        world.make(owner, name, period=period)
    assert world.names(SAM) == [
        "sam morning",
        "sam evening",
        "casey evening",
        "riley morning 1",
        "riley morning 2",
        "riley anytime",
        "riley evening",
    ]


def test_a_list_whose_owner_left_the_roster_still_lists(world: World) -> None:
    ghost = Member("mem_ghost", HOUSEHOLD, "Ghost", MemberRole.MINOR, "#000000")
    made = world.make(ghost)
    (opened,) = world.app.lists(ALEX)
    assert (opened.task_list.list_id, opened.can_change_sharing) == (made.list_id, False)


# --- the daily reset ---------------------------------------------------------


def test_a_tick_lasts_until_local_midnight(world: World) -> None:
    made = world.make(RILEY, items=["Brush teeth"])
    item_id = made.items[0].item_id
    world.app.update_item(RILEY, made.list_id, item_id, done=True)

    def done() -> bool:
        (opened,) = world.app.lists(RILEY)
        return opened.task_list.items[0].is_done(world.app.today())

    assert world.app.today().isoformat() == "2026-08-05"  # not the UTC day
    assert done() is True
    world.now = datetime(2026, 8, 6, 3, 59, 59, tzinfo=UTC)
    assert done() is True
    world.now = datetime(2026, 8, 6, 4, 0, tzinfo=UTC)
    assert done() is False
    world.app.update_item(RILEY, made.list_id, item_id, done=True)
    assert done() is True


# --- races -------------------------------------------------------------------


def test_two_ticks_at_once_both_land(world: World) -> None:
    made = world.make(RILEY, items=["One", "Two"])
    one, two = (i.item_id for i in made.items)
    world.repo.rival = lambda _: world.app.update_item(ALEX, made.list_id, two, done=True) and None
    world.repo.times = 1
    opened = world.app.update_item(RILEY, made.list_id, one, done=True)
    assert [i.is_done(world.app.today()) for i in opened.task_list.items] == [True, True]


def test_losing_every_attempt_is_a_409_and_writes_nothing(world: World) -> None:
    made = world.make(RILEY)
    tries: list[int] = []

    def rival(task_list: TaskList) -> None:
        tries.append(task_list.rev)
        world.app.add_item(ALEX, made.list_id, f"rival {len(tries)}")

    world.repo.rival, world.repo.times = rival, 99
    with pytest.raises(Conflict) as caught:
        world.app.add_item(RILEY, made.list_id, "mine")
    assert caught.value.code == "conflict"
    with pytest.raises(Conflict):
        world.app.delete(RILEY, made.list_id)
    assert len(tries) == 2 * WRITE_ATTEMPTS
    world.repo.rival = None
    titles = [i.title for i in world.app.get(RILEY, made.list_id).task_list.items]
    assert titles == [f"rival {n + 1}" for n in range(2 * WRITE_ATTEMPTS)]


@pytest.mark.parametrize("op", ["add", "delete"])
def test_a_retry_checks_access_again(world: World, op: str) -> None:
    """Sharing is switched off between an adult's read and their write."""
    made = world.make(RILEY)
    world.repo.rival = lambda _: world.app.update(SAM, made.list_id, adults_can_see=False) and None
    world.repo.times = 1
    with pytest.raises(NotFound):
        if op == "add":
            world.app.add_item(ALEX, made.list_id, "late")
        else:
            world.app.delete(ALEX, made.list_id)
    assert world.app.get(RILEY, made.list_id).task_list.items == ()


# --- text and limits ---------------------------------------------------------


@pytest.mark.parametrize("name", ["", " \n ", "x" * 61])
def test_bad_names(world: World, name: str) -> None:
    with pytest.raises(InvalidRequest):
        world.app.create(ALEX, name=name)
    made = world.make(ALEX)
    with pytest.raises(InvalidRequest):
        world.app.update(ALEX, made.list_id, name=name)


@pytest.mark.parametrize("title", ["", " \n ", "x" * 121])
def test_bad_titles(world: World, title: str) -> None:
    with pytest.raises(InvalidRequest):
        world.app.create(ALEX, name="List", items=["fine", title])
    made = world.make(ALEX, items=["fine"])
    with pytest.raises(InvalidRequest):
        world.app.add_item(ALEX, made.list_id, title)
    with pytest.raises(InvalidRequest):
        world.app.update_item(ALEX, made.list_id, made.items[0].item_id, title=title)
    assert len(world.names(ALEX)) == 1


def test_text_is_trimmed_before_it_is_measured(world: World) -> None:
    made = world.make(ALEX, f" {'n' * 60} ", items=[f"\n{'t' * 120} "])
    assert (made.name, made.items[0].title) == ("n" * 60, "t" * 120)
    # Half an emoji cannot be stored; the rest of the title can.
    added = world.app.add_item(ALEX, made.list_id, "Walk \ud83d").task_list
    assert added.items[-1].title == "Walk ?"


def test_the_list_limit_is_per_owner(world: World) -> None:
    for _ in range(MAX_LISTS_PER_OWNER):
        world.make(RILEY)
    for actor in (RILEY, ALEX):
        with pytest.raises(Conflict) as caught:
            world.app.create(actor, name="One more", owner_member_id="mem_riley")
        assert caught.value.code == "limit_reached"
    world.make(ALEX)
    assert len(world.names(RILEY)) == MAX_LISTS_PER_OWNER


def test_the_item_limit(world: World) -> None:
    full = [f"task {n}" for n in range(MAX_ITEMS_PER_LIST)]
    made = world.make(RILEY, items=full)
    with pytest.raises(Conflict):
        world.app.add_item(RILEY, made.list_id, "one more")
    with pytest.raises(Conflict):
        world.app.create(RILEY, name="Too long", items=[*full, "one more"])
    assert world.names(RILEY) == ["List"]


# --- items -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("position", "order"),
    [(0, "cab"), (1, "acb"), (2, "abc"), (99, "abc"), (-5, "cab")],
)
def test_moving_an_item(world: World, position: int, order: str) -> None:
    made = world.make(ALEX, items=list("abc"))
    moved = world.app.update_item(ALEX, made.list_id, made.items[2].item_id, position=position)
    assert "".join(i.title for i in moved.task_list.items) == order


def test_an_item_keeps_its_place_and_its_tick_when_renamed(world: World) -> None:
    made = world.make(ALEX, items=list("abc"))
    item_id = made.items[1].item_id
    world.app.update_item(ALEX, made.list_id, item_id, done=True)
    renamed = world.app.update_item(ALEX, made.list_id, item_id, title="B").task_list
    assert [i.title for i in renamed.items] == ["a", "B", "c"]
    assert renamed.items[1].is_done(world.app.today())


def test_a_change_that_changes_nothing_is_not_a_write(world: World) -> None:
    made = world.make(ALEX, items=["a"])
    assert world.app.update(ALEX, made.list_id, name="List").task_list == made
    assert world.app.update(ALEX, made.list_id).task_list.rev == 1


def test_unknown_items_are_not_found(world: World) -> None:
    made = world.make(ALEX, items=["a"])
    other = world.make(ALEX, items=["b"])
    for item_id in ("ti_nope", other.items[0].item_id):
        with pytest.raises(NotFound):
            world.app.update_item(ALEX, made.list_id, item_id, done=True)
        with pytest.raises(NotFound):
            world.app.remove_item(ALEX, made.list_id, item_id)


# --- logging -----------------------------------------------------------------


def test_no_log_line_carries_a_name_or_a_title(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    made = world.make(RILEY, "SECRETNAME", items=["SECRETTITLE"])
    world.app.add_item(RILEY, made.list_id, "SECRETMORE")
    world.app.update_item(RILEY, made.list_id, made.items[0].item_id, title="SECRETNEW")
    with pytest.raises(ApiError) as caught:
        world.app.add_item(RILEY, made.list_id, "SECRET" * 50)
    world.app.delete(RILEY, made.list_id)
    logged = [str(vars(r)) for r in caplog.records if r.name == "airhead.tasks"]
    assert len(logged) == 4
    assert not any("SECRET" in line for line in [*logged, caught.value.message])
