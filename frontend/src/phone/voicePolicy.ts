import type { Realm } from "../api";

/**
 * Where the push-to-talk mic is offered.
 *
 * Browser speech recognition sends the audio to the browser vendor's speech
 * service (Google for Chrome, Apple for Safari); Airhead never sees or stores
 * it. Whether that is acceptable for the family household is the owner's
 * decision, so the mic is offered in the public demo only until "family" is
 * added here. The keyboard's own dictation key is unaffected either way.
 */
const VOICE_REALMS: readonly Realm[] = ["demo"];

export function voiceAllowed(realm: Realm): boolean {
  return VOICE_REALMS.includes(realm);
}
