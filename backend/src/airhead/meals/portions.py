"""Portion arithmetic (docs/MEALS-CONTRACT.md). Pure functions, no clock, no I/O.

The model never does this sum: every portion number in a reply comes from here, through
the `portion_plan` tool. The scale rounds *up* to the next quarter, so a plan never comes
out below what was asked for. The rounding is done on integers, so a tie in the decimal
also rounds up instead of following float or banker's rounding.
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_SERVINGS = 50
MAX_EATERS = 20
MAX_LEFTOVER_DAYS = 7


@dataclass(frozen=True, slots=True)
class PortionPlan:
    target_servings: int
    # What to multiply the recipe by, in quarters.
    scale: float
    cooked_servings: float
    leftover_portions: float
    leftover_days_covered: int


def _check(name: str, value: int, low: int, high: int) -> None:
    if not low <= value <= high:
        raise ValueError(f"`{name}` must be from {low} to {high}.")


def leftover_portions(servings: int, eaters: int) -> int:
    return max(servings - eaters, 0)


def target_servings(eaters: int, leftover_days: int, leftover_eaters: int) -> int:
    _check("eaters", eaters, 1, MAX_EATERS)
    _check("leftover_days", leftover_days, 0, MAX_LEFTOVER_DAYS)
    _check("leftover_eaters", leftover_eaters, 1, MAX_EATERS)
    return eaters + leftover_days * leftover_eaters


def portion_plan(
    recipe_servings: int, eaters: int, leftover_days: int = 0, leftover_eaters: int = 1
) -> PortionPlan:
    _check("recipe_servings", recipe_servings, 1, MAX_SERVINGS)
    target = target_servings(eaters, leftover_days, leftover_eaters)
    # ceil(4 * target / recipe). At least 1, because the target is.
    quarters = -(-4 * target // recipe_servings)
    # floor(10 * recipe * quarters / 4 + 1/2): tenths of a portion, ties up.
    cooked_tenths = (5 * recipe_servings * quarters + 1) // 2
    leftover_tenths = max(cooked_tenths - 10 * eaters, 0)
    return PortionPlan(
        target_servings=target,
        scale=quarters / 4,
        cooked_servings=cooked_tenths / 10,
        leftover_portions=leftover_tenths / 10,
        leftover_days_covered=leftover_tenths // (10 * leftover_eaters),
    )
