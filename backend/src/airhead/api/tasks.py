"""Personal task lists: the `/api/tasks` routes (docs/TASKS-CONTRACT.md).

A thin wrapper over `airhead.tasks.service`, which the agent's task tools share. What
this module owns is the realm: lists are private to a family, so the demo is refused by
a *route* dependency, before the actor lookup touches the roster.
"""

from __future__ import annotations

import datetime as dt
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi import status as http_status

from airhead.api import deps
from airhead.api.deps import Actor, Clock, DemoRealm, HouseholdId, Members, Tz
from airhead.api.errors import Forbidden
from airhead.api.schemas import Wire
from airhead.repo.tasks import DynamoTaskRepo, SqliteTaskRepo, TaskRepo
from airhead.tasks.service import OpenList, TaskService
from airhead.tasks.types import Period


def _family_only(demo: DemoRealm) -> None:
    if demo:
        raise Forbidden("Task lists are not available on the public demo.")


router = APIRouter(prefix="/api/tasks", tags=["tasks"], dependencies=[Depends(_family_only)])


# --- wire --------------------------------------------------------------------


class TaskItemOut(Wire):
    item_id: str
    title: str
    done: bool


class TaskListOut(Wire):
    list_id: str
    owner_member_id: str
    name: str
    period: Period
    adults_can_see: bool
    can_change_sharing: bool
    items: list[TaskItemOut]


class TaskListsOut(Wire):
    today: dt.date
    lists: list[TaskListOut]


class TaskListCreate(Wire):
    """Lengths are not bounded here on purpose: the service does it once, for the form and
    the agent alike."""

    name: str
    period: Period = Period.ANYTIME
    owner_member_id: str | None = None
    adults_can_see: bool | None = None
    items: list[str] = []


# In the two PATCH bodies a field is absent or it has a value. The `None` default is how
# "absent" is told apart, and an explicit null fails the declared type.
class TaskListPatch(Wire):
    name: str = None  # type: ignore[assignment]
    period: Period = None  # type: ignore[assignment]
    adults_can_see: bool = None  # type: ignore[assignment]


class TaskItemCreate(Wire):
    title: str


class TaskItemPatch(Wire):
    title: str = None  # type: ignore[assignment]
    done: bool = None  # type: ignore[assignment]
    position: int = None  # type: ignore[assignment]


def _list_out(opened: OpenList, today: dt.date) -> TaskListOut:
    task_list = opened.task_list
    return TaskListOut(
        list_id=task_list.list_id,
        owner_member_id=task_list.owner_member_id,
        name=task_list.name,
        period=task_list.period,
        adults_can_see=task_list.adults_can_see,
        can_change_sharing=opened.can_change_sharing,
        items=[
            TaskItemOut(item_id=i.item_id, title=i.title, done=i.is_done(today))
            for i in task_list.items
        ],
    )


# --- dependencies ------------------------------------------------------------


@lru_cache(maxsize=1)
def get_task_repo() -> TaskRepo:
    settings = deps.get_settings()
    if settings.backend == "sqlite":
        return SqliteTaskRepo(deps.sqlite_conn())
    return DynamoTaskRepo(settings.table_name)


def get_task_service(
    household_id: HouseholdId,
    repo: Annotated[TaskRepo, Depends(get_task_repo)],
    members: Members,
    clock: Clock,
    tz: Tz,
) -> TaskService:
    return TaskService(
        household_id=household_id, repo=repo, members=members, clock=clock, tz=tz or "UTC"
    )


Tasks = Annotated[TaskService, Depends(get_task_service)]


def agent_tasks(request: Request) -> TaskService | None:
    """The agent's task lists: the speaker's own only, and none at all on the demo.

    None is what keeps the tools and their prompt section out of the demo agent.
    """
    if deps.is_demo_realm(request):
        return None
    return TaskService(
        household_id=deps.get_household_id(request),
        repo=get_task_repo(),
        members=deps.get_member_repo(),
        clock=deps.get_clock(),
        tz=deps.get_tz() or "UTC",
        own_only=True,
    )


# --- routes ------------------------------------------------------------------


@router.get("", response_model=TaskListsOut)
def list_task_lists(actor: Actor, tasks: Tasks) -> TaskListsOut:
    today = tasks.today()
    return TaskListsOut(today=today, lists=[_list_out(o, today) for o in tasks.lists(actor)])


@router.post("", response_model=TaskListOut, status_code=http_status.HTTP_201_CREATED)
def create_task_list(body: TaskListCreate, actor: Actor, tasks: Tasks) -> TaskListOut:
    created = tasks.create(
        actor,
        name=body.name,
        period=body.period,
        items=body.items,
        owner_member_id=body.owner_member_id,
        adults_can_see=body.adults_can_see,
    )
    return _list_out(created, tasks.today())


@router.patch("/{list_id}", response_model=TaskListOut)
def update_task_list(list_id: str, body: TaskListPatch, actor: Actor, tasks: Tasks) -> TaskListOut:
    updated = tasks.update(
        actor,
        list_id,
        name=body.name,
        period=body.period,
        adults_can_see=body.adults_can_see,
    )
    return _list_out(updated, tasks.today())


@router.delete("/{list_id}", status_code=http_status.HTTP_204_NO_CONTENT)
def delete_task_list(list_id: str, actor: Actor, tasks: Tasks) -> Response:
    tasks.delete(actor, list_id)
    return Response(status_code=http_status.HTTP_204_NO_CONTENT)


@router.post(
    "/{list_id}/items", response_model=TaskListOut, status_code=http_status.HTTP_201_CREATED
)
def add_task_item(list_id: str, body: TaskItemCreate, actor: Actor, tasks: Tasks) -> TaskListOut:
    return _list_out(tasks.add_item(actor, list_id, body.title), tasks.today())


@router.patch("/{list_id}/items/{item_id}", response_model=TaskListOut)
def update_task_item(
    list_id: str, item_id: str, body: TaskItemPatch, actor: Actor, tasks: Tasks
) -> TaskListOut:
    updated = tasks.update_item(
        actor,
        list_id,
        item_id,
        title=body.title,
        done=body.done,
        position=body.position,
    )
    return _list_out(updated, tasks.today())


@router.delete("/{list_id}/items/{item_id}", response_model=TaskListOut)
def remove_task_item(list_id: str, item_id: str, actor: Actor, tasks: Tasks) -> TaskListOut:
    return _list_out(tasks.remove_item(actor, list_id, item_id), tasks.today())
