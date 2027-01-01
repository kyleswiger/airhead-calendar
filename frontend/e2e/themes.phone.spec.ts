/**
 * Color themes on the phone (`docs/THEMES-CONTRACT.md`): the picker, what it
 * stores, and the colors themselves. The kitchen display's side, and the
 * script that runs before first paint, are in `themes.kiosk.spec.ts`.
 */

import type { Page } from "@playwright/test";

import { DEFAULT_THEME, THEMES, type ThemeId } from "../src/theme/themes";
import { ApiMode, box, expect, horizontalOverflow, overlaps, setVisualViewportHeight, sized, test } from "./helpers";

const BASE = "http://localhost:4173";

const entry = (page: Page) => page.getByRole("button", { name: "Settings", exact: true });
const sheet = (page: Page) => page.getByRole("dialog", { name: "Settings" });
const done = (page: Page) => sheet(page).getByRole("button", { name: "Done" });
const swatches = (page: Page) => sheet(page).getByRole("group", { name: "Theme" }).getByRole("button");
const swatch = (page: Page, label: string) =>
  sheet(page).getByRole("group", { name: "Theme" }).getByRole("button", { name: label, exact: true });
const current = (page: Page) => sheet(page).getByRole("button", { pressed: true });

async function open(page: Page, path = "/"): Promise<void> {
  await page.goto(path);
  await expect(page.locator(".phone")).toBeVisible();
  await expect(page.locator(".ph-glance__rows, .ph-glance__note").first()).toBeAttached();
}

async function openSheet(page: Page): Promise<void> {
  await entry(page).tap();
  await expect(sheet(page)).toBeVisible();
}

const stored = (page: Page) => page.evaluate(() => window.localStorage.getItem("airhead.theme"));

/** What is on the screen, not what was asked for. */
async function look(page: Page) {
  return page.evaluate(() => ({
    theme: document.documentElement.dataset["theme"],
    page: getComputedStyle(document.body).backgroundColor,
    shell: getComputedStyle(document.querySelector(".phone") ?? document.body).backgroundColor,
    scheme: getComputedStyle(document.documentElement).colorScheme,
    bar: document.querySelector('meta[name="theme-color"]')?.getAttribute("content"),
  }));
}

const TODAYS_LOOK = {
  theme: "dark",
  page: "rgb(18, 20, 26)",
  shell: "rgb(18, 20, 26)",
  scheme: "dark",
  bar: "#12141a",
};

/** The theme's variables, as the browser resolves them from `themes.css`. */
async function palette(page: Page, theme: ThemeId): Promise<Record<string, string>> {
  return page.evaluate((id) => {
    const el = document.createElement("div");
    el.dataset["themeSwatch"] = id;
    document.body.append(el);
    const style = getComputedStyle(el);
    const names = [
      "--theme-bar", "--bg", "--fg", "--muted", "--line", "--surface", "--surface-hi", "--warn", "--danger", "--ok",
      "--track", "--track-week", "--more", "--scrim", "--shadow", "--danger-hover", "--danger-tint",
    ];
    // The build writes 0.5 as .5.
    const read = (name: string) => style.getPropertyValue(name).trim().replace(/(^|[ ,(])\./g, "$10.");
    const values = Object.fromEntries(names.map((name) => [name, read(name)]));
    values["color-scheme"] = style.colorScheme;
    el.remove();
    return values;
  }, theme);
}

/* ------------------------------------------------------------- picking -- */

test("no stored choice is today's look, and nothing is stored", async ({ page }) => {
  await open(page);
  expect(await look(page)).toEqual(TODAYS_LOOK);
  await openSheet(page);
  await expect(swatches(page)).toHaveCount(THEMES.length);
  for (const { label } of THEMES) await expect(swatch(page, label)).toBeVisible();
  await expect(swatch(page, "Dark")).toHaveAttribute("aria-pressed", "true");
  expect(await stored(page)).toBeNull();
});

test("a tap applies a theme at once, browser bar included, and a reload keeps it", async ({ page }) => {
  await open(page);
  await openSheet(page);
  for (const { id, label } of [...THEMES].reverse()) {
    await swatch(page, label).tap();
    await expect(current(page)).toHaveCount(1);
    await expect(current(page)).toHaveAccessibleName(label);
    const seen = await look(page);
    const colors = await palette(page, id);
    expect(seen.theme, label).toBe(id);
    expect(seen.bar, label).toBe(colors["--bg"]);
    expect(seen.scheme, label).toBe(colors["color-scheme"]);
    expect(await stored(page), label).toBe(id);
  }

  await swatch(page, "Light").tap();
  // The tap's click lands a moment after `tap()` returns; wait for it before reading colors.
  await expect(current(page)).toHaveAccessibleName("Light");
  await expect.poll(async () => (await look(page)).theme).toBe("light");
  // The theme switches at once, but a computed color can still read as the old one right after.
  await expect.poll(async () => (await look(page)).shell).not.toBe(TODAYS_LOOK.shell);
  const light = await look(page);
  expect(light.scheme).toBe("light");
  await page.reload();
  await expect(page.locator(".phone")).toBeVisible();
  expect(await look(page)).toEqual(light);
  await openSheet(page);
  await expect(swatch(page, "Light")).toHaveAttribute("aria-pressed", "true");
});

test("an unknown stored id is ignored", async ({ page }) => {
  await page.addInitScript(() => window.localStorage.setItem("airhead.theme", "neon"));
  await open(page);
  expect(await look(page)).toEqual(TODAYS_LOOK);
});

test("a ?theme= pin beats the stored choice, and picking a theme ends the pin", async ({ page }) => {
  await open(page);
  await page.evaluate(() => window.localStorage.setItem("airhead.theme", "forest"));
  await open(page, "/?tab=agenda&theme=sand");
  expect((await look(page)).theme).toBe("sand");
  expect(await stored(page)).toBe("forest");

  await openSheet(page);
  await expect(swatch(page, "Sand")).toHaveAttribute("aria-pressed", "true");
  await swatch(page, "Midnight").tap();
  await expect.poll(async () => (await look(page)).theme).toBe("midnight");
  expect(new URL(page.url()).search).toBe("?tab=agenda");
  await page.reload();
  await expect(page.locator(".phone")).toBeVisible();
  expect((await look(page)).theme).toBe("midnight");
});

test("where storage is blocked, a theme still applies until the page closes", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    const refuse = () => {
      throw new DOMException("blocked", "SecurityError");
    };
    Object.assign(Storage.prototype, { getItem: refuse, setItem: refuse, removeItem: refuse });
  });
  await open(page);
  expect(await look(page)).toEqual(TODAYS_LOOK);
  await openSheet(page);
  await swatch(page, "Forest").tap();
  await expect.poll(async () => (await look(page)).theme).toBe("forest");
  expect(errors).toEqual([]);
});

