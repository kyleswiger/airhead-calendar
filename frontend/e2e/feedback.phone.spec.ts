/**
 * Feedback to the maintainer (`docs/FEEDBACK-CONTRACT.md`) on the phone.
 *
 * Fixture mode where that is enough. Anything about the network (failures, the
 * request itself, who is offered the form, agenda re-fetches) runs the same
 * bundle in API mode against stubs: see `ApiMode` in `helpers.ts`.
 */

import type { Page } from "@playwright/test";

import { feedbackAllowed } from "../src/phone/feedbackPolicy";
import {
  type AgentStub,
  AGENDA,
  ApiMode,
  FEEDBACK_OK,
  box,
  deferred,
  deleteGate,
  expect,
  horizontalOverflow,
  installFakeSpeech,
  memberName,
  overlaps,
  setVisualViewportHeight,
  sized,
  test,
} from "./helpers";

const BASE = "http://localhost:4173";
const TABS = ["Ask", "Agenda", "Routines"] as const;

const tab = (page: Page, label: (typeof TABS)[number]) =>
  page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: new RegExp(`^${label}`) });
const entry = (page: Page) => page.getByRole("button", { name: "Feedback", exact: true });
const sheet = (page: Page) => page.getByRole("dialog", { name: "Feedback" });
const field = (page: Page) => sheet(page).getByRole("textbox", { name: "Your note" });
const send = (page: Page) => sheet(page).getByRole("button", { name: "Send", exact: true });
const cancel = (page: Page) => sheet(page).getByRole("button", { name: "Cancel" });
const status = (page: Page) => sheet(page).getByRole("status");
const gate = (page: Page) => page.getByRole("alertdialog");
const actingAs = (page: Page) => page.getByRole("button", { name: /^Acting as / });

async function open(page: Page, path = "/"): Promise<void> {
  await page.goto(path);
  await expect(page.locator(".phone")).toBeVisible();
  await expect(page.locator(".ph-glance__rows, .ph-glance__note").first()).toBeAttached();
}

async function openSheet(page: Page): Promise<void> {
  await entry(page).tap();
  await expect(sheet(page)).toBeVisible();
}

async function openFamily(page: Page): Promise<ApiMode> {
  const api = new ApiMode();
  await api.install(page, "family", BASE);
  await open(page);
  await expect(actingAs(page)).toBeVisible();
  return api;
}

async function ask(page: Page, text: string): Promise<void> {
  await page.locator("#ph-chat-input").fill(text);
  await page.locator(".ph-chat__send").tap();
}

/* --------------------------------------------------------- the entry -- */

/** Header text that is cut off: ellipsised, clipped, or wrapped where it should not be. */
async function truncatedInHeader(page: Page): Promise<string[]> {
  return page.locator(".ph-head__date, .ph-head .session__btn, .ph-head .member-tag__name, .ph-head .status, .ph-head__feedback").evaluateAll((els) =>
    els
      .filter((el) => el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1)
      // Inline boxes report 0 for client sizes.
      .filter((el) => el.clientWidth > 0)
      .map((el) => `${el.className}: "${el.textContent}" ${el.scrollWidth}x${el.scrollHeight} in ${el.clientWidth}x${el.clientHeight}`),
  );
}

async function expectEntryFits(page: Page, label: string): Promise<void> {
  await expect(entry(page), label).toBeVisible();
  const b = await box(entry(page));
  expect(b.width, `${label}: width`).toBeGreaterThanOrEqual(44);
  expect(b.height, `${label}: height`).toBeGreaterThanOrEqual(44);
  for (const other of await page.locator(".ph-head .session__btn, .ph-head__date, .ph-head .status").all()) {
    expect(overlaps(b, await box(other)), `${label}: overlaps ${await other.textContent()}`).toBe(false);
  }
  expect(await horizontalOverflow(page), `${label}: overflow`).toEqual([]);
  expect(await truncatedInHeader(page), `${label}: truncated`).toEqual([]);
}

