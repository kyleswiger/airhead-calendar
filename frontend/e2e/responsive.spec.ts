/**
 * Every screen at every size the app has to fit (issue #48): nothing scrolls
 * sideways, nothing is cut off without a way to scroll to it, the controls a
 * person needs are on the screen and big enough for a finger.
 *
 * Each test opens one state and resizes it through every size, as turning the
 * tablet or dragging a split window does, collecting everything that is wrong,
 * so one run lists the whole damage instead of the first failure. Set
 * `AUDIT_SHOTS=<directory>` to keep a picture of each.
 *
 * Both shells are pinned and checked at every size. `surface.ts` would not pick
 * some of these pairs by itself, but `?surface=` lets a person pin them.
 */

import type { Locator, Page } from "@playwright/test";

import { AGENDA, type AgentStub, ApiMode, box, deleteGate, expect, horizontalOverflow, test } from "./helpers";
import { openSignIn } from "./launch";

interface Size {
  width: number;
  height: number;
}

const SIZES: readonly (readonly [number, number])[] = [
  // iPad mini 6 (2021) and iPad mini A17 Pro (2024)
  [744, 1133],
  [1133, 744],
  // iPad mini (2026)
  [756, 1158],
  [1158, 756],
  // The same two with Safari's bars showing
  [744, 1047],
  [1133, 658],
  [1158, 670],
  // Split window
  [574, 670],
  [375, 670],
  // Everything supported before the tablets
  [1280, 800],
  [1024, 768],
  [390, 844],
  [360, 740],
  [844, 390],
];

const TAP = 44;
/** One agenda row: a scrolling region shorter than this is on the screen in name only. */
const REGION_MIN = 72;

/* -------------------------------------------------------------- audit -- */

/**
 * What a person could not reach: content that ends below or above the screen,
 * or below a box that hides its overflow, with nothing on the way up that
 * scrolls. Sideways is `horizontalOverflow`'s job.
 */
async function cutOffVertically(page: Page, size: Size): Promise<string[]> {
  return page.evaluate((vh) => {
    const problems: string[] = [];
    const name = (el: Element) =>
      `<${el.tagName.toLowerCase()} class="${el.getAttribute("class") ?? ""}"> "${(el.textContent ?? "").trim().slice(0, 30)}"`;
    const skip = (el: Element, r: DOMRect, style: CSSStyleDeclaration) =>
      el.getClientRects().length === 0 || r.width <= 1 || r.height <= 1 || style.visibility === "hidden";

    for (const el of Array.from(document.body.querySelectorAll("*"))) {
      const r = el.getBoundingClientRect();
      const own = getComputedStyle(el);
      if (skip(el, r, own)) continue;
      for (let at: Element | null = el, style = own; at !== null; ) {
        // The screen is the only box above a fixed element, and it does not scroll for it.
        if (style.position === "fixed") {
          if (r.bottom > vh + 1 || r.top < -1) {
            problems.push(`${name(el)} spans y ${Math.round(r.top)}..${Math.round(r.bottom)} of ${vh}, and nothing scrolls to it`);
          }
          break;
        }
        const up: Element | null = at.parentElement;
        if (up === null || up === document.body) break; // The document scrolls down; checked per state.
        const upStyle = getComputedStyle(up);
        if (upStyle.overflowY === "auto" || upStyle.overflowY === "scroll") break;
        if (upStyle.overflowY !== "visible") {
          const u = up.getBoundingClientRect();
          if (r.bottom > u.bottom + 1 || r.top < u.top - 1) {
            problems.push(`${name(el)} is cut off by ${name(up)}`);
            break;
          }
        }
        at = up;
        style = upStyle;
      }
    }
    return problems;
  }, size.height);
}

/**
 * Text or controls spilling sideways out of their own box: still on the
 * screen, but on top of whatever is next to them. Not the phone shell, which
 * hangs a button into its card's padding on purpose.
 */
async function spillsOver(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    Array.from(document.querySelectorAll(".shell *, .launch *"))
      .filter((el) => el.clientWidth > 1 && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX === "visible")
      .map((el) => `<${el.tagName.toLowerCase()} class="${el.getAttribute("class") ?? ""}"> "${(el.textContent ?? "").trim().slice(0, 30)}" holds ${el.scrollWidth} in ${el.clientWidth}`),
  );
}

async function tooSmall(page: Page): Promise<string[]> {
  return page.evaluate((min) => {
    const problems: string[] = [];
    for (const el of Array.from(document.querySelectorAll("button, input, textarea, select, a[href]"))) {
      const r = el.getBoundingClientRect();
      if (el.getClientRects().length === 0 || r.width <= 1) continue;
      if (r.width >= min - 0.5 && r.height >= min - 0.5) continue;
      const label = el.getAttribute("aria-label") ?? (el.textContent ?? "").trim().slice(0, 30);
      problems.push(`target "${label}" is ${Math.round(r.width)}x${Math.round(r.height)}, under ${min}x${min}`);
    }
    return problems;
  }, TAP);
}

