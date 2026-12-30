"""The portion arithmetic (docs/MEALS-CONTRACT.md). Pure functions: no model, no clock."""

from __future__ import annotations

import itertools

import pytest

from airhead.meals.portions import PortionPlan, leftover_portions, portion_plan, target_servings


def test_the_contract_fixture() -> None:
    assert portion_plan(6, 3, 1, 1) == PortionPlan(
        target_servings=4,
        scale=0.75,
        cooked_servings=4.5,
        leftover_portions=1.5,
        leftover_days_covered=1,
    )


def test_leftovers_default_to_none_wanted_and_one_person() -> None:
    assert portion_plan(4, 4) == portion_plan(4, 4, 0, 1) == PortionPlan(4, 1.0, 4.0, 0.0, 0)


@pytest.mark.parametrize(
    ("servings", "eaters", "left"), [(6, 4, 2), (4, 4, 0), (2, 4, 0), (50, 1, 49)]
)
def test_leftover_portions_never_go_below_zero(servings: int, eaters: int, left: int) -> None:
    assert leftover_portions(servings, eaters) == left


def test_target_servings() -> None:
    assert target_servings(3, 0, 1) == 3
    assert target_servings(3, 2, 2) == 7
    assert target_servings(20, 7, 20) == 160


@pytest.mark.parametrize(
    ("recipe", "eaters", "scale"),
    [
        (4, 4, 1.0),
        (4, 8, 2.0),
        (8, 2, 0.25),  # an exact quarter stays as it is
        (12, 9, 0.75),
        (7, 4, 0.75),  # 0.571, though a half is nearer
        (3, 2, 0.75),  # 0.667
        (8, 3, 0.5),  # 0.375
        (50, 13, 0.5),  # 0.26, just over a quarter
        (50, 1, 0.25),  # never below a quarter
        (1, 20, 20.0),
    ],
)
def test_the_scale_rounds_up_to_the_next_quarter(recipe: int, eaters: int, scale: float) -> None:
    assert portion_plan(recipe, eaters).scale == scale


@pytest.mark.parametrize(
    ("recipe", "eaters", "cooked", "left"),
    [
        (5, 1, 1.3, 0.3),  # 5 x 0.25 = 1.25, a tie, up
        (3, 2, 2.3, 0.3),  # 3 x 0.75 = 2.25
        (50, 1, 12.5, 11.5),
        (7, 4, 5.3, 1.3),
        (4, 4, 4.0, 0.0),
    ],
)
def test_cooked_and_left_over_have_one_decimal(
    recipe: int, eaters: int, cooked: float, left: float
) -> None:
    plan = portion_plan(recipe, eaters)
    assert (plan.cooked_servings, plan.leftover_portions) == (cooked, left)


@pytest.mark.parametrize(
    ("args", "days"),
    [((4, 2, 2, 1), 2), ((4, 2, 1, 2), 1), ((6, 3, 1, 2), 1), ((50, 1, 0, 3), 3), ((4, 4), 0)],
)
def test_days_covered_counts_whole_days(args: tuple[int, ...], days: int) -> None:
    assert portion_plan(*args).leftover_days_covered == days


def test_a_plan_never_falls_short_of_what_was_asked_for() -> None:
    every_input = itertools.product(range(1, 51), range(1, 21), range(8), range(1, 21))
    for recipe, eaters, days, leftover_eaters in every_input:
        plan = portion_plan(recipe, eaters, days, leftover_eaters)
        asked = (recipe, eaters, days, leftover_eaters)
        assert plan.cooked_servings >= plan.target_servings, asked
        assert plan.leftover_days_covered >= days, asked
        # And by no more than the rounding: under a quarter recipe, plus the decimal.
        assert plan.cooked_servings < plan.target_servings + recipe / 4 + 0.1, asked


def test_the_ends_of_every_range_are_allowed() -> None:
    assert portion_plan(1, 1, 0, 1).cooked_servings == 1.0
    assert portion_plan(50, 20, 7, 20).target_servings == 160


@pytest.mark.parametrize(
    ("args", "name"),
    [
        ((0, 3, 1, 1), "recipe_servings"),
        ((51, 3, 1, 1), "recipe_servings"),
        ((6, 0, 1, 1), "eaters"),
        ((6, 21, 1, 1), "eaters"),
        ((6, 3, -1, 1), "leftover_days"),
        ((6, 3, 8, 1), "leftover_days"),
        ((6, 3, 1, 0), "leftover_eaters"),
        ((6, 3, 1, 21), "leftover_eaters"),
    ],
)
def test_out_of_range_inputs_are_value_errors(args: tuple[int, ...], name: str) -> None:
    with pytest.raises(ValueError, match=f"`{name}` must be from"):
        portion_plan(*args)
