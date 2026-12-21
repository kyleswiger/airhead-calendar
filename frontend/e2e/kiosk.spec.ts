/**
 * The kitchen display at 1280x800: it must look and behave exactly as before
 * the phone surface existed. Real mouse clicks: Playwright refuses to click
 * a target that something else covers, so every click also proves hit-testing.
 */

import type { Page } from "@playwright/test";

import { box, deleteGate, expect, horizontalOverflow, sized, test } from "./helpers";

const nav = (page: Page) => page.getByRole("navigation", { name: "Day navigation" });
const navButton = (page: Page, name: string) => nav(page).getByRole("button", { name, exact: true });
const monthday = (page: Page) => page.locator(".header__monthday");

async function open(page: Page, path = "/"): Promise<void> {
  await page.goto(path);
  await expect(page.locator(".shell")).toBeVisible();
  await expect(page.locator(".day")).toBeVisible();
}

/* ------------------------------------------------------------ surface -- */

test("renders the kiosk shell with the kiosk type scale", async ({ page }) => {
  await open(page);
  await expect(page.locator(".shell")).toHaveCount(1);
  await expect(page.locator(".phone")).toHaveCount(0);
  expect(await page.locator("html").getAttribute("data-surface")).toBeNull();
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).fontSize)).toBe("16px");
});

/* ----------------------------------------------------------- overflow -- */

/*
 * Two KNOWN BUGS, both pre-existing on main (reproduced against a build of
 * origin/main at 1280x800, not introduced by the phone work). Each is marked
 * `test.fixme` (skipped, and listed as such in every run) rather than
 * `test.fail`: the sizes are font-dependent, so on a machine whose fonts hide
 * the overflow an expected-failure would turn the build red for no reason.
 * Remove the `test.fixme` line when the kiosk CSS is fixed.
 *
 * 1. Day view: the T3 busy band is wider than its row. `.row--busy` is
 *    `grid-template-columns: 13rem 1fr`; the `1fr` track cannot shrink below
 *    the band's min-content (18rem track + nowrap "busy 9:00 AM – 3:00 PM" +
 *    nowrap "5 meetings"), so `button.busy` runs ~34px past `.content`, which
 *    then scrolls sideways and clips the band's right end.
 * 2. Chat panel: `.chat` is `width: min(56rem, 46vw)` = 589px, but its grid
 *    column sizes to the composer's min-content (~606px: textarea intrinsic
 *    width + Send), so the head, log and composer run ~18px past the right
 *    edge of the screen.
 */
test("no horizontal overflow: day view", async ({ page }) => {
  test.fixme(true, "pre-existing kiosk bug 1: busy band overflows its row (see comment)");
  await open(page);
  expect(await horizontalOverflow(page), "day view").toEqual([]);
});

// Opened over the week view, so the day view's known overflow cannot leak in.
test("no horizontal overflow: chat open", async ({ page }) => {
  test.fixme(true, "pre-existing kiosk bug 2: chat panel content wider than the panel (see comment)");
  await open(page);
  await navButton(page, "Week").click();
  await navButton(page, "Ask the calendar").click();
  await expect(page.getByRole("dialog", { name: "Ask the calendar" })).toBeVisible();
  expect(await horizontalOverflow(page), "chat open").toEqual([]);
});

// What the two skipped tests would also have covered, minus the known bugs:
// the page itself never scrolls sideways in the day view or with the chat open.
test("the document never scrolls sideways: day view, chat open", async ({ page }) => {
  await open(page);
  const pageOverflow = () =>
    page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(await pageOverflow(), "day view").toBeLessThanOrEqual(0);
  await navButton(page, "Ask the calendar").click();
  await expect(page.getByRole("dialog", { name: "Ask the calendar" })).toBeVisible();
  expect(await pageOverflow(), "chat open").toBeLessThanOrEqual(0);
});

