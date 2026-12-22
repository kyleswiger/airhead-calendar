import type { Realm } from "../api";
import type { ImportConfig } from "../types";

/**
 * Where calendar import may appear at all.
 *
 * It fetches links and runs a model on what it finds, and anyone on the
 * internet can open the public demo, so it is for the signed-in family only
 * (the server refuses it on the demo realm as well). Fixture mode shows it
 * because everything is simulated there. Takes `fixture` as an argument, not
 * an import, so a test can call it.
 */
export function importAllowed(realm: Realm, fixture: boolean): boolean {
  return fixture || realm === "family";
}

/**
 * Whether the ways in (attach button, "ready to review" banner) are offered.
 * The code ships before its infrastructure, so the server has to say it is set up.
 */
export function importOffered(realm: Realm, fixture: boolean, config: ImportConfig | null): boolean {
  return importAllowed(realm, fixture) && config !== null && config.enabled;
}
