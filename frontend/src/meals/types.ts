/** The wire types of `docs/MEALS-CONTRACT.md` § HTTP. Dates are bare household-local `YYYY-MM-DD`. */

export type MealKind = "fresh" | "leftover";

/** The dinner of one day. */
export interface Meal {
  date: string;
  title: string;
  kind: MealKind;
  /** How many portions the cooking makes. */
  servings: number | null;
  /** How many people eat that night. */
  eaters: number | null;
  /** The server's arithmetic; null unless `servings` and `eaters` are both set. */
  leftoverPortions: number | null;
  /** The earlier, fresh day a leftover day draws on. */
  leftoverFrom: string | null;
  note: string | null;
}

/** `POST /api/meals`: creates or replaces the day's dinner. Optional fields are left out, never null. */
export interface SetMealBody {
  date: string;
  title: string;
  kind: MealKind;
  servings?: number;
  eaters?: number;
  leftoverFrom?: string;
  note?: string;
}

/** `PATCH /api/meals/{date}`: only what changes; null clears an optional field. */
export interface MealPatch {
  title?: string;
  kind?: MealKind;
  servings?: number | null;
  eaters?: number | null;
  leftoverFrom?: string | null;
  note?: string | null;
}

export const TITLE_MAX = 80;
export const NOTE_MAX = 200;
export const SERVINGS_MAX = 50;
export const EATERS_MAX = 20;
