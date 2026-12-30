"""The stored meal: a day's dinner (docs/MEALS-CONTRACT.md)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Literal

from airhead.meals.portions import leftover_portions

MealKind = Literal["fresh", "leftover"]

MEAL_TTL_DAYS = 400

_EPOCH = dt.date(1970, 1, 1).toordinal()


@dataclass(frozen=True, slots=True)
class Meal:
    household_id: str
    date: dt.date
    title: str
    kind: MealKind
    updated_by: str
    updated_at: dt.datetime
    # How many portions the cooking makes, and how many people eat that night.
    servings: int | None = None
    eaters: int | None = None
    # The fresh day a leftover day draws on. That day need not have a meal.
    leftover_from: dt.date | None = None
    note: str | None = None

    @property
    def leftover_portions(self) -> int | None:
        if self.servings is None or self.eaters is None:
            return None
        return leftover_portions(self.servings, self.eaters)

    def expires_at(self) -> int:
        # Whole days since the epoch rather than `date + timedelta`, which overflows for
        # a date at the end of the calendar.
        return (self.date.toordinal() - _EPOCH + MEAL_TTL_DAYS) * 86_400
