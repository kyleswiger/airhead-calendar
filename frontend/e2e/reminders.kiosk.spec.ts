/**
 * Reminders away from the phone: the kitchen display has none, and the service
 * worker itself, run here without a browser.
 */

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { runInNewContext } from "node:vm";

import type { Page } from "@playwright/test";

import { ApiMode, expect, test } from "./helpers";

const BASE = "http://localhost:4173";

test("the kitchen display has no reminders, asks nothing and registers no worker", async ({ page }) => {
  await page.addInitScript(() => {
    const seen: string[] = [];
    Object.defineProperty(window, "__seen", { value: seen });
    Object.defineProperty(navigator, "serviceWorker", {
      value: {
        register: () => {
          seen.push("register");
          return Promise.reject(new Error("no"));
        },
        getRegistration: () => {
          seen.push("getRegistration");
          return Promise.resolve(undefined);
        },
      },
    });
    window.Notification.requestPermission = () => {
      seen.push("requestPermission");
      return Promise.resolve("denied");
    };
  });
  const expectNone = async (p: Page) => {
    await expect(p.locator(".day")).toBeVisible();
    await p
      .getByRole("navigation", { name: "Day navigation" })
      .getByRole("button", { name: "Routines" })
      .click();
    await expect(p.getByRole("dialog", { name: "Routines" })).toBeVisible();
    await expect(p.getByText(/reminder/i)).toHaveCount(0);
    await expect(p.locator('[class^="ph-"]')).toHaveCount(0);
    expect(await p.evaluate(() => (window as unknown as { __seen: string[] }).__seen)).toEqual([]);
  };
  await page.goto("/");
  await expectNone(page);
  const api = new ApiMode();
  await api.install(page, "family", BASE);
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await expectNone(page);
  expect(api.requests.filter((r) => r.path.includes("/reminders"))).toEqual([]);
});

/* ------------------------------------------------------ service worker -- */

interface ShownNotification {
  title: string;
  options: { body: string; tag: string; data: { url: string } };
}

interface AppWindow {
  url: string;
  /** False: the worker does not control it, so it refuses to be navigated. */
  steerable?: boolean;
}

/** `public/sw.js` with a pretend browser around it. */
function worker(windows: AppWindow[] = []) {
  const listeners = new Map<string, (event: unknown) => void>();
  const shown: ShownNotification[] = [];
  const did: string[] = [];
  const self = {
    location: { origin: "https://calendar.example" },
    addEventListener: (type: string, listener: (event: unknown) => void) => listeners.set(type, listener),
    registration: {
      showNotification: (title: string, options: ShownNotification["options"]) => {
        shown.push({ title, options: structuredClone(options) });
        return Promise.resolve();
      },
    },
    clients: {
      claim: () => Promise.resolve(void did.push("claim")),
      matchAll: (query: unknown) => {
        expect(query).toEqual({ type: "window", includeUncontrolled: true });
        return Promise.resolve(
          windows.map(({ url, steerable }) => ({
            url,
            focus: () => Promise.resolve(void did.push(`focus ${url}`)),
            navigate: (to: string) => {
              if (steerable === false) return Promise.reject(new TypeError("not controlled"));
              return Promise.resolve(void did.push(`navigate ${to}`));
            },
          })),
        );
      },
      openWindow: (url: string) => Promise.resolve(void did.push(`open ${url}`)),
    },
  };
  runInNewContext(readFileSync(fileURLToPath(new URL("../public/sw.js", import.meta.url)), "utf8"), { self, URL });

  const fire = async (type: string, event: object): Promise<void> => {
    const waits: Promise<unknown>[] = [];
    listeners.get(type)?.({ ...event, waitUntil: (p: Promise<unknown>) => waits.push(p) });
    expect(waits, `${type} keeps the worker alive`).toHaveLength(1);
    await Promise.all(waits);
  };
  return {
    listeners,
    shown,
    did,
    push: (data: { json: () => unknown } | null) => fire("push", { data }),
    tap: (data: unknown) => fire("notificationclick", { notification: { data, close: () => did.push("close") } }),
  };
}

test("sw.js is served from the root and never answers a request", async ({ request }) => {
  const response = await request.get("/sw.js");
  expect(response.status()).toBe(200);
  expect(response.headers()["content-type"]).toContain("javascript");
  const source = await response.text();
  expect(source).toBe(readFileSync(fileURLToPath(new URL("../public/sw.js", import.meta.url)), "utf8"));
  expect(source).not.toMatch(/caches|onfetch|skipWaiting|importScripts/);
  expect([...worker().listeners.keys()].sort()).toEqual(["activate", "notificationclick", "push"]);
});

test("a push shows the contract's payload", async () => {
  const sw = worker();
  const payload = { title: "Airhead", body: "Furnace filter", tag: "routine-rtn_1", url: "/?tab=routines" };
  await sw.push({ json: () => payload });
  expect(sw.shown).toEqual([
    { title: "Airhead", options: { body: "Furnace filter", tag: "routine-rtn_1", data: { url: "/?tab=routines" } } },
  ]);
});

test("a missing or malformed push still shows something", async () => {
  const sw = worker();
  const generic = {
    title: "Airhead",
    options: { body: "Open the calendar to see what is due.", tag: "airhead", data: { url: "/" } },
  };
  const broken = {
    json: () => {
      throw new SyntaxError("not JSON");
    },
  };
  await sw.push(null);
  await sw.push(broken);
  for (const value of [null, 7, "text", [], {}, { title: 1, body: " ", tag: {}, url: 3 }]) {
    await sw.push({ json: () => value });
  }
  expect(sw.shown).toHaveLength(8);
  for (const notification of sw.shown) expect(notification).toEqual(generic);
});

test("tapping opens the app, or brings the open one there", async () => {
  const closed = worker();
  await closed.tap({ url: "/?tab=routines" });
  expect(closed.did).toEqual(["close", "open /?tab=routines"]);

  const elsewhere = worker([{ url: "https://calendar.example/" }, { url: "https://calendar.example/other" }]);
  await elsewhere.tap({ url: "/?tab=routines" });
  expect(elsewhere.did).toEqual(["close", "focus https://calendar.example/", "navigate /?tab=routines"]);

  const there = worker([{ url: "https://calendar.example/?tab=routines" }]);
  await there.tap({ url: "/?tab=routines" });
  expect(there.did).toEqual(["close", "focus https://calendar.example/?tab=routines"]);

  const stiff = worker([{ url: "https://calendar.example/", steerable: false }]);
  await stiff.tap({ url: "/?tab=routines" });
  expect(stiff.did).toEqual(["close", "focus https://calendar.example/"]);
});

test("only a path on this site is opened", async () => {
  for (const url of [
    "https://evil.example/",
    "//evil.example/",
    "/\\evil.example/",
    "javascript:alert(1)",
    "routines",
    "",
    null,
    { url: "/" },
  ]) {
    const sw = worker();
    await sw.tap({ url });
    expect(sw.did, String(url)).toEqual(["close", "open /"]);
  }
  const bare = worker();
  await bare.tap(undefined);
  expect(bare.did).toEqual(["close", "open /"]);
});