/** On the screen in full, and not underneath something else. */
async function offScreen(control: Locator, size: Size): Promise<string[]> {
  const problems: string[] = [];
  for (const el of await control.all()) {
    const found = await el.evaluate((node, { width, height }) => {
      const r = node.getBoundingClientRect();
      const label = node.getAttribute("aria-label") ?? ((node.textContent ?? "").trim().slice(0, 30) || node.id);
      if (r.left < -1 || r.top < -1 || r.right > width + 1 || r.bottom > height + 1) {
        return `control "${label}" is at x ${Math.round(r.left)}..${Math.round(r.right)}, y ${Math.round(r.top)}..${Math.round(r.bottom)}, off the ${width}x${height} screen`;
      }
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return hit !== null && node.contains(hit) ? null : `control "${label}" is covered by <${hit?.className ?? "nothing"}>`;
    }, size);
    if (found !== null) problems.push(found);
  }
  if ((await control.count()) === 0) problems.push(`control ${control.toString()} is missing`);
  return problems;
}

interface Expected {
  /** Must be on the screen without scrolling. */
  controls?: Locator[];
  /** Scrolling regions that must keep a usable height. */
  regions?: Locator[];
  /** The sign-in page is a document and may scroll down; the two shells never do. */
  documentScrolls?: boolean;
}

async function audit(page: Page, size: Size, expected: Expected): Promise<string[]> {
  const problems = [
    ...(await horizontalOverflow(page)),
    ...(await cutOffVertically(page, size)),
    ...(await spillsOver(page)),
    ...(await tooSmall(page)),
  ];
  const doc = await page.evaluate(() => {
    const el = document.scrollingElement ?? document.documentElement;
    return { inner: innerWidth, width: el.scrollWidth, height: el.scrollHeight };
  });
  if (doc.inner !== size.width) problems.push(`innerWidth is ${doc.inner}, not ${size.width}`);
  if (expected.documentScrolls !== true && doc.height > size.height) {
    problems.push(`the page is ${doc.height} tall on a ${size.height} screen`);
  }
  for (const control of expected.controls ?? []) problems.push(...(await offScreen(control, size)));
  for (const region of expected.regions ?? []) {
    const height = await region.evaluate((el) => el.clientHeight);
    if (height < REGION_MIN) problems.push(`region ${region.toString()} is only ${height} tall`);
  }
  return problems;
}

/** One state at every size, reported together. */
async function atEverySize(page: Page, name: string, expected: Expected, sizes = SIZES): Promise<void> {
  const failures: string[] = [];
  for (const [width, height] of sizes) {
    await page.setViewportSize({ width, height });
    let problems = await audit(page, { width, height }, expected);
    // The phone shell sizes itself from events that follow the resize. Only what stays wrong counts.
    for (let again = 0; problems.length > 0 && again < 3; again += 1) {
      await page.waitForTimeout(150);
      problems = await audit(page, { width, height }, expected);
    }
    for (const problem of new Set(problems)) {
      failures.push(`${width}x${height}: ${problem}`);
    }
    const shots = process.env["AUDIT_SHOTS"];
    if (shots) await page.screenshot({ path: `${shots}/${name.replace(/\W+/g, "-")}-${width}x${height}.png` });
  }
  expect(failures, `${name}: ${failures.length} problems`).toEqual([]);
}

test.describe.configure({ timeout: 60_000 });

const signedIn = (page: Page) => new ApiMode().install(page, "family", "http://localhost:4173");

/* -------------------------------------------------------------- kiosk -- */

const dialog = (page: Page, name: string) => page.getByRole("dialog", { name });

async function openKiosk(page: Page): Promise<void> {
  await page.goto("/?surface=kiosk");
  await expect(page.locator(".shell")).toBeVisible();
  await expect(page.locator(".day")).toBeVisible();
}

const kioskFrame = (page: Page): Expected => ({
  controls: [page.locator(".session__btn"), page.locator(".header__clock"), page.locator(".nav button")],
  regions: [page.locator(".content")],
});

test("kiosk: day view", async ({ page }) => {
  await openKiosk(page);
  await atEverySize(page, "kiosk day", kioskFrame(page));
  await page.locator(".busy").first().click();
  await expect(page.locator(".busy__item").first()).toBeVisible();
  await atEverySize(page, "kiosk day, busy time open", kioskFrame(page));
});

