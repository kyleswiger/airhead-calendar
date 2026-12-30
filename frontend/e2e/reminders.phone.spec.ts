/**
 * Routine push reminders (`docs/REMINDERS-CONTRACT.md`) on the phone.
 *
 * The bundle runs in API mode against `RemindersStub`, and the browser's push
 * support is a fake: nothing here can be subscribed to a real push service.
 * What the service worker does with a push is in `reminders.kiosk.spec.ts`.
 */

import { createHash } from "node:crypto";

import type { Page, Route } from "@playwright/test";

import { remindersAllowed, remindersOffered } from "../src/phone/remindersPolicy";
import { ApiMode, type Deferred, deferred, expect, horizontalOverflow, sized, test, TODAY } from "./helpers";

const BASE = "http://localhost:4173";
const PREFIX = "/family/api/reminders";
/** An uncompressed P-256 point is 65 bytes, starting with 4. */
const KEY_BYTES = [4, ...Array.from({ length: 64 }, (_, i) => 255 - i)];
const KEY = Buffer.from(KEY_BYTES).toString("base64url");
const ENDPOINT = "https://web.push.apple.com/placeholder-device";
const DEVICE_ID = `ps_${createHash("sha256").update(ENDPOINT).digest("hex").slice(0, 16)}`;

const SETTINGS = {
  enabled: true,
  schoolDays: [1, 2, 3, 4, 5],
  schoolDayTime: "17:00",
  otherDayTime: "10:00",
  noSchoolDates: ["2026-10-12"],
};

/* -------------------------------------------------------------- server -- */

interface Call {
  route: string;
  member: string | undefined;
  body: unknown;
}

class RemindersStub {
  readonly calls: Call[] = [];
  enabled = true;
  canEditSettings = true;
  settings = SETTINGS;
  subscriptions: { subscriptionId: string; label: string | null; createdAt: string }[] = [];
  /** Statuses to fail the next calls to a route with, by route name. */
  readonly failures = new Map<string, number[]>();
  hold: Deferred | null = null;

  async install(page: Page): Promise<void> {
    await page.route(`**${PREFIX}/**`, (route) => this.handle(route));
  }

  fail(route: string, ...statuses: number[]): void {
    this.failures.set(route, statuses);
  }

  /** Everything asked for but the config. */
  writes(): string[] {
    return this.calls.map((c) => c.route).filter((r) => r !== "GET /config");
  }

  last(route: string): Call | undefined {
    return this.calls.filter((c) => c.route === route).at(-1);
  }

  private async handle(route: Route): Promise<void> {
    const request = route.request();
    const name = `${request.method()} ${new URL(request.url()).pathname.slice(PREFIX.length)}`;
    this.calls.push({
      route: name,
      member: request.headers()["x-airhead-member"],
      body: request.postDataJSON() as unknown,
    });
    if (this.hold !== null) await this.hold.promise;
    const failure = this.failures.get(name)?.shift();
    if (failure !== undefined) {
      return route.fulfill({ status: failure, json: { error: { code: "stubbed", message: "The stub says no." } } });
    }
    switch (name) {
      case "GET /config":
        return route.fulfill({
          json: {
            enabled: this.enabled,
            vapidPublicKey: this.enabled ? KEY : null,
            settings: this.settings,
            canEditSettings: this.canEditSettings,
            subscriptions: this.subscriptions,
          },
        });
      case "POST /subscriptions":
        return route.fulfill({ status: 201, json: { subscriptionId: DEVICE_ID } });
      case `DELETE /subscriptions/${DEVICE_ID}`:
        return route.fulfill({ status: 204, body: "" });
      case `POST /subscriptions/${DEVICE_ID}/test`:
        return route.fulfill({ status: 202, json: {} });
      case "PATCH /settings":
        this.settings = { ...this.settings, ...(request.postDataJSON() as Partial<typeof SETTINGS>) };
        return route.fulfill({ json: this.settings });
      default:
        return route.fallback();
    }
  }
}

