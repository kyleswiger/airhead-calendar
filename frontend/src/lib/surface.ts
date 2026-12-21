import { useSyncExternalStore } from "react";

import type { Surface } from "../phone/contract";

/**
 * Which shell to render: the kitchen display or the phone.
 *
 * A device is a phone when its *screen's* short side is phone-sized, or when
 * the window is narrower than any landscape wall display. Viewport height is
 * deliberately not part of the rule: an on-screen keyboard shrinks the height,
 * and the kitchen display must never flip to the phone shell mid-sentence.
 *
 * `?surface=kiosk` / `?surface=phone` pins the choice on this device (stored);
 * `?surface=auto` clears the pin.
 */
// "Not at least 900px" rather than "max-width: 899px": a fractional viewport
// (899.5px on a zoomed desktop) matches neither max-width: 899px nor min-width:
// 900px, and would fall through to the kiosk by accident.
const NARROW_QUERY = "not all and (min-width: 900px)";
const PHONE_SHORT_SIDE_MAX = 500;
const STORE_KEY = "airhead.surface";

function isSurface(value: string | null): value is Surface {
  return value === "phone" || value === "kiosk";
}

function readPin(): Surface | null {
  try {
    const param = new URLSearchParams(window.location.search).get("surface");
    if (param === "auto") {
      window.localStorage.removeItem(STORE_KEY);
      return null;
    }
    if (isSurface(param)) {
      window.localStorage.setItem(STORE_KEY, param);
      return param;
    }
    const stored = window.localStorage.getItem(STORE_KEY);
    return isSurface(stored) ? stored : null;
  } catch {
    return null;
  }
}

const pin: Surface | null = readPin();

/**
 * Read once, at load. A screen does not change size while a page is open (a
 * rotation swaps the sides, the short one stays short), and reading it once
 * means nothing that happens later can move the wall display onto this branch.
 */
const phoneSizedScreen: boolean = (() => {
  const shortSide = Math.min(window.screen.width, window.screen.height);
  return shortSide > 0 && shortSide <= PHONE_SHORT_SIDE_MAX;
})();

export function currentSurface(): Surface {
  if (pin !== null) return pin;
  if (phoneSizedScreen) return "phone";
  return window.matchMedia(NARROW_QUERY).matches ? "phone" : "kiosk";
}

function subscribe(onChange: () => void): () => void {
  const query = window.matchMedia(NARROW_QUERY);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

export function useSurface(): Surface {
  return useSyncExternalStore(subscribe, currentSurface);
}

/**
 * The web app manifest makes the site installable, which is right for a phone
 * and wrong for the wall display: an install banner across the kitchen screen
 * is a stray tap away from turning the kiosk into something else. Chromium
 * asks first (`beforeinstallprompt`); on the kiosk the answer is no. Safari
 * never prompts, and on a phone the browser's own prompt is left alone.
 */
export function guardInstallPrompt(): void {
  window.addEventListener("beforeinstallprompt", (event) => {
    if (currentSurface() === "kiosk") event.preventDefault();
  });
}
