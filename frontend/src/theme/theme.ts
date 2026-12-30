import type { Surface } from "../phone/contract";
import { DEFAULT_THEME, isTheme, type ThemeId } from "./themes";

/**
 * Which theme this device shows (docs/THEMES-CONTRACT.md).
 *
 * `?theme=<id>` in the address wins on any surface. Otherwise the choice made
 * in the phone's settings applies, but only to the phone shell: the kitchen
 * display is always the default, whatever is in its storage.
 *
 * The script in `index.html` answers the same question before first paint.
 * Change the rule in both places; `themes.*.spec.ts` compares them.
 */
const STORE_KEY = "airhead.theme";

function readPin(): ThemeId | null {
  const param = new URLSearchParams(window.location.search).get("theme");
  return isTheme(param) ? param : null;
}

function readChoice(): ThemeId | null {
  try {
    const stored = window.localStorage.getItem(STORE_KEY);
    return isTheme(stored) ? stored : null;
  } catch {
    return null;
  }
}

let pin = readPin();
/** Held here as well as in storage, so a choice still works where storage is blocked. */
let choice = readChoice();

function show(theme: ThemeId): void {
  const root = document.documentElement;
  root.dataset["theme"] = theme;
  const bar = getComputedStyle(root).getPropertyValue("--theme-bar").trim();
  if (bar !== "") document.querySelector('meta[name="theme-color"]')?.setAttribute("content", bar);
}

/** Called for the first shell and again whenever a window flips between shells. */
export function applyTheme(surface: Surface): void {
  show(pin ?? (surface === "phone" ? choice : null) ?? DEFAULT_THEME);
}

export function currentTheme(): ThemeId {
  const shown = document.documentElement.dataset["theme"];
  return isTheme(shown) ? shown : DEFAULT_THEME;
}

/**
 * The picker's tap. It ends a `?theme=` pin on this page, address included:
 * otherwise the tap would appear to do nothing, or be undone by a reload.
 */
export function chooseTheme(theme: ThemeId): void {
  choice = theme;
  try {
    window.localStorage.setItem(STORE_KEY, theme);
  } catch {
    // Lasts until the page is closed.
  }
  if (pin !== null) {
    pin = null;
    const url = new URL(window.location.href);
    url.searchParams.delete("theme");
    window.history.replaceState(window.history.state, "", url);
  }
  show(theme);
}
