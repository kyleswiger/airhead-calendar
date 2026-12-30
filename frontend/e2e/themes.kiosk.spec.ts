/**
 * Color themes and the kitchen display (`docs/THEMES-CONTRACT.md`): a stored
 * choice never reaches it, `?theme=` does, and the script in `index.html` that
 * runs before first paint gives the same answer as the app.
 */

import type { Page } from "@playwright/test";

import { THEMES } from "../src/theme/themes";
import { expect, test } from "./helpers";

interface Look {
  theme: string | undefined;
  page: string;
  bar: string | null | undefined;
}

const look = (page: Page): Promise<Look> =>
  page.evaluate(() => ({
    theme: document.documentElement.dataset["theme"],
    page: getComputedStyle(document.body).backgroundColor,
    bar: document.querySelector('meta[name="theme-color"]')?.getAttribute("content"),
  }));

const TODAYS_LOOK: Look = { theme: "dark", page: "rgb(18, 20, 26)", bar: "#12141a" };

async function openKiosk(page: Page, path = "/"): Promise<void> {
  await page.goto(path);
  await expect(page.locator(".shell")).toBeVisible();
}

async function store(page: Page, values: Record<string, string>): Promise<void> {
  await page.evaluate((entries) => {
    window.localStorage.clear();
    for (const [key, value] of Object.entries(entries)) window.localStorage.setItem(key, value);
  }, values);
}

test("the kitchen display ignores a stored choice and has no picker", async ({ page }) => {
  await openKiosk(page);
  expect(await look(page)).toEqual(TODAYS_LOOK);
  await store(page, { "airhead.theme": "light" });
  await openKiosk(page);
  expect(await look(page)).toEqual(TODAYS_LOOK);
  await expect(page.getByRole("button", { name: "Settings" })).toHaveCount(0);
});

test("?theme= pins a theme on the kitchen display and stores nothing; an unknown id is ignored", async ({ page }) => {
  await openKiosk(page, "/?theme=light");
  expect(await look(page)).toEqual({ theme: "light", page: "rgb(245, 246, 249)", bar: "#f5f6f9" });
  expect(await page.evaluate(() => window.localStorage.getItem("airhead.theme"))).toBeNull();
  await openKiosk(page);
  expect(await look(page)).toEqual(TODAYS_LOOK);
  for (const id of ["neon", "", "LIGHT", "constructor"]) {
    await openKiosk(page, `/?theme=${id}`);
    expect(await look(page), `"${id}"`).toEqual(TODAYS_LOOK);
  }
});

test("a window that flips between shells takes the stored theme to the phone shell only", async ({ page }) => {
  await openKiosk(page);
  await store(page, { "airhead.theme": "sand" });
  await openKiosk(page);
  expect(await look(page)).toEqual(TODAYS_LOOK);

  await page.setViewportSize({ width: 700, height: 800 });
  await expect(page.locator(".phone")).toBeVisible();
  expect(await look(page)).toMatchObject({ theme: "sand", bar: "#f4ecdd" });

  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.locator(".shell")).toBeVisible();
  expect(await look(page)).toEqual(TODAYS_LOOK);
});

test("a pinned theme survives the flip", async ({ page }) => {
  await openKiosk(page, "/?theme=forest");
  await page.setViewportSize({ width: 700, height: 800 });
  await expect(page.locator(".phone")).toBeVisible();
  expect((await look(page)).theme).toBe("forest");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.locator(".shell")).toBeVisible();
  expect((await look(page)).theme).toBe("forest");
});

/* ------------------------------------------------- before first paint -- */

type Case = [
  name: string,
  screen: [width: number, height: number],
  window: [width: number, height: number],
  path: string,
  storage: Record<string, string>,
  shell: "kiosk" | "phone",
  theme: string,
];