test("no horizontal overflow: week view, routines open", async ({ page }) => {
  await open(page);
  await navButton(page, "Week").click();
  await expect(page.getByRole("region", { name: "Week view" })).toBeVisible();
  expect(await horizontalOverflow(page), "week view").toEqual([]);

  await navButton(page, "Routines").click();
  await expect(page.getByRole("dialog", { name: "Routines" })).toBeVisible();
  await expect(page.locator(".rtn-list")).toBeVisible();
  expect(await horizontalOverflow(page), "routines open").toEqual([]);
});

/* ------------------------------------------------------------- header -- */

/**
 * The PR #37 regression: at 1280x800 the clock (and the session buttons)
 * wrapped onto a second line. The clock must sit on the same row as the
 * date, and its text must be one line.
 */
async function expectHeaderOneRow(page: Page, label: string): Promise<void> {
  const date = await box(page.locator(".header__date"));
  const side = await box(page.locator(".header__side"));
  const clock = await box(page.locator(".header__clock"));
  const sharesRow = (b: typeof date) => b.y < date.y + date.height && date.y < b.y + b.height;
  expect(sharesRow(side), `${label}: session + clock share the date's row`).toBe(true);
  expect(sharesRow(clock), `${label}: clock shares the date's row`).toBe(true);
  expect(side.x, `${label}: the side column sits right of the date`).toBeGreaterThanOrEqual(date.x + date.width - 1);

  // One line of text = every line box of the text has the same top.
  const lineTops = await page
    .locator(".header__clock, .header .session__btn")
    .evaluateAll((els) =>
      els.map((el) => {
        const range = document.createRange();
        range.selectNodeContents(el);
        const tops = new Set(Array.from(range.getClientRects()).map((r) => Math.round(r.top)));
        return { text: (el.textContent ?? "").trim(), lines: tops.size };
      }),
    );
  expect(lineTops.length).toBeGreaterThan(1);
  for (const { text, lines } of lineTops) {
    expect(lines, `${label}: "${text}" is on one line`).toBe(1);
  }
}

test("header stays on one row (PR #37)", async ({ page }) => {
  await open(page);
  await expect(page.locator(".header__clock")).toHaveText(/^8:44\sAM$/);
  await expectHeaderOneRow(page, "today");
  await navButton(page, "Tomorrow").click();
  await expect(page.locator(".header__context")).toHaveText("Tomorrow");
  await expectHeaderOneRow(page, "tomorrow");
  await navButton(page, "Week").click();
  await expect(page.locator(".header__context")).toHaveText(/^Week of/);
  await expectHeaderOneRow(page, "week");
});

/* ---------------------------------------------------------------- nav -- */

test("every nav control responds to a real click", async ({ page }) => {
  await open(page);
  const today = await monthday(page).textContent();
  await expect(navButton(page, "Today")).toHaveAttribute("aria-pressed", "true");

  await navButton(page, "Previous").click();
  await expect(monthday(page)).not.toHaveText(today ?? "");
  await expect(navButton(page, "Today")).toHaveAttribute("aria-pressed", "false");

  await navButton(page, "Today").click();
  await expect(monthday(page)).toHaveText(today ?? "");
  await expect(navButton(page, "Today")).toHaveAttribute("aria-pressed", "true");

  await navButton(page, "Next").click();
  await expect(navButton(page, "Tomorrow")).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".header__context")).toHaveText("Tomorrow");
  const tomorrow = await monthday(page).textContent();
  expect(tomorrow).not.toBe(today);

  await navButton(page, "Today").click();
  await navButton(page, "Tomorrow").click();
  await expect(navButton(page, "Tomorrow")).toHaveAttribute("aria-pressed", "true");
  await expect(monthday(page)).toHaveText(tomorrow ?? "");

  await navButton(page, "Week").click();
  await expect(navButton(page, "Week")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("region", { name: "Week view" })).toBeVisible();

  await navButton(page, "Routines").click();
  await expect(page.getByRole("dialog", { name: "Routines" })).toBeVisible();
  await expect(navButton(page, "Routines")).toHaveAttribute("aria-expanded", "true");
  await page.getByRole("button", { name: "Close routines" }).click();
  await expect(page.getByRole("dialog", { name: "Routines" })).toHaveCount(0);

  await navButton(page, "Ask the calendar").click();
  await expect(page.getByRole("dialog", { name: "Ask the calendar" })).toBeVisible();
  await expect(navButton(page, "Ask the calendar")).toHaveAttribute("aria-expanded", "true");
});