for (const size of [
  { width: 360, height: 740 },
  { width: 390, height: 844 },
]) {
  test.describe(`at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("the entry is on every tab, >= 44x44, and crowds nothing", async ({ page }) => {
      await open(page);
      for (const label of TABS) {
        await tab(page, label).tap();
        await expect(tab(page, label)).toHaveAttribute("aria-current", "page");
        await expectEntryFits(page, label);
      }
    });

    // The fullest header there is: Sign out on the bar, the offline note beside the entry.
    test("signed in, live and then offline: the header still fits", async ({ page }) => {
      const api = await openFamily(page);
      await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
      await expectEntryFits(page, "live");

      api.agendaDown = true;
      await page.reload();
      await expect(page.locator(".ph-head .status--stale")).toBeVisible();
      await expectEntryFits(page, "offline");
    });

    test("the open form does not overflow", async ({ page }) => {
      await open(page);
      await openSheet(page);
      expect(await horizontalOverflow(page)).toEqual([]);
      for (const button of [send(page), cancel(page)]) {
        const b = await box(button);
        expect(Math.min(b.width, b.height)).toBeGreaterThanOrEqual(44);
      }
    });
  });
}

/* ------------------------------------------------------ who may see it -- */

test("policy: family and fixture mode, never the public demo", () => {
  expect(feedbackAllowed("family", false)).toBe(true);
  expect(feedbackAllowed("demo", true)).toBe(true);
  expect(feedbackAllowed("demo", false)).toBe(false);
});

test("the public demo renders no entry on any tab", async ({ page }) => {
  await new ApiMode().install(page, "demo", BASE);
  await page.goto("/");
  await page.getByRole("button", { name: "View the demo" }).tap();
  await expect(page.locator(".phone")).toBeVisible();
  await expect(page.locator(".ph-head .status")).toContainText("Demo");
  for (const label of TABS) {
    await tab(page, label).tap();
    await expect(tab(page, label)).toHaveAttribute("aria-current", "page");
    await expect(page.getByText("Feedback")).toHaveCount(0);
  }
});

/* ---------------------------------------------------------- the form -- */

test("opens with focus in the field; Escape and Cancel close it and give focus back", async ({ page }) => {
  await open(page);
  for (const close of [() => page.keyboard.press("Escape"), () => cancel(page).tap()]) {
    await openSheet(page);
    await expect(field(page)).toBeFocused();
    await close();
    await expect(sheet(page)).toHaveCount(0);
    await expect(entry(page)).toBeFocused();
  }
});

test("Escape closes only the form, not the routines behind it", async ({ page }) => {
  await open(page, "/?tab=routines");
  await openSheet(page);
  await page.keyboard.press("Escape");
  await expect(sheet(page)).toHaveCount(0);
  await expect(tab(page, "Routines")).toHaveAttribute("aria-current", "page");
  await expect(entry(page)).toBeFocused();
});

test("focus stays inside the form while it is open", async ({ page }) => {
  await open(page);
  await openSheet(page);
  await field(page).fill("Hello");
  for (const key of ["Tab", "Tab", "Tab", "Tab", "Shift+Tab", "Shift+Tab", "Shift+Tab", "Shift+Tab"]) {
    await page.keyboard.press(key);
    expect(await page.evaluate(() => document.activeElement?.closest('[role="dialog"]') !== null), key).toBe(true);
  }
  await expect(page.locator(".ph-shell")).toHaveAttribute("inert", "");
});

test("says who it goes to and who it is from, and the field is >= 16px", async ({ page }) => {
  await open(page);
  await openSheet(page);
  await expect(sheet(page)).toContainText("the person who looks after Airhead for your family");
  await expect(sheet(page).locator(".ph-fb__from")).toHaveText(`Sending as ${memberName("mem_alex")}`);
  const fontSize = await field(page).evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
  expect(fontSize, "iOS zooms below 16px").toBeGreaterThanOrEqual(16);
});

test("Send is disabled while empty; the length is capped with a countdown near the end", async ({ page }) => {
  await open(page);
  await openSheet(page);
  await expect(send(page)).toBeDisabled();
  await field(page).fill("  \n ");
  await expect(send(page)).toBeDisabled();
  await field(page).fill("x".repeat(1500));
  await expect(send(page)).toBeEnabled();
  await expect(sheet(page)).not.toContainText("left");
  await field(page).fill("x".repeat(1999));
  await expect(sheet(page)).toContainText("1 character left");
  await page.keyboard.type("yz");
  expect((await field(page).inputValue()).length).toBe(2000);
  await expect(sheet(page)).toContainText("0 characters left");
});

test("Enter adds a line and sends nothing", async ({ page }) => {
  const api = await openFamily(page);
  await openSheet(page);
  await page.keyboard.type("one");
  await page.keyboard.press("Enter");
  await page.keyboard.type("two");
  await expect(field(page)).toHaveValue("one\ntwo");
  // Proving a request was NOT made needs a beat for a wrong one to arrive.
  await page.waitForTimeout(250);
  expect(api.count("POST", "/api/feedback")).toBe(0);
  await expect(send(page)).toBeEnabled();
});

/* -------------------------------------------------------- the outcome -- */

test("a send succeeds: said plainly, draft cleared, focus back on close", async ({ page }) => {
  await open(page);
  await openSheet(page);
  await field(page).fill("The week view is too small");
  await send(page).tap();
  await expect(send(page)).toBeDisabled();
  await expect(status(page)).toHaveText("Sent. Thank you.");
  const done = sheet(page).getByRole("button", { name: "Close" });
  await expect(done).toBeFocused();
  await done.tap();
  await expect(sheet(page)).toHaveCount(0);
  await expect(entry(page)).toBeFocused();

  await openSheet(page);
  await expect(field(page)).toHaveValue("");
  await expect(status(page)).toHaveText("");
});

test("the request: family path, acting member, bearer token, trimmed text and surface", async ({ page }) => {
  const api = await openFamily(page);
  api.answerFeedback(FEEDBACK_OK);
  await actingAs(page).tap(); // Alex hands the phone to the next person.
  const actor = AGENDA.members[1];
  if (actor === undefined) throw new Error("fixture needs two members");
  await expect(actingAs(page)).toHaveAccessibleName(new RegExp(`^Acting as ${actor.displayName}\\.`));

  await openSheet(page);
  await expect(sheet(page).locator(".ph-fb__from")).toHaveText(`Sending as ${actor.displayName}`);
  await field(page).fill("  Bigger text, please \n");
  await send(page).tap();
  await expect(status(page)).toHaveText("Sent. Thank you.");

  const posts = api.requests.filter((r) => r.method === "POST");
  expect(posts).toHaveLength(1);
  expect(posts[0]?.path).toBe("/family/api/feedback");
  expect(posts[0]?.body).toEqual({ text: "Bigger text, please", surface: "phone" });
  expect(posts[0]?.headers).toMatchObject({
    "x-airhead-member": actor.memberId,
    authorization: "Bearer placeholder-access",
    "content-type": "application/json",
  });
});

test("a failure keeps the text, says so, and can be retried", async ({ page }) => {
  const api = await openFamily(page);
  api.answerFeedback({ status: 500, json: { error: { code: "internal", message: "kaboom" } } });
  api.answerFeedback(FEEDBACK_OK);
  await openSheet(page);
  await field(page).fill("The week view is too small");
  await send(page).tap();

  await expect(status(page)).toContainText("your note wasn’t sent");
  await expect(sheet(page)).not.toContainText("kaboom");
  await expect(field(page)).toHaveValue("The week view is too small");
  await expect(field(page)).toBeEditable();
  await expect(send(page)).toBeEnabled();

  // Still there after closing and reopening, without the stale error.
  await cancel(page).tap();
  await openSheet(page);
  await expect(field(page)).toHaveValue("The week view is too small");
  await expect(status(page)).toHaveText("");
  await send(page).tap();
  await expect(status(page)).toHaveText("Sent. Thank you.");
  expect(api.count("POST", "/api/feedback")).toBe(2);
});

test("the daily limit (429) has its own message; a page that is not our API is not a success", async ({ page }) => {
  const api = await openFamily(page);
  api.answerFeedback({ status: 429, json: { error: { code: "rate_limited", message: "cap" } } });
  api.answerFeedback({ status: 429, json: { message: "Too Many Requests" } });
  api.answerFeedback({ status: 200, json: {} });
  await openSheet(page);
  await field(page).fill("One more thing");
  await send(page).tap();
  await expect(status(page)).toContainText("reached today’s limit");
  await expect(status(page)).toContainText("tomorrow");
  await expect(field(page)).toHaveValue("One more thing");
  await send(page).tap();
  await expect(status(page)).toContainText("in a minute");
  await send(page).tap();
  await expect(status(page)).toContainText("wasn’t sent");
  await expect(field(page)).toHaveValue("One more thing");
});

test("closing mid-send: the result is there on reopening", async ({ page }) => {
  const api = await openFamily(page);
  const held = deferred();
  api.answerFeedback({ ...FEEDBACK_OK, hold: held.promise });
  await openSheet(page);
  await field(page).fill("Slow network");
  await send(page).tap();
  await expect(status(page)).toHaveText("Sending…");
  await expect(send(page)).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(entry(page)).toBeFocused();
  held.release();
  await openSheet(page);
  await expect(status(page)).toHaveText("Sent. Thank you.");
  expect(api.count("POST", "/api/feedback")).toBe(1);
});

test("a retry after a rejected token is still sent as the person who wrote it", async ({ page }) => {
  const api = await openFamily(page);
  const [writer, next] = AGENDA.members;
  if (writer === undefined || next === undefined) throw new Error("fixture needs two members");
  // The gateway's own 401 (no error envelope) makes the client refresh its token and try once more.
  await page.route("https://cognito-idp.us-east-1.amazonaws.com/", (route) =>
    route.fulfill({ json: { AuthenticationResult: { AccessToken: "placeholder-access-2", ExpiresIn: 3600 } } }),
  );
  const held = deferred();
  api.answerFeedback({ status: 401, json: { message: "Unauthorized" }, hold: held.promise });
  api.answerFeedback(FEEDBACK_OK);

  await openSheet(page);
  await field(page).fill("From the first person");
  await send(page).tap();
  await expect(status(page)).toHaveText("Sending…");
  await page.keyboard.press("Escape");
  await actingAs(page).tap(); // The phone changes hands while the first attempt is in flight.
  await expect(actingAs(page)).toHaveAccessibleName(new RegExp(`^Acting as ${next.displayName}\\.`));
  held.release();

  await expect.poll(() => api.count("POST", "/api/feedback")).toBe(2);
  const members = api.requests.filter((r) => r.method === "POST").map((r) => r.headers["x-airhead-member"]);
  expect(members).toEqual([writer.memberId, writer.memberId]);
});

test("a cancelled draft is kept for its writer and never shown to the next person", async ({ page }) => {
  await open(page);
  await openSheet(page);
  await field(page).fill("Half a thought");
  await cancel(page).tap();
  await openSheet(page);
  await expect(field(page)).toHaveValue("Half a thought");
  await cancel(page).tap();

  await actingAs(page).tap();
  await expect(actingAs(page)).not.toHaveAccessibleName(new RegExp(memberName("mem_alex")));
  await openSheet(page);
  await expect(field(page)).toHaveValue("");
  await cancel(page).tap();

  for (let i = 1; i < AGENDA.members.length; i += 1) await actingAs(page).tap();
  await expect(actingAs(page)).toHaveAccessibleName(new RegExp(memberName("mem_alex")));
  await openSheet(page);
  await expect(field(page)).toHaveValue("Half a thought");
});

/* ----------------------------------------------------------- keyboard -- */

for (const { size, visible } of [
  { size: { width: 360, height: 740 }, visible: 420 },
  { size: { width: 740, height: 360 }, visible: 170 },
]) {
  test.describe(`keyboard up at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("the field, Send and a failure all stay in the visible part", async ({ page }) => {
      const api = await openFamily(page);
      api.answerFeedback({ status: 500, json: { error: { code: "internal", message: "x" } } });
      await openSheet(page);
      await setVisualViewportHeight(page, visible);
      await expect.poll(async () => (await box(page.locator(".phone"))).height).toBe(visible);
      await field(page).fill("line\n".repeat(30));

      const expectVisible = async (what: string) => {
        for (const [name, locator] of [["field", field(page)], ["Send", send(page)]] as const) {
          const b = await box(locator);
          expect(b.y, `${what}: ${name} top`).toBeGreaterThanOrEqual(0);
          expect(b.y + b.height, `${what}: ${name} bottom`).toBeLessThanOrEqual(visible);
          expect(b.height, `${what}: ${name} height`).toBeGreaterThanOrEqual(44);
        }
        expect(await horizontalOverflow(page), what).toEqual([]);
      };
      await expectVisible("typing");

      await send(page).tap();
      await expect(status(page)).toContainText("wasn’t sent");
      const s = await box(status(page));
      expect(s.y + s.height).toBeLessThanOrEqual(visible);
      // Sideways there are ~110px under the bar: error first, then the field, by
      // scrolling. The first keystroke clears the error and it all fits again.
      if (size.height > size.width) await expectVisible("failed");
    });

    test("closing with the keyboard up still returns focus to the entry", async ({ page }) => {
      await open(page);
      await openSheet(page);
      await setVisualViewportHeight(page, visible);
      await expect(page.locator(".phone")).toHaveAttribute("data-keyboard", "open");
      await cancel(page).tap();
      await setVisualViewportHeight(page, null);
      await expect(entry(page)).toBeFocused();
    });
  });
}