const LIGHT = { "airhead.theme": "light" };
const CASES: Case[] = [
  ["nothing stored, phone", [390, 844], [390, 844], "/", {}, "phone", "dark"],
  ["phone", [390, 844], [390, 844], "/", LIGHT, "phone", "light"],
  ["phone on its side", [844, 390], [844, 390], "/", LIGHT, "phone", "light"],
  ["a big phone on its side, wider than 900", [932, 430], [932, 430], "/", LIGHT, "phone", "light"],
  ["wall display", [1280, 800], [1280, 800], "/", LIGHT, "kiosk", "dark"],
  ["wall display with the keyboard up", [1280, 800], [1280, 300], "/", LIGHT, "kiosk", "dark"],
  ["just wide enough for the kiosk", [1280, 800], [900, 800], "/", LIGHT, "kiosk", "dark"],
  ["just too narrow for it", [1280, 800], [899, 800], "/", LIGHT, "phone", "light"],
  ["kiosk pinned in the address", [390, 844], [390, 844], "/?surface=kiosk", LIGHT, "kiosk", "dark"],
  ["phone pinned in the address", [1280, 800], [1280, 800], "/?surface=phone", LIGHT, "phone", "light"],
  ["kiosk pinned in storage", [390, 844], [390, 844], "/", { ...LIGHT, "airhead.surface": "kiosk" }, "kiosk", "dark"],
  ["phone pinned in storage", [1280, 800], [1280, 800], "/", { ...LIGHT, "airhead.surface": "phone" }, "phone", "light"],
  ["pin cleared", [1280, 800], [1280, 800], "/?surface=auto", { ...LIGHT, "airhead.surface": "phone" }, "kiosk", "dark"],
  ["nonsense surface", [1280, 800], [1280, 800], "/?surface=tv", { ...LIGHT, "airhead.surface": "tv" }, "kiosk", "dark"],
  ["theme pinned on the kiosk", [1280, 800], [1280, 800], "/?theme=sand", LIGHT, "kiosk", "sand"],
  ["theme pinned on the phone", [390, 844], [390, 844], "/?theme=sand", LIGHT, "phone", "sand"],
  ["unknown theme pinned on the phone", [390, 844], [390, 844], "/?theme=neon", LIGHT, "phone", "light"],
];

test("the script before first paint and the app agree, on theme and on shell", async ({ page }) => {
  test.setTimeout(60_000);
  const cdp = await page.context().newCDPSession(page);
  let appBlocked = false;
  await page.route("**/assets/*.js", (route) => (appBlocked ? route.abort() : route.fallback()));
  await openKiosk(page);

  for (const [name, [screenWidth, screenHeight], [width, height], path, storage, shell, theme] of CASES) {
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width, height, screenWidth, screenHeight, deviceScaleFactor: 1, mobile: false,
    });
    // Without the bundle, whatever is on <html> was put there by the script alone.
    await store(page, storage);
    appBlocked = true;
    await page.goto(path);
    await expect(page.locator("#root"), name).toBeEmpty();
    const before = await look(page);
    expect(before.theme, `${name}: before first paint`).toBe(theme);

    await store(page, storage);
    appBlocked = false;
    await page.goto(path);
    await expect(page.locator(shell === "kiosk" ? ".shell" : ".phone"), name).toBeVisible();
    expect(await look(page), `${name}: once the app is up`).toEqual(before);
  }
});

test("the script knows every theme, and its browser-bar color", async ({ page }) => {
  await page.route("**/assets/*.js", (route) => route.abort());
  const bars = new Set<string>();
  for (const { id } of THEMES) {
    await page.goto(`/?theme=${id}`);
    const seen = await look(page);
    expect(seen.theme).toBe(id);
    bars.add(seen.bar ?? "");
  }
  expect(bars.size).toBe(THEMES.length);
});

test("storage that refuses to answer means the default, and no error", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    const refuse = () => {
      throw new DOMException("blocked", "SecurityError");
    };
    Object.assign(Storage.prototype, { getItem: refuse, setItem: refuse, removeItem: refuse });
  });
  // `surface.ts` drops a pin it cannot store; the script has to drop it too.
  await openKiosk(page, "/?surface=phone");
  expect(await look(page)).toEqual(TODAYS_LOOK);
  expect(errors).toEqual([]);
});