/* ----------------------------------------------------------- the sheet -- */

test("Escape and Done close the sheet and give focus back; Escape leaves the tab alone", async ({ page }) => {
  await open(page, "/?tab=routines");
  for (const close of [() => page.keyboard.press("Escape"), () => done(page).tap()]) {
    await openSheet(page);
    await expect(page.locator(".ph-shell")).toHaveAttribute("inert", "");
    await close();
    await expect(sheet(page)).toHaveCount(0);
    await expect(page.locator(".ph-shell")).not.toHaveAttribute("inert");
    await expect(entry(page)).toBeFocused();
    await expect(page.locator(".rtn-list")).toBeVisible();
  }
});

test("focus stays inside the sheet, both ways round", async ({ page }) => {
  await open(page);
  await openSheet(page);
  await expect(sheet(page)).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(swatch(page, "Sand")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(done(page)).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(swatch(page, "Dark")).toBeFocused();
});

test("the public demo has settings, and no feedback beside it", async ({ page }) => {
  await new ApiMode().install(page, "demo", BASE);
  await page.goto("/");
  await page.getByRole("button", { name: "View the demo" }).tap();
  await expect(page.locator(".phone")).toBeVisible();
  await openSheet(page);
  await swatch(page, "Sand").tap();
  await done(page).tap();
  expect((await look(page)).theme).toBe("sand");
});

test("the sign-in screen on a phone has the chosen theme too", async ({ page }) => {
  await new ApiMode().install(page, "demo", BASE);
  await page.addInitScript(() => window.localStorage.setItem("airhead.theme", "light"));
  await page.goto("/");
  await expect(page.locator(".launch")).toBeVisible();
  expect((await look(page)).theme).toBe("light");
});

for (const size of [
  { width: 360, height: 740 },
  { width: 390, height: 844 },
  { width: 844, height: 390 },
]) {
  test.describe(`at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("the header holds both buttons, and the sheet fits", async ({ page }) => {
      // The fullest header there is: signed in, with the offline note.
      const api = new ApiMode();
      await api.install(page, "family", BASE);
      await open(page);
      api.agendaDown = true;
      await page.reload();
      await expect(page.locator(".ph-head .status--stale")).toBeVisible();

      const b = await box(entry(page));
      expect(Math.min(b.width, b.height)).toBeGreaterThanOrEqual(44);
      for (const other of await page
        .locator(".ph-head__feedback, .ph-head .session__btn, .ph-head__date, .ph-head .status")
        .all()) {
        expect(overlaps(b, await box(other)), `overlaps ${await other.textContent()}`).toBe(false);
      }
      expect(await horizontalOverflow(page)).toEqual([]);

      await openSheet(page);
      expect(await horizontalOverflow(page)).toEqual([]);
      for (const button of await sheet(page).getByRole("button").all()) {
        await button.scrollIntoViewIfNeeded();
        await expect(button).toBeInViewport({ ratio: 1 });
        const at = await box(button);
        expect(Math.min(at.width, at.height)).toBeGreaterThanOrEqual(44);
      }
    });
  });
}

test("with the keyboard up the button is out of the way", async ({ page }) => {
  await open(page);
  await page.locator("#ph-chat-input").focus();
  await setVisualViewportHeight(page, 420);
  await expect(entry(page)).toBeHidden();
});

/* ---------------------------------------------------------- the colors -- */

/** WCAG 2 contrast between two `#rrggbb` colors. */
function contrast(a: string, b: string): number {
  const luminance = (hex: string) => {
    if (!/^#[0-9a-f]{6}$/.test(hex)) throw new Error(`not #rrggbb: "${hex}"`);
    const [r, g, bl] = [1, 3, 5].map((i) => {
      const c = parseInt(hex.slice(i, i + 2), 16) / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    }) as [number, number, number];
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

const TEXT_ON: readonly (readonly [text: string, on: string])[] = [
  // The contract's four.
  ["--fg", "--bg"],
  ["--fg", "--surface"],
  ["--fg", "--surface-hi"],
  ["--muted", "--bg"],
  // Also drawn as text: captions on cards, the status colors, and chips filled with them.
  ["--muted", "--surface"],
  ["--muted", "--surface-hi"],
  ["--warn", "--bg"],
  ["--warn", "--surface-hi"],
  ["--danger", "--bg"],
  ["--danger", "--surface-hi"],
  ["--ok", "--bg"],
  ["--ok", "--surface-hi"],
];

test("contrast: text is at least 4.5:1 in every theme", async ({ page }) => {
  expect(contrast("#000000", "#ffffff")).toBeCloseTo(21);
  await open(page);
  const problems: string[] = [];
  for (const { id } of THEMES) {
    const colors = await palette(page, id);
    for (const [text, on] of TEXT_ON) {
      const ratio = contrast(colors[text] ?? "", colors[on] ?? "");
      if (ratio < 4.5) problems.push(`${id}: ${text} on ${on} is ${ratio.toFixed(2)}`);
    }
  }
  expect(problems).toEqual([]);
});

test("every theme sets every variable, and no two look the same", async ({ page }) => {
  await open(page);
  const backgrounds = new Set<string>();
  // Read from the rules themselves: a computed value would hide a gap behind the inherited one.
  const declared = (id: ThemeId) =>
    page.evaluate((selector) => {
      const names = Array.from(document.styleSheets)
        .flatMap((s) => Array.from(s.cssRules))
        .filter((rule) => rule instanceof CSSStyleRule)
        .filter((rule) => rule.selectorText.split(",").some((part) => part.trim() === selector))
        .flatMap((rule) => Array.from(rule.style));
      return names.sort();
    }, `html[data-theme="${id}"]`);
  const all = await declared(DEFAULT_THEME);
  expect(all).toContain("--bg");
  expect(all).toContain("color-scheme");
  for (const { id } of THEMES) {
    expect(await declared(id), id).toEqual(all);
    const colors = await palette(page, id);
    expect(colors["--theme-bar"], id).toBe(colors["--bg"]);
    backgrounds.add(colors["--bg"] ?? "");
  }
  expect(backgrounds.size).toBe(THEMES.length);
});

test("the default is the original palette, value for value", async ({ page }) => {
  expect(DEFAULT_THEME).toBe("dark");
  await open(page);
  expect(await palette(page, "dark")).toEqual({
    "color-scheme": "dark",
    "--theme-bar": "#12141a",
    "--bg": "#12141a",
    "--fg": "#f2f4f8",
    "--muted": "#8b93a7",
    "--line": "#262a35",
    "--surface": "#181b23",
    "--surface-hi": "#1f232d",
    "--warn": "#e0af68",
    "--danger": "#f7768e",
    "--ok": "#9ece6a",
    "--track": "rgba(242, 244, 248, 0.06)",
    "--track-week": "rgba(242, 244, 248, 0.05)",
    "--more": "rgba(242, 244, 248, 0.3)",
    "--scrim": "rgba(9, 10, 14, 0.55)",
    "--shadow": "rgba(0, 0, 0, 0.5)",
    "--danger-hover": "rgba(247, 118, 142, 0.14)",
    "--danger-tint": "rgba(247, 118, 142, 0.08)",
  });
});