/* ------------------------------------------------------------- browser -- */

interface FakeOptions {
  permission: NotificationPermission;
  /** What the person answers when asked. */
  answer: NotificationPermission;
  /** The browser is already subscribed, with this server key. */
  subscribedWith: number[] | null;
  endpoint: string;
}

interface FakePush {
  permission: NotificationPermission;
  asked: number;
  registered: unknown[];
  subscribed: { userVisibleOnly: unknown; key: number[] }[];
  active: boolean;
}

/** Fakes service workers, push and notification permission before the page loads. */
async function fakePush(page: Page, options: Partial<FakeOptions> = {}): Promise<void> {
  const all: FakeOptions = {
    permission: "default",
    answer: "granted",
    subscribedWith: null,
    endpoint: ENDPOINT,
    ...options,
  };
  await page.addInitScript((opts: FakeOptions) => {
    const log = {
      permission: opts.permission,
      asked: 0,
      registered: [] as unknown[],
      subscribed: [] as { userVisibleOnly: unknown; key: number[] }[],
      active: opts.subscribedWith !== null,
    };
    const make = (key: Uint8Array) => ({
      endpoint: opts.endpoint,
      options: { userVisibleOnly: true, applicationServerKey: key.buffer },
      toJSON: () => ({ endpoint: opts.endpoint, expirationTime: null, keys: { p256dh: "p256dh-value", auth: "auth-value" } }),
      unsubscribe: () => {
        log.active = false;
        current = null;
        return Promise.resolve(true);
      },
    });
    let current: ReturnType<typeof make> | null =
      opts.subscribedWith === null ? null : make(Uint8Array.from(opts.subscribedWith));
    const pushManager = {
      getSubscription: () => Promise.resolve(current),
      subscribe: (init: { userVisibleOnly: unknown; applicationServerKey: Uint8Array }) => {
        if (log.permission !== "granted") return Promise.reject(new DOMException("denied", "NotAllowedError"));
        if (current !== null) return Promise.reject(new DOMException("another key", "InvalidStateError"));
        log.subscribed.push({ userVisibleOnly: init.userVisibleOnly, key: Array.from(init.applicationServerKey) });
        log.active = true;
        current = make(init.applicationServerKey);
        return Promise.resolve(current);
      },
    };
    const registration = { pushManager };
    let registered = opts.subscribedWith !== null;
    const define = (target: object, name: string, value: unknown) =>
      Object.defineProperty(target, name, { configurable: true, value });
    define(navigator, "serviceWorker", {
      register: (...args: unknown[]) => {
        log.registered.push(args);
        registered = true;
        return Promise.resolve(registration);
      },
      getRegistration: () => Promise.resolve(registered ? registration : undefined),
      ready: Promise.resolve(registration),
      addEventListener: () => {},
      removeEventListener: () => {},
    });
    define(window, "PushManager", class {});
    define(
      window,
      "Notification",
      class {
        static get permission() {
          return log.permission;
        }
        static requestPermission() {
          log.asked += 1;
          log.permission = opts.answer;
          return Promise.resolve(opts.answer);
        }
      },
    );
    define(window, "__push", log);
  }, all);
}

const pushLog = (page: Page) =>
  page.evaluate(() => {
    const log = (window as unknown as { __push: FakePush }).__push;
    return { ...log };
  });

/* --------------------------------------------------------------- page -- */

const card = (page: Page) => page.getByRole("region", { name: "Reminders" });
const toggle = (page: Page) => card(page).getByRole("button", { name: /^Reminders/ });
const turnOn = (page: Page) => card(page).getByRole("button", { name: "Turn on reminders on this device" });
const turnOff = (page: Page) => card(page).getByRole("button", { name: "Turn off" });
const sendTest = (page: Page) => card(page).getByRole("button", { name: "Send a test" });
const settings = (page: Page) => card(page).getByRole("group", { name: "For the whole family" });
const save = (page: Page) => card(page).getByRole("button", { name: "Save settings" });

