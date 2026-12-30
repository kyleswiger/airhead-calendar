"""The meal plan of one household (docs/MEALS-CONTRACT.md).

The HTTP routes and the agent tools both come through `MealService`, so who may write
and what a meal may hold cannot differ between them. A service is bound to a household by
its caller, which has already picked the realm; there is none on the public demo.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from airhead.api.errors import Forbidden, InvalidRequest, NotFound
from airhead.domain import Member
from airhead.meals.portions import MAX_EATERS, MAX_SERVINGS
from airhead.meals.types import MEAL_TTL_DAYS, Meal, MealKind
from airhead.repo.meals import MealRepo

MAX_TITLE = 80
MAX_NOTE = 200
MAX_DAYS_APART = 31

# What a patch may change; the date is the meal's identity.
PATCHABLE = frozenset({"title", "kind", "servings", "eaters", "leftover_from", "note"})


class MealService:
    def __init__(
        self, *, household_id: str, repo: MealRepo, clock: Callable[[], dt.datetime]
    ) -> None:
        self.household_id = household_id
        self._repo = repo
        self._clock = clock

    def list_range(self, start: dt.date, end: dt.date) -> list[Meal]:
        """Both ends included, in date order. Days without a meal are absent."""
        if end < start:
            raise InvalidRequest("`end` may not precede `start`.")
        if (end - start).days > MAX_DAYS_APART:
            raise InvalidRequest(f"`start` and `end` may be at most {MAX_DAYS_APART} days apart.")
        return self._repo.list_range(self.household_id, start, end)

    def put(
        self,
        actor: Member,
        day: dt.date,
        *,
        title: str,
        kind: MealKind = "fresh",
        servings: int | None = None,
        eaters: int | None = None,
        leftover_from: dt.date | None = None,
        note: str | None = None,
    ) -> Meal:
        """Create the day's meal, or replace it whole."""
        _ensure_may_write(actor)
        return self._store(
            Meal(
                household_id=self.household_id,
                date=day,
                title=title,
                kind=kind,
                updated_by=actor.member_id,
                updated_at=self._clock(),
                servings=servings,
                eaters=eaters,
                leftover_from=leftover_from,
                note=note,
            )
        )

    def patch(self, actor: Member, day: dt.date, changes: Mapping[str, Any]) -> Meal:
        """Change the given fields only; None clears an optional one."""
        _ensure_may_write(actor)
        if unknown := set(changes) - PATCHABLE:
            raise ValueError(f"not a meal field: {sorted(unknown)}")
        stored = self._repo.get(self.household_id, day)
        if stored is None:
            raise NotFound("No meal on that day.")
        fields = dict(changes)
        if fields.get("kind") == "fresh":
            # A day that is cooked fresh after all draws on nothing. Without this, every
            # client would have to clear the field itself or have its change refused.
            fields.setdefault("leftover_from", None)
        return self._store(
            replace(stored, **fields, updated_by=actor.member_id, updated_at=self._clock())
        )

    def delete(self, actor: Member, day: dt.date) -> None:
        _ensure_may_write(actor)
        if not self._repo.delete(self.household_id, day):
            raise NotFound("No meal on that day.")

    def _store(self, meal: Meal) -> Meal:
        checked = _checked(meal)
        if checked.expires_at() <= self._clock().timestamp():
            # Reads drop it at once, so saying "saved" would not be true.
            raise InvalidRequest(f"Meals are kept for {MEAL_TTL_DAYS} days; that date is too old.")
        self._repo.put(checked)
        return checked


def _ensure_may_write(actor: Member) -> None:
    if not actor.is_adult:
        raise Forbidden("Only an adult can change the meal plan.")


def _clean(text: str) -> str:
    # Half an emoji, cut by a length limit, is a lone surrogate, which no store can encode.
    return text.encode("utf-8", "replace").decode().strip()


def _checked(meal: Meal) -> Meal:
    """The meal as it is stored: cleaned, or refused. Messages never quote its text."""
    title = _clean(meal.title)
    if not 1 <= len(title) <= MAX_TITLE:
        raise InvalidRequest(f"`title` must be 1 to {MAX_TITLE} characters.")
    note = _clean(meal.note or "") or None
    if note is not None and len(note) > MAX_NOTE:
        raise InvalidRequest(f"`note` must be at most {MAX_NOTE} characters.")
    if meal.servings is not None and not 1 <= meal.servings <= MAX_SERVINGS:
        raise InvalidRequest(f"`servings` must be from 1 to {MAX_SERVINGS}.")
    if meal.eaters is not None and not 1 <= meal.eaters <= MAX_EATERS:
        raise InvalidRequest(f"`eaters` must be from 1 to {MAX_EATERS}.")
    if meal.leftover_from is not None:
        if meal.kind != "leftover":
            raise InvalidRequest("Only a leftover meal can say which day it is left over from.")
        if meal.leftover_from >= meal.date:
            raise InvalidRequest("Leftovers must come from an earlier day.")
    return replace(meal, title=title, note=note)