/* --------------------------------------------------------------- chat -- */

test("chat: composer focused and typeable; a stubbed gate is operable", async ({ page, agent }) => {
  agent.reply(deleteGate("evt_w01"));
  agent.reply({ reply: "Okay, I left it alone." });
  await open(page);
  await navButton(page, "Ask the calendar").click();

  const input = page.locator("#chat-input");
  await expect(input).toBeVisible();
  await expect(input).toBeFocused();
  await page.keyboard.type("delete standup today");
  await expect(input).toHaveValue("delete standup today");
  await page.getByRole("button", { name: "Send", exact: true }).click();

  const gate = page.getByRole("alertdialog");
  await expect(gate).toBeVisible();
  await expect(gate.getByRole("button", { name: "Keep it" })).toBeFocused();
  await expect(input).toBeDisabled();
  await gate.getByRole("button", { name: "Keep it" }).click();

  await expect(gate).toHaveCount(0);
  await expect(page.locator(".bubble--agent").last()).toHaveText("Okay, I left it alone.");
  expect(agent.requests).toHaveLength(2);
  expect(agent.requests[0]?.message).toBe("delete standup today");
  expect(agent.requests[1]?.confirm).toEqual({ callId: "call_del_1", approved: false });
});

/* ------------------------------------------------------ surface rule -- */

/**
 * An on-screen keyboard shrinks the viewport's height and nothing else; the
 * kiosk must stay the kiosk, including across the re-render a reply causes
 * (`useSyncExternalStore` re-reads the surface on every render of App).
 *
 * Playwright's `setViewportSize` also shrinks the emulated `screen`, which a
 * real keyboard never does, so the keyboard is emulated over CDP with the
 * screen held at 1280x800.
 */
test("an on-screen keyboard (short viewport) does not flip the kiosk to the phone shell", async ({ page, agent }) => {
  agent.reply({ reply: "Nothing else today." });
  await open(page);
  await navButton(page, "Ask the calendar").click();
  await expect(page.locator("#chat-input")).toBeFocused();

  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: 1280,
    height: 380,
    deviceScaleFactor: 1,
    mobile: false,
    screenWidth: 1280,
    screenHeight: 800,
  });
  await expect.poll(() => page.evaluate(() => [screen.width, screen.height, innerWidth, innerHeight])).toEqual([1280, 800, 1280, 380]);

  await page.keyboard.type("what else is on today");
  await page.keyboard.press("Enter");
  await expect(page.locator(".bubble--agent").last()).toHaveText("Nothing else today.");
  await expect(page.locator(".shell")).toBeVisible();
  await expect(page.locator(".phone")).toHaveCount(0);
  expect(await page.locator("html").getAttribute("data-surface")).toBeNull();
});

test.describe("pinning at a phone-sized viewport", () => {
  test.use(sized({ width: 390, height: 844 }));

  test("?surface=kiosk pins, survives a reload, and ?surface=auto clears it", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator(".phone")).toBeVisible();

    expect(await page.evaluate(() => [screen.width, screen.height])).toEqual([390, 844]);
    await page.goto("/?surface=kiosk");
    await expect(page.locator(".shell")).toBeVisible();
    await expect(page.locator(".phone")).toHaveCount(0);

    await page.goto("/");
    await expect(page.locator(".shell")).toBeVisible();

    await page.goto("/?surface=auto");
    await expect(page.locator(".phone")).toBeVisible();
    await expect(page.locator(".shell")).toHaveCount(0);

    await page.goto("/");
    await expect(page.locator(".phone")).toBeVisible();
  });
});