async function openRoutines(page: Page): Promise<void> {
  await page.goto("/?tab=routines");
  await expect(page.getByRole("dialog", { name: "Routines" })).toBeVisible();
}

/** Signed in as Alex, on the Routines tab, with the card open. */
async function openCard(page: Page, stub = new RemindersStub()): Promise<RemindersStub> {
  await new ApiMode().install(page, "family", BASE);
  await stub.install(page);
  await openRoutines(page);
  await toggle(page).tap();
  await expect(toggle(page)).toHaveAttribute("aria-expanded", "true");
  return stub;
}

const filed = { subscriptionId: DEVICE_ID, label: "iPhone", createdAt: "2026-09-01T12:00:00Z" };

/* ------------------------------------------------------- where it shows -- */

test("policy: family and fixture mode, never the public demo, and only once it is set up", () => {
  const config = { enabled: true, vapidPublicKey: KEY, settings: SETTINGS, canEditSettings: true, subscriptions: [] };
  expect(remindersAllowed("family", false)).toBe(true);
  expect(remindersAllowed("demo", true)).toBe(true);
  expect(remindersAllowed("demo", false)).toBe(false);
  expect(remindersOffered("family", false, config)).toBe(true);
  expect(remindersOffered("family", false, { ...config, enabled: false })).toBe(false);
  expect(remindersOffered("family", false, null)).toBe(false);
  expect(remindersOffered("demo", false, config)).toBe(false);
});

test("the public demo has no card and asks nothing", async ({ page }) => {
  await fakePush(page);
  const api = new ApiMode();
  await api.install(page, "demo", BASE);
  await page.goto("/?tab=routines");
  await page.getByRole("button", { name: "View the demo" }).tap();
  await expect(page.getByRole("dialog", { name: "Routines" })).toBeVisible();
  await expect.poll(() => api.count("GET", "/api/routines")).toBeGreaterThan(0);
  await page.waitForTimeout(300);
  await expect(card(page)).toHaveCount(0);
  expect(api.requests.filter((r) => r.path.includes("/reminders"))).toEqual([]);
  expect(await pushLog(page)).toMatchObject({ asked: 0, registered: [] });
});

for (const [name, prepare] of [
  ["not set up", (stub: RemindersStub) => void (stub.enabled = false)],
  ["not there yet", (stub: RemindersStub) => stub.fail("GET /config", 404)],
] as const) {
  test(`no card while the server says it is ${name}`, async ({ page }) => {
    await fakePush(page);
    const stub = new RemindersStub();
    prepare(stub);
    await new ApiMode().install(page, "family", BASE);
    await stub.install(page);
    const answered = page.waitForResponse(`**${PREFIX}/config`);
    await openRoutines(page);
    await answered;
    await page.waitForTimeout(300);
    await expect(card(page)).toHaveCount(0);
    expect(stub.writes()).toEqual([]);
    expect(await pushLog(page)).toMatchObject({ asked: 0, registered: [] });
  });
}

test("closed by default, first in the routines, and looking asks for nothing", async ({ page }) => {
  await fakePush(page);
  const stub = new RemindersStub();
  await new ApiMode().install(page, "family", BASE);
  await stub.install(page);
  await openRoutines(page);
  await expect(toggle(page)).toHaveAttribute("aria-expanded", "false");
  await expect(toggle(page)).toContainText("Off");
  await expect(turnOn(page)).toBeHidden();
  await expect(page.getByRole("dialog", { name: "Routines" }).locator(".routines__body > :first-child")).toHaveAccessibleName(
    "Reminders",
  );
  await toggle(page).tap();
  await expect(card(page)).toContainText("Reminders for Alex on this device");
  await expect(card(page)).toContainText("only the routine’s name");
  await expect(card(page)).toContainText("A watch shows it too when it mirrors the phone");
  expect(await pushLog(page)).toMatchObject({ asked: 0, registered: [], subscribed: [] });
  expect(stub.writes()).toEqual([]);
});