/* ------------------------------------------------------- mic and gate -- */

test("opening the form while the mic is listening closes the mic", async ({ page, agent }) => {
  await installFakeSpeech(page);
  await open(page);
  await page.locator("button.ph-mic").tap();
  await expect(page.locator(".ph-mic-status--live")).toBeVisible();
  await page.evaluate(() => window.__fakeSpeech?.say("add soccer", false));

  await openSheet(page);
  expect(await page.evaluate(() => window.__fakeSpeech?.abortCalls ?? 0)).toBe(1);
  await expect(page.locator(".ph-mic-status--live")).toHaveCount(0);
  // The words went to the chat's composer, not into the note.
  await expect(field(page)).toHaveValue("");
  await cancel(page).tap();
  await expect(page.locator("#ph-chat-input")).toHaveValue("add soccer");
  await expect(page.locator("button.ph-mic")).toHaveAttribute("aria-pressed", "false");
  expect(agent.requests).toEqual([]);
});

/** The gate as it must be once the form is out of the way: untouched, safe answer focused. */
async function expectGateIntact(page: Page, agent: AgentStub): Promise<void> {
  await expect(sheet(page)).toHaveCount(0);
  await expect(gate(page)).toBeVisible();
  await expect(gate(page).getByRole("button", { name: "Keep it" })).toBeFocused();
  await expect(gate(page).getByRole("button", { name: "Delete it" })).toBeEnabled();
  expect(agent.requests).toHaveLength(1);

  agent.reply({ reply: "Okay, I left it alone." });
  await page.keyboard.press("Enter");
  await expect(gate(page)).toHaveCount(0);
  expect(agent.requests[1]?.confirm).toEqual({ callId: "call_del_1", approved: false });
}

