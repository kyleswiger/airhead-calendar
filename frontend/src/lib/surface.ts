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
const NARROW_QUERY = "(max-width: 899px)";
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

export function currentSurface(): Surface {
  if (pin !== null) return pin;
  const shortSide = Math.min(window.screen.width, window.screen.height);
  if (shortSide > 0 && shortSide <= PHONE_SHORT_SIDE_MAX) return "phone";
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
