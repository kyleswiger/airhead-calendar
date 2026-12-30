import type { Realm } from "../api";

/**
 * Where personal task lists may appear at all.
 *
 * They are private to one family, and anyone on the internet can open the
 * public demo, so they are for the signed-in family only (the server refuses
 * them on the demo realm as well). Fixture mode shows them because everything
 * is simulated there. Takes `fixture` as an argument, not an import, so a test
 * can call it.
 */
export function tasksAllowed(realm: Realm, fixture: boolean): boolean {
  return fixture || realm === "family";
}