test("over an open gate: it cannot be answered, and is intact and safe afterwards", async ({ page, agent }) => {
  agent.reply(deleteGate("evt_w01"));
  await open(page);
  await ask(page, "delete standup today");
  await expect(gate(page)).toBeVisible();
  const del = await box(gate(page).getByRole("button", { name: "Delete it" }));

  await openSheet(page);
  await expect(field(page)).toBeFocused();
  // Neither the keyboard nor a finger can reach it: focus is refused, and a
  // tap where "Delete it" was lands on the form.
  await gate(page).getByRole("button", { name: "Delete it" }).evaluate((el: HTMLElement) => el.focus());
  await expect(field(page)).toBeFocused();
  await page.touchscreen.tap(del.x + del.width / 2, del.y + del.height / 2);
  await expect(sheet(page)).toBeVisible();
  await cancel(page).tap();
  await expectGateIntact(page, agent);
});

test("a gate that arrives while the form is open does not take the focus", async ({ page, agent }) => {
  const held = deferred();
  agent.reply(deleteGate("evt_w01"), { hold: held.promise });
  await open(page);
  await ask(page, "delete standup today");
  await expect(page.locator(".ph-chat__working")).toBeVisible();

  await openSheet(page);
  held.release();
  await expect(page.locator(".gate")).toBeAttached();
  await expect(field(page)).toBeFocused();
  await page.keyboard.type("still typing");
  await page.keyboard.press("Enter");
  await expect(field(page)).toHaveValue("still typing\n");
  await page.keyboard.press("Escape");
  await expectGateIntact(page, agent);
});