/* --------------------------------------------------------- this device -- */

test.describe("on an iPhone", () => {
  test.use({
    userAgent:
      "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148",
  });

  test("turning on asks, registers, subscribes with the server's key and files this device", async ({ page }) => {
    await fakePush(page);
    const stub = await openCard(page);
    await turnOn(page).tap();
    await expect(turnOff(page)).toBeVisible();
    await expect(toggle(page)).toContainText("On");
    expect(await pushLog(page)).toEqual({
      permission: "granted",
      asked: 1,
      registered: [["/sw.js", { updateViaCache: "none" }]],
      subscribed: [{ userVisibleOnly: true, key: KEY_BYTES }],
      active: true,
    });
    expect(stub.writes()).toEqual(["POST /subscriptions"]);
    expect(stub.last("POST /subscriptions")).toEqual({
      route: "POST /subscriptions",
      member: "mem_alex",
      body: { endpoint: ENDPOINT, keys: { p256dh: "p256dh-value", auth: "auth-value" }, label: "iPhone" },
    });
  });
});

test("the server refuses the device: it is unsubscribed again and says so", async ({ page }) => {
  await fakePush(page);
  const stub = await openCard(page);
  stub.fail("POST /subscriptions", 500);
  await turnOn(page).tap();
  await expect(card(page).getByText("Reminders weren’t turned on. Something went wrong.")).toBeVisible();
  await expect(turnOn(page)).toBeVisible();
  await expect(toggle(page)).toContainText("Off");
  expect((await pushLog(page)).active).toBe(false);
  // And it can be tried again.
  await turnOn(page).tap();
  await expect(turnOff(page)).toBeVisible();
  expect((await pushLog(page)).active).toBe(true);
});

test("another member's device reads as off, and a failed attempt leaves theirs alone", async ({ page }) => {
  await fakePush(page, { permission: "granted", subscribedWith: KEY_BYTES });
  const stub = await openCard(page); // The browser is subscribed, but not for Alex.
  await expect(toggle(page)).toContainText("Off");
  stub.fail("POST /subscriptions", 500);
  await turnOn(page).tap();
  await expect(card(page).getByText("Reminders weren’t turned on.")).toBeVisible();
  expect(await pushLog(page)).toMatchObject({ active: true, subscribed: [] });
});

test("a subscription made with an older server key is replaced", async ({ page }) => {
  await fakePush(page, { permission: "granted", subscribedWith: [4, 1, 2, 3] });
  const stub = new RemindersStub();
  stub.subscriptions = [filed];
  await openCard(page, stub);
  await expect(toggle(page)).toContainText("Off");
  await turnOn(page).tap();
  await expect(turnOff(page)).toBeVisible();
  expect((await pushLog(page)).subscribed).toEqual([{ userVisibleOnly: true, key: KEY_BYTES }]);
});

test("leaving the tab before it is done files nothing", async ({ page }) => {
  await fakePush(page);
  const stub = await openCard(page);
  await page.evaluate(() => {
    const real = window.Notification.requestPermission.bind(window.Notification);
    window.Notification.requestPermission = async () => {
      await new Promise((resolve) => setTimeout(resolve, 400));
      return real();
    };
  });
  await turnOn(page).tap();
  await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Ask/ }).tap();
  await expect(card(page)).toHaveCount(0);
  await expect.poll(async () => (await pushLog(page)).subscribed.length).toBe(1);
  await expect.poll(async () => (await pushLog(page)).active).toBe(false);
  expect(stub.writes()).toEqual([]);
});

