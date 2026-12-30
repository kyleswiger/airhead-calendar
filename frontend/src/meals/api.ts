/**
 * The meal requests (`docs/MEALS-CONTRACT.md` § HTTP), through the shared
 * helpers in `src/api.ts`, which add the realm prefix and the headers. There is
 * no PUT: setting a dinner is a POST that creates or replaces it.
 */

import { ApiError, deleteRequest, postJson, request, sendJson, usingFixture } from "../api";
import { dateParts } from "../lib/format";
import { isRecord } from "../lib/parse";
import { fixtureDeleteMeal, fixtureListMeals, fixturePatchMeal, fixtureSetMeal } from "./fixture";
import type { Meal, MealPatch, SetMealBody } from "./types";

const MEALS = "/api/meals";

const mealPath = (date: string) => `${MEALS}/${encodeURIComponent(date)}`;

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asText(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

/** Null for a malformed record: losing one dinner beats breaking the screen. */
function parseMeal(value: unknown): Meal | null {
  if (!isRecord(value)) return null;
  const date = asText(value["date"]);
  const title = asText(value["title"]);
  if (date === null || dateParts(date) === null || title === null) return null;
  return {
    date,
    title,
    kind: value["kind"] === "leftover" ? "leftover" : "fresh",
    servings: asNumber(value["servings"]),
    eaters: asNumber(value["eaters"]),
    leftoverPortions: asNumber(value["leftoverPortions"]),
    leftoverFrom: asText(value["leftoverFrom"]),
    note: asText(value["note"]),
  };
}

function parseOne(value: unknown): Meal {
  const meal = parseMeal(value);
  if (meal === null) throw new ApiError("Unexpected meal response", "bad_response", 200);
  return meal;
}

/** `start` and `end` are inclusive, at most 31 days apart. */
export async function listMeals(start: string, end: string, signal?: AbortSignal): Promise<Meal[]> {
  if (usingFixture) return fixtureListMeals(start, end);
  const body = await request(`${MEALS}?${new URLSearchParams({ start, end }).toString()}`, signal);
  const raw = isRecord(body) ? body["meals"] : undefined;
  if (!Array.isArray(raw)) throw new ApiError("Unexpected meals response", "bad_response", 200);
  return raw.map(parseMeal).filter((meal): meal is Meal => meal !== null);
}

export async function setMeal(body: SetMealBody, signal?: AbortSignal): Promise<Meal> {
  if (usingFixture) return fixtureSetMeal(body);
  return parseOne(await postJson(MEALS, body, signal));
}

export async function patchMeal(date: string, patch: MealPatch, signal?: AbortSignal): Promise<Meal> {
  if (usingFixture) return fixturePatchMeal(date, patch);
  return parseOne(await sendJson("PATCH", mealPath(date), patch, signal));
}

export async function deleteMeal(date: string, signal?: AbortSignal): Promise<void> {
  if (usingFixture) return fixtureDeleteMeal(date);
  await deleteRequest(mealPath(date), signal);
}