// The header is at its fullest here: the family household adds "Sign out".
test("kiosk: signed in", async ({ page }) => {
  await signedIn(page);
  await openKiosk(page);
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await expect(page.locator(".session__btn").first()).toContainText(AGENDA.members[0]?.displayName ?? "");
  await atEverySize(page, "kiosk signed in", kioskFrame(page));
});

test("kiosk: week view", async ({ page }) => {
  await openKiosk(page);
  await page.getByRole("button", { name: "Week", exact: true }).click();
  await expect(page.getByRole("region", { name: "Week view" })).toBeVisible();
  await atEverySize(page, "kiosk week", kioskFrame(page));
});

const chatControls = (page: Page): Locator[] => [
  page.getByRole("button", { name: "Close chat" }),
  page.locator("#chat-input"),
  page.getByRole("button", { name: "Send", exact: true }),
];

async function openChat(page: Page): Promise<void> {
  await openKiosk(page);
  await page.getByRole("button", { name: "Ask the calendar" }).click();
  await expect(dialog(page, "Ask the calendar")).toBeVisible();
}

test("kiosk: chat open", async ({ page }) => {
  await openChat(page);
  // The last one is an on-screen keyboard, in a browser where it shrinks the page.
  const expected = { controls: chatControls(page), regions: [page.locator(".chat__log")] };
  await atEverySize(page, "kiosk chat", expected, [...SIZES, [1280, 380]]);
});

/** The chat stopped at "delete this?", with `summary` as the question. */
async function openGate(page: Page, agent: AgentStub, summary?: string): Promise<Expected> {
  const turn = deleteGate("evt_w01");
  if (summary !== undefined && turn.pendingConfirmation !== undefined) turn.pendingConfirmation.summary = summary;
  agent.reply(turn);
  await openChat(page);
  await page.locator("#chat-input").fill("delete standup today");
  await page.keyboard.press("Enter");
  const gate = page.getByRole("alertdialog");
  await expect(gate.getByRole("button", { name: "Keep it" })).toBeFocused();
  return { controls: [...chatControls(page), gate.getByRole("button")] };
}

test("kiosk: chat waiting for a yes or no", async ({ page, agent }) => {
  await atEverySize(page, "kiosk gate", await openGate(page, agent));
});

test("kiosk: a long question never pushes its own buttons off the screen", async ({ page, agent }) => {
  const summary = `Delete ${"the soccer practice at the Riverside field and ".repeat(8)}the ride home?`;
  await atEverySize(page, "kiosk long gate", await openGate(page, agent, summary));
});

test("kiosk: Routines open", async ({ page }) => {
  await openKiosk(page);
  await page.getByRole("button", { name: "Routines", exact: true }).click();
  await expect(dialog(page, "Routines").locator(".rtn-list")).toBeVisible();
  // One routine unfolded and the Add form open, so every control the panel has is laid out.
  await page.locator(".rtn__main").first().click();
  await page.getByRole("button", { name: "Remove…" }).click();
  await page.getByRole("button", { name: "Add a routine" }).click();
  await expect(page.locator("#rtn-name")).toBeFocused();
  await atEverySize(page, "kiosk routines", {
    controls: [page.getByRole("button", { name: "Close routines" })],
    regions: [page.locator(".routines__body")],
  });
});

/* ------------------------------------------------------------ sign-in -- */

test("sign-in: both steps", async ({ page }) => {
  await openSignIn(page);
  const username = page.getByLabel("Username");
  const password = page.getByLabel("Password", { exact: true });
  const submit = page.getByRole("button", { name: "Sign in", exact: true });
  // A phone on its side may scroll to the rest of the form; everything taller shows all of it.
  await atEverySize(
    page,
    "sign-in",
    { controls: [username, password, submit], documentScrolls: true },
    SIZES.filter(([, height]) => height > 500),
  );
  await page.setViewportSize({ width: 844, height: 390 });
  await submit.scrollIntoViewIfNeeded();
  expect(await audit(page, { width: 844, height: 390 }, { controls: [submit], documentScrolls: true })).toEqual([]);

  await page.getByRole("button", { name: "Back" }).click();
  await atEverySize(page, "sign-in choices", {
    controls: [page.getByRole("button", { name: "Sign in to our calendar" }), page.getByRole("button", { name: "View the demo" })],
    documentScrolls: true,
  });
});

/* -------------------------------------------------------------- phone -- */

const phoneTabs = (page: Page) => page.getByRole("navigation", { name: "Sections" }).getByRole("button");