test("turning off removes it from the server, then from the browser", async ({ page }) => {
  await fakePush(page, { permission: "granted", subscribedWith: KEY_BYTES });
  const stub = new RemindersStub();
  stub.subscriptions = [filed];
  await openCard(page, stub);
  await expect(toggle(page)).toContainText("On");

  stub.fail(`DELETE /subscriptions/${DEVICE_ID}`, 500);
  await turnOff(page).tap();
  await expect(card(page).getByText("Reminders are still on.")).toBeVisible();
  expect((await pushLog(page)).active).toBe(true);

  await turnOff(page).tap();
  await expect(turnOn(page)).toBeVisible();
  await expect(toggle(page)).toContainText("Off");
  expect(await pushLog(page)).toMatchObject({ active: false, asked: 0, registered: [] });
  expect(stub.writes()).toEqual([`DELETE /subscriptions/${DEVICE_ID}`, `DELETE /subscriptions/${DEVICE_ID}`]);
});

test("a test reminder: on its way, the daily limit, and a device the server dropped", async ({ page }) => {
  await fakePush(page, { permission: "granted", subscribedWith: KEY_BYTES });
  const stub = new RemindersStub();
  stub.subscriptions = [filed];
  await openCard(page, stub);
  const route = `POST /subscriptions/${DEVICE_ID}/test`;

  await sendTest(page).tap();
  await expect(card(page).getByText("A test is on its way.")).toBeVisible();
  expect(stub.last(route)).toEqual({ route, member: "mem_alex", body: null });

  stub.fail(route, 429, 404);
  await sendTest(page).tap();
  await expect(card(page).getByText("Try again tomorrow.")).toBeVisible();
  await expect(sendTest(page)).toBeVisible();

  await sendTest(page).tap();
  await expect(card(page).getByText("Turn reminders on again.")).toBeVisible();
  await expect(turnOn(page)).toBeVisible();
  expect((await pushLog(page)).active).toBe(false);
});

test("no push in this browser: how to get it on an iPhone or iPad, and no button", async ({ page }) => {
  await fakePush(page);
  await page.addInitScript(() => {
    Reflect.deleteProperty(window, "PushManager");
  });
  await openCard(page);
  await expect(toggle(page)).toContainText("Not available here");
  await expect(card(page)).toContainText("On an iPhone or iPad, add Airhead to the Home Screen first");
  await expect(turnOn(page)).toHaveCount(0);
  await expect(settings(page)).toBeVisible(); // An adult can still set the times from here.
});

