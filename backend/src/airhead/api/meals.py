"""Meal planning: the `/api/meals` routes (docs/MEALS-CONTRACT.md).

A thin wrapper over `airhead.meals.service`, which the agent's meal tools share. As in
`feedback.py`, the realm check is a *route* dependency: FastAPI resolves those first, so
the public demo is refused before the roster or the plan is read.
"""

from __future__ import annotations

import datetime as dt
from functools import lru_cache
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi import status as http_status

from airhead.api import deps
from airhead.api.errors import Forbidden
from airhead.api.schemas import Wire
from airhead.meals.service import MealService
from airhead.meals.types import Meal, MealKind
from airhead.repo.meals import MealRepo

# --- wiring --------------------------------------------------------------------


# Both caches are keyed on what the repository is built from, so a process that swaps its
# connection or table (the tests do) never keeps writing to the old one.
@lru_cache(maxsize=1)
def _sqlite_repo(conn: Any) -> MealRepo:
    from airhead.repo.meals import SqliteMealRepo

    return SqliteMealRepo(conn)


@lru_cache(maxsize=1)
def _dynamo_repo(table_name: str) -> MealRepo:
    from airhead.repo.meals import DynamoMealRepo

    return DynamoMealRepo(table_name)


def get_meal_repo() -> MealRepo:
    settings = deps.get_settings()
    if settings.backend == "sqlite":
        return _sqlite_repo(deps.sqlite_conn())
    return _dynamo_repo(settings.table_name)


def get_meal_service(
    household_id: deps.HouseholdId,
    repo: Annotated[MealRepo, Depends(get_meal_repo)],
    clock: deps.Clock,
) -> MealService:
    return MealService(household_id=household_id, repo=repo, clock=clock)


def agent_meals(request: Request) -> MealService | None:
    """The meal plan this agent turn may use, or None on the public demo.

    None is what keeps the meal tools and their prompt section away from the demo's agent
    (`deps.get_agent_meals`); whether the speaker may write is the service's to check.
    """
    if deps.is_demo_realm(request):
        return None
    return get_meal_service(deps.get_household_id(request), get_meal_repo(), deps.get_clock())


def _family_only(demo: deps.DemoRealm) -> None:
    if demo:
        raise Forbidden("Meal planning is not available on the public demo.")


Meals = Annotated[MealService, Depends(get_meal_service)]


# --- wire models ---------------------------------------------------------------


class MealOut(Wire):
    date: dt.date
    title: str
    kind: MealKind
    servings: int | None
    eaters: int | None
    leftover_portions: int | None
    leftover_from: dt.date | None
    note: str | None


class MealsResponse(Wire):
    meals: list[MealOut]


# Lengths and ranges carry no bounds here on purpose: they are enforced once, in
# `airhead.meals.service`, for the phone and the agent alike.
class MealIn(Wire):
    date: dt.date
    title: str
    kind: MealKind = "fresh"
    servings: int | None = None
    eaters: int | None = None
    leftover_from: dt.date | None = None
    note: str | None = None


class MealPatch(Wire):
    """Every field optional; `model_fields_set` tells absent from null. `title` and `kind`
    cannot be cleared, so their defaults are never read and an explicit null is a 422."""

    title: str = ""
    kind: MealKind = "fresh"
    servings: int | None = None
    eaters: int | None = None
    leftover_from: dt.date | None = None
    note: str | None = None


def _out(meal: Meal) -> MealOut:
    return MealOut(
        date=meal.date,
        title=meal.title,
        kind=meal.kind,
        servings=meal.servings,
        eaters=meal.eaters,
        leftover_portions=meal.leftover_portions,
        leftover_from=meal.leftover_from,
        note=meal.note,
    )


# --- routes --------------------------------------------------------------------

router = APIRouter(prefix="/api/meals", tags=["meals"], dependencies=[Depends(_family_only)])


@router.get("", response_model=MealsResponse, dependencies=[Depends(deps.get_actor)])
def list_meals(
    meals: Meals,
    start: Annotated[dt.date, Query()],
    end: Annotated[dt.date, Query()],
) -> MealsResponse:
    return MealsResponse(meals=[_out(m) for m in meals.list_range(start, end)])


@router.post("", response_model=MealOut)
def set_meal(body: MealIn, actor: deps.Actor, meals: Meals) -> MealOut:
    fields = body.model_dump(exclude={"date"})
    return _out(meals.put(actor, body.date, **fields))


@router.patch("/{date}", response_model=MealOut)
def change_meal(date: dt.date, body: MealPatch, actor: deps.Actor, meals: Meals) -> MealOut:
    return _out(meals.patch(actor, date, body.model_dump(exclude_unset=True)))


@router.delete("/{date}", status_code=http_status.HTTP_204_NO_CONTENT)
def clear_meal(date: dt.date, actor: deps.Actor, meals: Meals) -> None:
    meals.delete(actor, date)
