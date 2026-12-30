import { useCallback, useEffect, useMemo, useState } from "react";

import { deleteMeal, listMeals, patchMeal, setMeal } from "./api";
import type { MealIndex } from "./format";
import type { Meal, MealPatch, SetMealBody } from "./types";

const REFRESH_MS = 5 * 60_000;
/** The API answers within 30 s or not at all; a dead connection may never say so. */
const WRITE_TIMEOUT_MS = 35_000;

export interface MealsState {
  /** The dinners we know of, by date. Empty where meals are not allowed. */
  meals: MealIndex;
  /**
   * Whether `date` was in the last range that loaded. Without that, a day
   * missing from `meals` may well have a dinner, and planning one would
   * silently replace it.
   */
  known: (date: string) => boolean;
  reload: () => void;
  /** The writes throw on failure, so the sheet can show why next to the button. */
  set: (body: SetMealBody) => Promise<void>;
  patch: (date: string, patch: MealPatch) => Promise<void>;
  remove: (date: string) => Promise<void>;
}

interface Loaded {
  start: string;
  end: string;
  meals: MealIndex;
}

/**
 * The dinners of the visible days.
 *
 * A dinner line is optional decoration on the agenda, so a failed load is
 * silent: whatever was there stays, or there is no line. Nothing is requested
 * while `allowed` is false (`phone/mealsPolicy.ts`).
 */
export function useMeals(allowed: boolean, start: string, end: string): MealsState {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    const run = async () => {
      try {
        const list = await listMeals(start, end, controller.signal);
        if (controller.signal.aborted) return;
        setLoaded({ start, end, meals: new Map(list.map((meal) => [meal.date, meal])) });
      } catch {
        // Quiet on purpose; the next refresh tries again.
      }
    };
    void run();
    const timer = window.setInterval(() => void run(), REFRESH_MS);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [allowed, start, end, nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);

  /** Shows a write at once, then asks the server again, also after a failure: it may have landed. */
  const write = useCallback(
    async (date: string, send: (signal: AbortSignal) => Promise<Meal | null>) => {
      const controller = new AbortController();
      const deadline = window.setTimeout(() => controller.abort(), WRITE_TIMEOUT_MS);
      try {
        const meal = await send(controller.signal);
        setLoaded((prev) => {
          if (prev === null) return prev;
          const meals = new Map(prev.meals);
          if (meal === null) meals.delete(date);
          else meals.set(date, meal);
          return { ...prev, meals };
        });
      } finally {
        window.clearTimeout(deadline);
        reload();
      }
    },
    [reload],
  );

  const set = useCallback((body: SetMealBody) => write(body.date, (signal) => setMeal(body, signal)), [write]);
  const patch = useCallback(
    (date: string, change: MealPatch) => write(date, (signal) => patchMeal(date, change, signal)),
    [write],
  );
  const remove = useCallback(
    (date: string) =>
      write(date, async (signal) => {
        await deleteMeal(date, signal);
        return null;
      }),
    [write],
  );

  return useMemo(
    () => ({
      meals: loaded?.meals ?? new Map<string, Meal>(),
      known: (date: string) => loaded !== null && date >= loaded.start && date <= loaded.end,
      reload,
      set,
      patch,
      remove,
    }),
    [loaded, reload, set, patch, remove],
  );
}
