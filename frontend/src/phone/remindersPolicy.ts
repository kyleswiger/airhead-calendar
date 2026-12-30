import type { Realm } from "../api";
import type { ReminderConfig } from "./remindersApi";

/**
 * Where routine reminders may appear at all.
 *
 * Turning them on stores a push address on the server, and anyone on the
 * internet can open the public demo, so they are for the signed-in family only
 * (the server refuses them on the demo realm as well). Fixture mode shows them
 * because everything is simulated there. Takes `fixture` as an argument, not
 * an import, so a test can call it.
 */
export function remindersAllowed(realm: Realm, fixture: boolean): boolean {
  return fixture || realm === "family";
}

/** The code ships before its infrastructure, so the server has to say it is set up. */
export function remindersOffered(realm: Realm, fixture: boolean, config: ReminderConfig | null): boolean {
  return remindersAllowed(realm, fixture) && config !== null && config.enabled;
}