/* ----------------------------------------------- notes sent by the agent -- */

test("an agent-sent note shows 'Note sent', no calendar change, and no agenda re-fetch", async ({ page, agent }) => {
  const api = await openFamily(page);
  agent.reply({
    reply: "I passed that along.",
    actions: [{ tool: "send_feedback", status: "ok", detail: "fb_0123456789ab" }],
  });
  agent.reply({ reply: "I couldn't send that.", actions: [{ tool: "send_feedback", status: "error" }] });
  agent.reply({ reply: "Done.", actions: [{ tool: "some_future_tool", status: "ok" }] });
  const before = api.count("GET", "/api/agenda");
  expect(before).toBeGreaterThan(0);

  await ask(page, "tell them the week view is too small");
  await expect(page.locator(".ph-change")).toHaveText(["✓ Note sent"]);
  await expect(page.getByText("Calendar updated")).toHaveCount(0);

  await ask(page, "tell them again");
  await expect(page.locator(".ph-bubble--agent")).toHaveCount(2);
  await expect(page.locator(".ph-change")).toHaveCount(1);
  await page.waitForTimeout(250);
  expect(api.count("GET", "/api/agenda"), "no re-fetch for a note").toBe(before);
  expect(api.requests.filter((r) => r.path.includes("/events/"))).toEqual([]);

  // The control: an unknown tool still counts as a write and does re-fetch.
  await ask(page, "do something new");
  await expect(page.locator(".ph-change").last()).toHaveText("✓ Calendar updated");
  await expect.poll(() => api.count("GET", "/api/agenda")).toBe(before + 1);
});