async function openPhone(page: Page, tab: "ask" | "agenda" = "ask"): Promise<void> {
  await page.goto(`/?surface=phone&tab=${tab}`);
  await expect(page.locator(".phone")).toBeVisible();
  await expect(page.locator(".ph-glance__rows, .ph-glance__note").first()).toBeAttached();
}

const phoneFrame = (page: Page): Locator[] => [phoneTabs(page), page.locator(".ph-head button")];

test("phone: Ask", async ({ page }) => {
  await openPhone(page);
  await atEverySize(page, "phone ask", {
    controls: [...phoneFrame(page), page.locator("#ph-chat-input"), page.getByRole("button", { name: "Send", exact: true })],
    regions: [page.locator(".ph-chat__log")],
  });
});

test("phone: signed in", async ({ page }) => {
  await signedIn(page);
  await openPhone(page);
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await atEverySize(page, "phone signed in", { controls: phoneFrame(page), regions: [page.locator(".ph-chat__log")] });
});

test("phone: Agenda", async ({ page }) => {
  await openPhone(page, "agenda");
  await page.locator(".ph-agenda .busy").first().click();
  await expect(page.locator(".ph-agenda .busy__item").first()).toBeVisible();
  await atEverySize(page, "phone agenda", { controls: phoneFrame(page), regions: [page.locator(".ph-agenda")] });
});

test("phone: Routines", async ({ page }) => {
  await openPhone(page);
  await phoneTabs(page).filter({ hasText: "Routines" }).click();
  await expect(page.locator(".rtn-list")).toBeVisible();
  await page.locator(".rtn__main").first().click();
  await page.getByRole("button", { name: "Add a routine" }).click();
  await expect(page.locator("#rtn-name")).toBeFocused();
  await atEverySize(page, "phone routines", { controls: phoneFrame(page), regions: [page.locator(".routines__body")] });
});

test("phone: Feedback", async ({ page }) => {
  await openPhone(page);
  await page.getByRole("button", { name: "Feedback", exact: true }).click();
  const sheet = dialog(page, "Feedback");
  await expect(sheet).toBeVisible();
  await atEverySize(page, "phone feedback", {
    controls: [
      sheet.getByRole("button", { name: "Cancel" }),
      sheet.getByRole("textbox", { name: "Your note" }),
      sheet.getByRole("button", { name: "Send", exact: true }),
    ],
  });
});

/* ----------------------------------------------------- which shell -- */

test("an iPad mini gets the kiosk on its side, the phone shell upright and in a split window", async ({ page }) => {
  // `setViewportSize` shrinks the emulated screen too, which a split window does not.
  const cdp = await page.context().newCDPSession(page);
  const table: [width: number, height: number, screenWidth: number, screenHeight: number, shell: "kiosk" | "phone"][] = [
    [1133, 744, 1133, 744, "kiosk"],
    [1133, 658, 1133, 744, "kiosk"],
    [1158, 756, 1158, 756, "kiosk"],
    [1158, 670, 1158, 756, "kiosk"],
    [744, 1133, 744, 1133, "phone"],
    [744, 1047, 744, 1133, "phone"],
    [756, 1158, 756, 1158, "phone"],
    [574, 670, 1158, 756, "phone"],
    [375, 670, 1133, 744, "phone"],
  ];
  for (const [width, height, screenWidth, screenHeight, shell] of table) {
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width, height, screenWidth, screenHeight, deviceScaleFactor: 1, mobile: false,
    });
    await page.goto("/");
    const label = `${width}x${height} on a ${screenWidth}x${screenHeight} screen`;
    await expect(page.locator(shell === "kiosk" ? ".shell" : ".phone"), label).toBeVisible();
    await expect(page.locator(shell === "kiosk" ? ".phone" : ".shell"), label).toHaveCount(0);
  }
});

/* ------------------------------------------------------- Home Screen -- */

test("kiosk: as a Home Screen app nothing sits under the status bar or the home indicator", async ({ page }) => {
  const insets = { top: 40, bottom: 44, left: 50, right: 50 };
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setSafeAreaInsetsOverride", { insets });
  await openKiosk(page);
  const inside = async (selector: string, sides: readonly (keyof typeof insets)[]) => {
    const b = await box(page.locator(selector));
    const room = { top: b.y, left: b.x, right: 1133 - b.x - b.width, bottom: 744 - b.y - b.height };
    for (const side of sides) expect(room[side], `${selector}, ${side}`).toBeGreaterThanOrEqual(insets[side] - 0.5);
  };
  await inside(".header", ["top", "left", "right"]);
  await inside(".nav", ["bottom", "left", "right"]);
  await page.getByRole("button", { name: "Ask the calendar" }).click();
  await inside(".chat__head", ["top", "right"]);
  await inside(".chat__composer", ["bottom", "right"]);
});
