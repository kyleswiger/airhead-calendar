import type { Realm } from "../api";

/**
 * Where the feedback form is offered.
 *
 * Feedback sends email to a person, and anyone on the internet can open the
 * public demo, so it is for the signed-in family only (the server refuses it
 * on the demo realm as well). Fixture mode shows it because nothing is sent
 * there. Takes `fixture` as an argument, not an import, so a test can call it.
 */
export function feedbackAllowed(realm: Realm, fixture: boolean): boolean {
  return fixture || realm === "family";
}