test("blocked: answered 'no' to the question, or blocked before", async ({ page }) => {
  await fakePush(page, { answer: "denied" });
  const stub = await openCard(page);
  await turnOn(page).tap();
  await expect(toggle(page)).toContainText("Blocked");
  await expect(card(page)).toContainText("Notifications from Airhead are blocked on this device.");
  await expect(turnOn(page)).toHaveCount(0);
  expect(stub.writes()).toEqual([]);
  expect(await pushLog(page)).toMatchObject({ asked: 1, registered: [], subscribed: [] });

  // Allowed again in the phone's settings: noticed on the way back, without asking.
  await page.evaluate(() => {
    (window as unknown as { __push: FakePush }).__push.permission = "default";
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await expect(turnOn(page)).toBeVisible();
  expect((await pushLog(page)).asked).toBe(1);
});

test("the question closed without an answer changes nothing", async ({ page }) => {
  await fakePush(page, { answer: "default" });
  const stub = await openCard(page);
  await turnOn(page).tap();
  await expect(card(page).getByText("Reminders stay off until")).toBeVisible();
  await expect(turnOn(page)).toBeVisible();
  expect(stub.writes()).toEqual([]);
});

/* ------------------------------------------------------------ settings -- */

test("an adult saves only what changed", async ({ page }) => {
  await fakePush(page);
  const stub = await openCard(page);
  await expect(save(page)).toBeDisabled();
  const day = (name: string) => settings(page).getByRole("button", { name, exact: true });
  await expect(day("Friday")).toHaveAttribute("aria-pressed", "true");

  await day("Friday").tap();
  await day("Sunday").tap();
  await settings(page).getByLabel("Time on school days").selectOption("16:45");
  // There and back again is not a change.
  await settings(page).getByLabel("Time on other days").selectOption("20:45");
  await settings(page).getByLabel("Time on other days").selectOption("10:00");
  await settings(page).locator('input[type="date"]').fill("2026-10-02");
  await settings(page).getByRole("button", { name: "Add date" }).tap();
  await save(page).tap();

  await expect(settings(page).getByText("Saved.")).toBeVisible();
  await expect(save(page)).toBeDisabled();
  expect(stub.writes()).toEqual(["PATCH /settings"]);
  expect(stub.last("PATCH /settings")?.body).toEqual({
    schoolDays: [1, 2, 3, 4, 7],
    schoolDayTime: "16:45",
    noSchoolDates: ["2026-10-02", "2026-10-12"],
  });

  await settings(page).getByRole("button", { name: /^Remove .*Oct 12/ }).tap();
  await settings(page).getByRole("switch", { name: "Send reminders" }).tap();
  await save(page).tap();
  await expect(save(page)).toBeDisabled();
  await expect.poll(() => stub.last("PATCH /settings")?.body).toEqual({ noSchoolDates: ["2026-10-02"], enabled: false });
  await expect(settings(page).getByRole("switch")).toHaveAttribute("aria-checked", "false");
});

test("times are every 15 minutes from 6:00 AM to 8:45 PM", async ({ page }) => {
  await fakePush(page);
  await openCard(page);
  const values = await settings(page)
    .getByLabel("Time on school days")
    .locator("option")
    .evaluateAll((options) => options.map((o) => (o as HTMLOptionElement).value));
  expect(values).toHaveLength(60);
  expect(values.slice(0, 5)).toEqual(["06:00", "06:15", "06:30", "06:45", "07:00"]);
  expect(values.at(-1)).toBe("20:45");
});

test("a save that fails keeps the changes", async ({ page }) => {
  await fakePush(page);
  const stub = await openCard(page);
  stub.fail("PATCH /settings", 500);
  await settings(page).getByRole("switch", { name: "Send reminders" }).tap();
  await save(page).tap();
  await expect(settings(page).getByText("The settings weren’t saved.")).toBeVisible();
  await expect(settings(page).getByRole("switch")).toHaveAttribute("aria-checked", "false");
  await expect(save(page)).toBeEnabled();
});

test("someone who may not edit settings sees none", async ({ page }) => {
  await fakePush(page);
  const stub = new RemindersStub();
  stub.canEditSettings = false;
  await openCard(page, stub);
  await expect(turnOn(page)).toBeVisible();
  await expect(settings(page)).toHaveCount(0);
  await expect(card(page).locator("select, input")).toHaveCount(0);
});

test("the keyboard reaches the card, and a routines refresh leaves focus in it", async ({ page }) => {
  await fakePush(page);
  await openRoutines(page); // Fixture mode: it has routines to mark done.
  await expect(toggle(page)).toBeVisible();
  await expect(page.getByRole("button", { name: "Close routines" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(toggle(page)).toBeFocused();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  await expect(turnOn(page)).toBeFocused();

  // Clicked from a script, which moves no focus, as the five-minute refresh doesn't.
  const press = (selector: string) => page.locator(selector).first().evaluate((el) => (el as HTMLElement).click());
  const time = settings(page).getByLabel("Time on school days");
  await time.focus();
  await press(".rtn__done");
  await expect(page.locator(".routines__undo-btn")).toBeEnabled();
  await expect(time).toBeFocused();

  const date = settings(page).locator('input[type="date"]');
  await date.focus();
  await press(".routines__undo-btn");
  await expect(page.locator(".routines__undo-btn")).toHaveCount(0);
  await page.waitForTimeout(300);
  await expect(date).toBeFocused();
});

test("changing a date or saving keeps the keyboard's place", async ({ page }) => {
  await fakePush(page);
  await openCard(page);
  const add = settings(page).getByRole("button", { name: "Add date" });
  await settings(page).getByRole("button", { name: /^Remove / }).press("Enter");
  await expect(add).toBeFocused();
  await settings(page).locator('input[type="date"]').fill("2026-10-02");
  await add.press("Enter");
  await expect(settings(page).getByRole("button", { name: /^Remove .*Oct 2/ })).toBeVisible();
  await expect(add).toBeFocused();
  await save(page).press("Enter");
  await expect(settings(page).getByText("Saved.")).toBeVisible();
  await expect(save(page)).toBeFocused();
});

/* ------------------------------------------------------------- sample -- */

test("fixture mode is all pretend: no permission question, no worker, no request", async ({ page }) => {
  await fakePush(page);
  await openRoutines(page);
  await toggle(page).tap();
  await turnOn(page).tap();
  await expect(turnOff(page)).toBeVisible();
  await sendTest(page).tap();
  await expect(card(page).getByText("A test is on its way.")).toBeVisible();
  await turnOff(page).tap();
  await expect(turnOn(page)).toBeVisible();
  expect(await pushLog(page)).toMatchObject({ asked: 0, registered: [], subscribed: [] });

  // The phone handed on: to Sam, then to Riley, a minor.
  const actingAs = page.getByRole("button", { name: /^Acting as / });
  await actingAs.tap();
  await expect(actingAs).toHaveAccessibleName(/^Acting as Sam\./);
  await actingAs.tap();
  await expect(actingAs).toHaveAccessibleName(/^Acting as Riley\./);
  await toggle(page).tap();
  await expect(card(page)).toContainText("Reminders for Riley on this device");
  await expect(settings(page)).toHaveCount(0);
});

/* ------------------------------------------------------------- layout -- */

for (const [width, height] of [
  [360, 740],
  [390, 844],
  [844, 390],
  [744, 1133],
] as const) {
  test.describe(`at ${width}x${height}`, () => {
    test.use(sized({ width, height }));

    test("the open card fits sideways, scrolls down, and every target fits a finger", async ({ page }) => {
      await fakePush(page, { permission: "granted", subscribedWith: KEY_BYTES });
      const stub = new RemindersStub();
      stub.subscriptions = [filed];
      stub.settings = { ...SETTINGS, noSchoolDates: ["2026-10-12", "2026-11-26", "2026-12-24", "2027-01-18"] };
      await openCard(page, stub);
      await expect(turnOff(page)).toBeVisible();
      expect(await horizontalOverflow(page)).toEqual([]);
      const small = await card(page)
        .locator("button, select, input")
        .evaluateAll((els) =>
          els
            .map((el) => ({ name: el.getAttribute("aria-label") ?? el.textContent, r: el.getBoundingClientRect() }))
            .filter(({ r }) => r.width < 43.5 || r.height < 43.5)
            .map(({ name, r }) => `${name}: ${r.width}x${r.height}`),
        );
      expect(small).toEqual([]);
      for (const field of await card(page).locator("select, input").all()) {
        expect(await field.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThanOrEqual(16);
      }
      await save(page).scrollIntoViewIfNeeded();
      await expect(save(page)).toBeInViewport();
      await page.getByRole("button", { name: "Add a routine" }).scrollIntoViewIfNeeded();
      await expect(page.getByRole("button", { name: "Add a routine" })).toBeInViewport();
      const shots = process.env["AUDIT_SHOTS"];
      if (shots) {
        await toggle(page).scrollIntoViewIfNeeded();
        await page.screenshot({ path: `${shots}/reminders-${width}x${height}.png` });
        await save(page).scrollIntoViewIfNeeded();
        await page.screenshot({ path: `${shots}/reminders-${width}x${height}-end.png` });
      }
    });
  });
}

test("the date field starts at today", async ({ page }) => {
  await fakePush(page);
  await openCard(page);
  await expect(settings(page).locator('input[type="date"]')).toHaveAttribute("min", TODAY);
});
