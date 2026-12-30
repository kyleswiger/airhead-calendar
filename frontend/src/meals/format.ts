/** Pure formatting for dinners, shared by both shells. No React, no fetch. */

import type { Meal } from "./types";

export type MealIndex = ReadonlyMap<string, Meal>;

/** "Tacos" -> "tacos" inside a sentence, but "BBQ ribs" stays as it is. */
function midSentence(title: string): string {
  return /^\p{Lu}(?!\p{Lu})/u.test(title) ? title.charAt(0).toLowerCase() + title.slice(1) : title;
}

/**
 * "Dinner: Tacos · fresh", or "Dinner: leftovers (tacos)". A leftover day is
 * named after the day it draws on when that day's dinner is known, else after
 * its own title.
 */
export function dinnerLine(meal: Meal, meals: MealIndex): string {
  if (meal.kind === "fresh") return `Dinner: ${meal.title} · fresh`;
  const source = meal.leftoverFrom === null ? undefined : meals.get(meal.leftoverFrom);
  const title = source?.title ?? meal.title;
  return /^leftovers?$/i.test(title) ? "Dinner: leftovers" : `Dinner: leftovers (${midSentence(title)})`;
}

/** The contract's `leftover_portions`, for numbers the server has not seen yet. */
export function leftoverPortions(servings: number | null, eaters: number | null): number | null {
  return servings === null || eaters === null ? null : Math.max(servings - eaters, 0);
}

export function leftoverText(portions: number): string {
  if (portions === 0) return "No portions left over";
  return portions === 1 ? "1 portion left over" : `${portions} portions left over`;
}
