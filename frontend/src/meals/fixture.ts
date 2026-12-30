/**
 * The fixture-mode stand-in for the meals API: a few sample dinners in memory,
 * placed around today, so setting and removing one works on the sample screen.
 * Nothing persists; a reload resets it. Generic dish names only.
 */

import { ApiError } from "../api";
import { addDays, todayIsoDate } from "../lib/format";
import { leftoverPortions } from "./format";
import type { Meal, MealPatch, SetMealBody } from "./types";

function sample(offset: number, body: Omit<SetMealBody, "date" | "leftoverFrom">, fromOffset?: number): Meal {
  const today = todayIsoDate();
  return stored({
    ...body,
    date: addDays(today, offset),
    ...(fromOffset !== undefined ? { leftoverFrom: addDays(today, fromOffset) } : {}),
  });
}

function stored(body: SetMealBody): Meal {
  const servings = body.servings ?? null;
  const eaters = body.eaters ?? null;
  return {
    date: body.date,
    title: body.title,
    kind: body.kind,
    servings,
    eaters,
    leftoverPortions: leftoverPortions(servings, eaters),
    leftoverFrom: body.leftoverFrom ?? null,
    note: body.note ?? null,
  };
}

const STORE = new Map<string, Meal>(
  [
    sample(0, { title: "Tacos", kind: "fresh", servings: 4, eaters: 3 }),
    sample(1, { title: "Taco bowls", kind: "leftover" }, 0),
    sample(3, { title: "Chili", kind: "fresh", servings: 6, eaters: 3, note: "Mild for one bowl" }),
    sample(4, { title: "Chili", kind: "leftover", eaters: 3 }),
    sample(6, { title: "Pasta bake", kind: "fresh" }),
  ].map((meal) => [meal.date, meal]),
);

function existing(date: string): Meal {
  const meal = STORE.get(date);
  if (meal === undefined) throw new ApiError("No dinner is planned for that day.", "not_found", 404);
  return meal;
}

export function fixtureListMeals(start: string, end: string): Meal[] {
  return [...STORE.values()]
    .filter((meal) => meal.date >= start && meal.date <= end)
    .sort((a, b) => a.date.localeCompare(b.date));
}

export function fixtureSetMeal(body: SetMealBody): Meal {
  const meal = stored(body);
  STORE.set(meal.date, meal);
  return meal;
}

export function fixturePatchMeal(date: string, patch: MealPatch): Meal {
  const merged = { ...existing(date), ...patch };
  const meal = { ...merged, leftoverPortions: leftoverPortions(merged.servings, merged.eaters) };
  STORE.set(date, meal);
  return meal;
}

export function fixtureDeleteMeal(date: string): void {
  existing(date);
  STORE.delete(date);
}
