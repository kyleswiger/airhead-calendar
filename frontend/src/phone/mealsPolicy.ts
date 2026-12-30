import type { Realm } from "../api";

/**
 * Where the dinner plan shows, on the phone and on the kitchen screen.
 *
 * Meals are for the signed-in family only (`docs/MEALS-CONTRACT.md`); the
 * server refuses them on the public demo as well. Where this is false nothing
 * about meals renders and nothing is requested. Fixture mode shows sample
 * dinners held in memory. Takes `fixture` as an argument, not an import, so a
 * test can call it.
 */
export function mealsAllowed(realm: Realm, fixture: boolean): boolean {
  return fixture || realm === "family";
}
