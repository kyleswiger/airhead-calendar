/**
 * The phone surface (`src/phone/`), in fixture mode with the agent stubbed.
 * Real taps throughout: "the target is actually hittable" is part of the claim.
 */

import type { Page } from "@playwright/test";

import {
  type AgentStub,
  AGENDA,
  ApiMode,
  EVENTS,
  FIXED_NOW,
  FIXTURE_DELTA,
  box,
  deferred,
  deleteGate,
  expect,
  horizontalOverflow,
  installFakeSpeech,
  looseText,
  memberName,
  overlaps,
  setVisualViewportHeight,
  test,
  viewportSize,
  sized,
} from "./helpers";

const tabs = (page: Page) => page.getByRole("navigation", { name: "Sections" });
const tab = (page: Page, label: "Ask" | "Agenda" | "Routines") =>
  tabs(page).getByRole("button", { name: new RegExp(`^${label}`) });
const composer = (page: Page) => page.locator("#ph-chat-input");
const sendButton = (page: Page) => page.getByRole("button", { name: "Send", exact: true });
const askPanel = (page: Page) => page.locator(".ph-panel--ask");
const agendaPanel = (page: Page) => page.locator(".ph-panel--agenda");
const routinesPanel = (page: Page) => page.locator(".ph-panel--routines");
const actingAs = (page: Page) => page.getByRole("button", { name: /^Acting as / });

async function open(page: Page, path = "/"): Promise<void> {
  await page.goto(path);
  await expect(page.locator(".phone")).toBeVisible();
  // The agenda has loaded once the glance shows its rows (fixture data is synchronous-ish).
  await expect(page.locator(".ph-glance__rows, .ph-glance__note").first()).toBeVisible();
}

async function ask(page: Page, text: string): Promise<void> {
  await composer(page).tap();
  await composer(page).fill(text);
  await sendButton(page).tap();
}

/** Inside the viewport on both axes, with a pixel of rounding slack. */
async function expectInsideViewport(page: Page, selector: string): Promise<void> {
  const vp = await viewportSize(page);
  const b = await box(page.locator(selector));
  expect(b.x, `${selector} left`).toBeGreaterThanOrEqual(-1);
  expect(b.y, `${selector} top`).toBeGreaterThanOrEqual(-1);
  expect(b.x + b.width, `${selector} right`).toBeLessThanOrEqual(vp.width + 1);
  expect(b.y + b.height, `${selector} bottom`).toBeLessThanOrEqual(vp.height + 1);
}

/* ------------------------------------------------------------ surface -- */

test("renders the phone shell, not the kiosk", async ({ page }) => {
  await open(page);
  await expect(page.locator(".phone")).toHaveCount(1);
  await expect(page.locator(".shell")).toHaveCount(0);
  await expect(page.locator("html")).toHaveAttribute("data-surface", "phone");
  expect(await page.evaluate(() => [screen.width, screen.height, innerWidth])).toEqual([390, 844, 390]);
  expect(await page.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches)).toBe(true);
});

/* ----------------------------------------------------------- overflow -- */

const SIZES = [
  { width: 360, height: 740 },
  { width: 390, height: 844 },
  { width: 430, height: 932 },
  { width: 768, height: 1024 },
  { width: 740, height: 360 },
  { width: 844, height: 390 },
  { width: 932, height: 430 },
];

for (const size of SIZES) {
  test.describe(`at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("no horizontal overflow on any tab", async ({ page }) => {
      await open(page);
      await expect(page.locator(".phone")).toBeVisible();
      for (const label of ["Ask", "Agenda", "Routines"] as const) {
        await tab(page, label).tap();
        await expect(tab(page, label)).toHaveAttribute("aria-current", "page");
        if (label === "Routines") await expect(page.locator(".rtn-list")).toBeVisible();
        expect(await horizontalOverflow(page), `${label} tab`).toEqual([]);
      }
    });
  });
}

/* ---------------------------------------------------------------- nav -- */

test("every tab responds to a tap and is at least 44x44", async ({ page }) => {
  await open(page);
  await expect(tab(page, "Ask")).toHaveAttribute("aria-current", "page");
  await expect(askPanel(page)).toBeVisible();

  const panels = { Ask: askPanel, Agenda: agendaPanel, Routines: routinesPanel } as const;
  for (const label of ["Agenda", "Routines", "Ask"] as const) {
    const target = tab(page, label);
    const b = await box(target);
    expect(b.width, `${label} width`).toBeGreaterThanOrEqual(44);
    expect(b.height, `${label} height`).toBeGreaterThanOrEqual(44);
    await target.tap();
    await expect(target).toHaveAttribute("aria-current", "page");
    await expect(panels[label](page)).toBeVisible();
    for (const other of ["Ask", "Agenda", "Routines"] as const) {
      if (other === label) continue;
      await expect(tab(page, other)).not.toHaveAttribute("aria-current", "page");
      await expect(panels[other](page)).toBeHidden();
    }
  }
});

test("?tab=agenda opens on Agenda", async ({ page }) => {
  await page.goto("/?tab=agenda");
  await expect(tab(page, "Agenda")).toHaveAttribute("aria-current", "page");
  await expect(agendaPanel(page)).toBeVisible();
  await expect(askPanel(page)).toBeHidden();
});

/* ----------------------------------------------------------- composer -- */

test("composer is visible, unfocused on load, focusable by tap, and >= 16px", async ({ page }) => {
  await open(page);
  const input = composer(page);
  await expect(input).toBeVisible();
  await expectInsideViewport(page, "#ph-chat-input");
  await expect(input).not.toBeFocused();

  const fontSize = await input.evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
  expect(fontSize, "composer font-size (iOS zooms below 16px)").toBeGreaterThanOrEqual(16);

  await input.tap();
  await expect(input).toBeFocused();
});

test("a suggestion chip fills and focuses the composer but sends nothing", async ({ page, agent }) => {
  await open(page);
  const chips = page.getByRole("group", { name: "Suggestions" }).getByRole("button");
  await expect(chips.first()).toBeVisible();
  const text = (await chips.first().textContent()) ?? "";
  expect(text.length).toBeGreaterThan(0);

  await chips.first().tap();
  await expect(composer(page)).toHaveValue(text);
  await expect(composer(page)).toBeFocused();
  await expect(sendButton(page)).toBeEnabled();
  expect(agent.requests).toEqual([]);
});

test("the empty chat says events can be changed: a help line and a 'move' chip", async ({ page, agent }) => {
  await open(page);
  const help = page.getByText("Ask to add, move or remove anything.");
  const chip = page.getByRole("button", { name: "Move dentist to Friday at 3" });
  await expect(help).toBeVisible();
  await chip.tap();
  await expect(composer(page)).toHaveValue("Move dentist to Friday at 3");
  await expect(composer(page)).toBeFocused();
  expect(agent.requests).toEqual([]);

  agent.reply({ reply: "Moved." });
  await sendButton(page).tap();
  await expect(page.locator(".ph-bubble--agent")).toHaveText("Moved.");
  await expect(help).toHaveCount(0);
});

for (const { keyboard, ...size } of [
  { width: 360, height: 640, keyboard: 300 },
  { width: 740, height: 360, keyboard: 180 },
]) {
  test.describe(`empty chat, keyboard up at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("the help line and chips leave the composer in the visible part", async ({ page }) => {
      await open(page);
      const visible = size.height - keyboard;
      await composer(page).tap();
      await setVisualViewportHeight(page, visible);
      const bottom = () => box(page.locator(".ph-chat__composer")).then((b) => b.y + b.height);
      await expect.poll(bottom).toBeLessThanOrEqual(visible + 1);
      await expect(page.getByRole("button", { name: "Move dentist to Friday at 3" })).toBeAttached();
    });
  });
}

/* --------------------------------------------------------- agent turn -- */

test("bold and italic in a reply render as elements; tags and your own text stay text", async ({ page, agent }) => {
  agent.reply({ reply: "**Soccer** is at *4*.\n<b>not bold</b> and 2 * 3 * 4" });
  await open(page);
  await ask(page, "is **this** bold?");

  const reply = page.locator(".ph-bubble--agent .ph-bubble__text");
  await expect(reply.locator("strong")).toHaveText("Soccer");
  await expect(reply.locator("em")).toHaveText("4");
  await expect(reply.locator("b")).toHaveCount(0);
  await expect(reply).toHaveText("Soccer is at 4.\n<b>not bold</b> and 2 * 3 * 4");
  await expect(page.locator(".ph-bubble--you .ph-bubble__text")).toHaveText("is **this** bold?");
  await expect(page.locator(".ph-bubble--you strong")).toHaveCount(0);
});

test("a stubbed turn posts message/now/tz and shows the reply and a change card", async ({ page, agent }) => {
  const eventId = "evt_w13";
  const event = EVENTS[eventId];
  if (event === undefined) throw new Error("fixture lost evt_w13");
  agent.reply({ reply: "Added it.", actions: [{ tool: "create_event", status: "ok", eventId }] });

  await open(page);
  await ask(page, "add design review friday at 11");

  await expect(page.locator(".ph-bubble--agent")).toHaveText("Added it.");
  expect(agent.requests).toHaveLength(1);
  const body = agent.requests[0];
  expect(body?.message).toBe("add design review friday at 11");
  expect(body?.now).toBe(FIXED_NOW.toISOString());
  expect(body?.tz).toBe(AGENDA.range.tz);
  expect(body?.confirm).toBeUndefined();

  // Expected values come from the fixture itself, shifted the way api.ts shifts it.
  const offset = Math.round((Date.parse(event.startLocal.slice(0, 10)) - Date.parse(AGENDA.range.start)) / 86_400_000);
  const shifted = new Date(Date.parse(`${event.startLocal.slice(0, 10)}T00:00:00Z`) + FIXTURE_DELTA * 86_400_000);
  const day =
    offset === 0
      ? "Today"
      : offset === 1
        ? "Tomorrow"
        : `${shifted.toLocaleDateString("en-US", { weekday: "long", timeZone: "UTC" })}, ${shifted.toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" })}`;
  const time = (local: string) => {
    const h = Number(local.slice(11, 13));
    const m = Number(local.slice(14, 16));
    return new Date(Date.UTC(2000, 0, 1, h, m)).toLocaleTimeString("en-US", {
      hour: "numeric",
      minute: "2-digit",
      timeZone: "UTC",
    });
  };

  const card = page.locator("article.ph-change");
  await expect(card).toHaveCount(1);
  await expect(card.locator(".ph-change__verb")).toContainText("Added");
  await expect(card.locator(".ph-change__title")).toHaveText(event.title);
  await expect(card.locator(".ph-change__when")).toContainText(day);
  await expect(card.locator(".ph-change__when")).toContainText(looseText(`${time(event.startLocal)} – ${time(event.endLocal)}`));
  for (const id of event.memberIds) {
    await expect(card.locator(".ph-change__who")).toContainText(memberName(id));
  }
});

for (const tool of ["create_event", "update_event"]) {
  test(`"Change this" after ${tool} fills and focuses the composer and sends nothing`, async ({ page, agent }) => {
    const eventId = "evt_w13";
    const starter = `Change ${EVENTS[eventId]?.title} to `;
    agent.reply({ reply: "Done.", actions: [{ tool, status: "ok", eventId }] });
    await open(page);
    await ask(page, "design review friday at 11");

    const change = page.locator("article.ph-change").getByRole("button", { name: "Change this" });
    await expect(change).toBeVisible();
    const b = await box(change);
    expect(Math.min(b.width, b.height)).toBeGreaterThanOrEqual(44);
    expect(await horizontalOverflow(page)).toEqual([]);

    await page.locator(".ph-bubble--agent").tap();
    await composer(page).blur();
    await change.tap();
    await expect(composer(page)).toHaveValue(starter);
    await expect(composer(page)).toBeFocused();
    const caret = () => composer(page).evaluate((el) => (el as HTMLTextAreaElement).selectionStart);
    await expect.poll(caret).toBe(starter.length);

    // A second tap does not stack starters, and typed text is never lost.
    await change.tap();
    await expect(composer(page)).toHaveValue(starter);
    await composer(page).fill("also call grandma");
    await change.tap();
    await expect(composer(page)).toHaveValue(`also call grandma\n${starter}`);
    await change.tap();
    await expect(composer(page)).toHaveValue(`also call grandma\n${starter}`);
    expect(agent.requests, "only the first message was sent").toHaveLength(1);
  });
}

test("'Change this' is not offered for other changes, and is off while a gate is open", async ({ page, agent }) => {
  agent.reply({ reply: "Hidden.", actions: [{ tool: "set_visibility", status: "ok", eventId: "evt_w13" }] });
  agent.reply({ reply: "Added.", actions: [{ tool: "create_event", status: "ok", eventId: "evt_w13" }] });
  agent.reply(deleteGate("evt_w01"));
  await open(page);
  const change = page.getByRole("button", { name: "Change this" });

  await ask(page, "hide the design review");
  await expect(page.locator("article.ph-change")).toHaveCount(1);
  await expect(change).toHaveCount(0);

  await ask(page, "add design review");
  await expect(change).toBeEnabled();

  await ask(page, "delete standup today");
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await expect(change).toBeDisabled();
});

/* ------------------------------------------------- confirmation gate -- */

const GATE_SIZES = [
  { width: 390, height: 844 },
  { width: 360, height: 740 },
  { width: 740, height: 360 },
];

/**
 * Sends a message that comes back as a delete gate. A second draft is typed
 * while the first turn is in flight, so the "composer cannot send" checks
 * have something real to (not) send.
 */
async function openGate(page: Page, agent: AgentStub): Promise<void> {
  const held = deferred();
  agent.reply(deleteGate("evt_w01"), { hold: held.promise });
  await open(page);
  await ask(page, "delete standup today");
  await expect(page.locator(".ph-chat__working")).toBeVisible();
  await composer(page).fill("and another thing");
  held.release();
  await expect(page.getByRole("alertdialog")).toBeVisible();
}

for (const size of GATE_SIZES) {
  test.describe(`gate at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("is on screen, safe by default, and blocks the composer", async ({ page, agent }) => {
      await openGate(page, agent);
      const gate = page.getByRole("alertdialog");
      const keep = gate.getByRole("button", { name: "Keep it" });
      const del = gate.getByRole("button", { name: "Delete it" });

      await expectInsideViewport(page, ".gate");
      await expect(keep).toBeFocused();

      const k = await box(keep);
      const d = await box(del);
      expect(k.height, "Keep it height").toBeGreaterThanOrEqual(48);
      expect(d.height, "Delete it height").toBeGreaterThanOrEqual(48);
      expect(overlaps(k, d), "buttons overlap").toBe(false);
      expect(k.width, "the safe answer is the wider target").toBeGreaterThan(d.width);

      // The destructive answer is never the bottom-most control in the gate.
      const bottoms = await gate.getByRole("button").evaluateAll((els) =>
        els.map((el) => ({ name: el.textContent ?? "", bottom: el.getBoundingClientRect().bottom })),
      );
      const lowest = bottoms.reduce((a, b) => (b.bottom > a.bottom ? b : a));
      expect(lowest.name).not.toContain("Delete");

      await expect(composer(page)).toBeDisabled();
      await expect(composer(page)).toHaveValue("and another thing");
      await expect(sendButton(page)).toBeDisabled();
      // A real key press would land on the focused "Keep it", so the Enter is
      // delivered to the composer itself, plus a direct form submit.
      await composer(page).dispatchEvent("keydown", { key: "Enter", code: "Enter", bubbles: true });
      await page.locator(".ph-chat__composer").evaluate((form: HTMLFormElement) => form.requestSubmit());
      await expect(page.getByRole("alertdialog")).toBeVisible();
      // Proving a request was NOT made needs a beat for a wrong one to arrive.
      await page.waitForTimeout(250);
      expect(agent.requests).toHaveLength(1);
    });
  });
}

test("Keep it posts approved: false and shows no change card", async ({ page, agent }) => {
  await openGate(page, agent);
  agent.reply({ reply: "Okay, I left it alone." });
  await page.getByRole("button", { name: "Keep it" }).tap();

  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  await expect(page.locator(".ph-bubble--agent").last()).toHaveText("Okay, I left it alone.");
  expect(agent.requests).toHaveLength(2);
  expect(agent.requests[1]?.confirm).toEqual({ callId: "call_del_1", approved: false });
  expect(agent.requests[1]?.conversationId).toBe("cnv_test");
  await expect(page.locator(".ph-change")).toHaveCount(0);
});

test("Delete it posts approved: true and shows a Deleted card", async ({ page, agent }) => {
  await openGate(page, agent);
  agent.reply({ reply: "Deleted.", actions: [{ tool: "delete_event", status: "ok", eventId: "evt_w01" }] });
  await page.getByRole("button", { name: "Delete it" }).tap();

  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  expect(agent.requests).toHaveLength(2);
  expect(agent.requests[1]?.confirm).toEqual({ callId: "call_del_1", approved: true });
  const card = page.locator(".ph-change--removed");
  await expect(card).toBeVisible();
  await expect(card.locator(".ph-change__verb")).toContainText("Deleted");
  await expect(card).toContainText(EVENTS["evt_w01"]?.title ?? "missing");
});

test("the gate survives a tab switch, and the Ask tab shows a badge meanwhile", async ({ page, agent }) => {
  await openGate(page, agent);
  await tab(page, "Agenda").tap();
  await expect(agendaPanel(page)).toBeVisible();
  await expect(tab(page, "Ask")).toHaveAccessibleName(/waiting for your answer/);
  await expect(tab(page, "Ask").locator(".ph-tab__badge--pending")).toBeVisible();

  await tab(page, "Routines").tap();
  await expect(tab(page, "Ask").locator(".ph-tab__badge--pending")).toBeVisible();

  await tab(page, "Ask").tap();
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await expect(page.getByRole("button", { name: "Keep it" })).toBeVisible();
  // Back on Ask, focus is on the safe answer again, never the affirmative.
  await expect(page.getByRole("button", { name: "Keep it" })).toBeFocused();
  await expect(tab(page, "Ask").locator(".ph-tab__badge")).toHaveCount(0);
  await expect(composer(page)).toBeDisabled();
  expect(agent.requests).toHaveLength(1);
});

/* ------------------------------------------------------------- agenda -- */

test("agenda: seven days from today, names as text, busy band expands", async ({ page }) => {
  await open(page);
  await tab(page, "Agenda").tap();
  const days = agendaPanel(page).locator("section.day");
  await expect(days).toHaveCount(7);
  await expect(days.first().locator(".day__heading")).toHaveText(/^Today/);
  await expect(days.nth(1).locator(".day__heading")).toHaveText(/^Tomorrow/);

  // Identity is never colour alone: every member tag carries a visible name.
  const tags = agendaPanel(page).locator(".member-tag");
  expect(await tags.count()).toBeGreaterThan(0);
  const names = await tags.locator(".member-tag__name").allTextContents();
  expect(names.every((n) => n.trim().length > 0)).toBe(true);
  for (const member of AGENDA.members) {
    expect(names, `${member.displayName} appears by name`).toContain(member.displayName);
  }

  const busyRow = AGENDA.days[0]?.rows.find((r) => r.kind === "busy");
  const firstTitle = EVENTS[busyRow?.eventIds?.[0] ?? ""]?.title;
  if (firstTitle === undefined) throw new Error("fixture day one has no busy band");
  const band = days.first().locator("button.busy");
  await expect(band).toHaveAttribute("aria-expanded", "false");
  await band.tap();
  await expect(band).toHaveAttribute("aria-expanded", "true");
  await expect(days.first().locator(".busy__panel")).toContainText(firstTitle);
});

/* ----------------------------------------------- routines and actor -- */

test("routines: list renders, Done today responds, close returns to Ask", async ({ page }) => {
  await open(page);
  await tab(page, "Routines").tap();
  const dialog = page.getByRole("dialog", { name: "Routines" });
  await expect(dialog).toBeVisible();
  const done = dialog.getByRole("button", { name: /^Mark .* done today$/ }).first();
  await expect(done).toBeVisible();
  const label = (await done.getAttribute("aria-label")) ?? "";
  const routine = label.replace(/^Mark /, "").replace(/ done today$/, "");

  await done.tap();
  await expect(dialog.locator(".routines__undo")).toContainText(`“${routine}” marked done today`);

  await dialog.getByRole("button", { name: "Close routines" }).tap();
  await expect(tab(page, "Ask")).toHaveAttribute("aria-current", "page");
  await expect(askPanel(page)).toBeVisible();
  await expect(routinesPanel(page)).toHaveCount(0);
});

test("the Acting as control is on every tab and cycles to the next member", async ({ page }) => {
  const [first, second] = AGENDA.members;
  if (first === undefined || second === undefined) throw new Error("fixture needs two members");
  await open(page);
  for (const label of ["Ask", "Agenda", "Routines"] as const) {
    await tab(page, label).tap();
    await expect(actingAs(page)).toBeVisible();
    await expect(actingAs(page)).toHaveAccessibleName(new RegExp(`^Acting as ${first.displayName}\\.`));
  }
  await tab(page, "Agenda").tap();
  await actingAs(page).tap();
  await expect(actingAs(page)).toHaveAccessibleName(new RegExp(`^Acting as ${second.displayName}\\.`));
  // Handing the phone over keeps the person on the tab they were on.
  await expect(tab(page, "Agenda")).toHaveAttribute("aria-current", "page");
});

/* ------------------------------------------------------------- speech -- */

test.describe("push-to-talk", () => {
  const mic = (page: Page) => page.locator("button.ph-mic");
  const listening = (page: Page) => page.getByRole("status").filter({ hasText: "Listening" });

  test("dictation fills the composer and never sends", async ({ page, agent }) => {
    await installFakeSpeech(page);
    await open(page);
    await expect(mic(page)).toBeVisible();
    await expect(mic(page)).toHaveAttribute("aria-pressed", "false");

    await mic(page).tap();
    await expect(mic(page)).toHaveAttribute("aria-pressed", "true");
    await expect(listening(page)).toBeVisible();
    expect(await page.evaluate(() => window.__fakeSpeech?.startCalls)).toBe(1);

    await page.evaluate(() => {
      window.__fakeSpeech?.say("add soccer", false);
      window.__fakeSpeech?.say("add soccer thursday at 4", true);
      window.__fakeSpeech?.end();
    });
    await expect(composer(page)).toHaveValue("add soccer thursday at 4");
    await expect(listening(page)).toHaveCount(0);
    await expect(mic(page)).toHaveAttribute("aria-pressed", "false");
    expect(agent.requests).toEqual([]);
  });

  // The owner approved the family household on 2026-12-25 (`voicePolicy.ts`).
  for (const realm of ["family", "demo"] as const) {
    test(`the mic is offered in the ${realm} realm`, async ({ page, agent }) => {
      await installFakeSpeech(page);
      await new ApiMode().install(page, realm, "http://localhost:4173");
      await page.goto("/");
      if (realm === "demo") await page.getByRole("button", { name: "View the demo" }).tap();
      else await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
      await expect(mic(page)).toBeEnabled();

      await mic(page).tap();
      await expect(page.locator(".ph-mic-status--live")).toContainText("browser's speech service");
      expect(agent.requests).toEqual([]);
    });
  }

  test("no recogniser, no mic button", async ({ page }) => {
    await installFakeSpeech(page, { absent: true });
    await open(page);
    expect(await page.evaluate(() => [typeof window.SpeechRecognition, typeof window.webkitSpeechRecognition])).toEqual([
      "undefined",
      "undefined",
    ]);
    await expect(composer(page)).toBeVisible();
    await expect(mic(page)).toHaveCount(0);
  });

  // The Ask panel stays mounted behind the other tabs, so its indicator would
  // be out of sight: leaving Ask has to close the mic, not just hide the bar.
  test("switching tabs while listening closes the mic", async ({ page, agent }) => {
    await installFakeSpeech(page);
    await open(page);
    await mic(page).tap();
    await expect(listening(page)).toBeVisible();
    await page.evaluate(() => window.__fakeSpeech?.say("add soccer", false));

    await tab(page, "Agenda").tap();
    await expect(agendaPanel(page)).toBeVisible();
    await expect.poll(() => page.evaluate(() => window.__fakeSpeech?.abortCalls ?? 0)).toBeGreaterThan(0);

    await tab(page, "Ask").tap();
    await expect(listening(page)).toHaveCount(0);
    await expect(mic(page)).toHaveAttribute("aria-pressed", "false");
    // What was heard is kept for review, and nothing was sent.
    await expect(composer(page)).toHaveValue("add soccer");
    expect(agent.requests).toEqual([]);
  });

  test("a gate arriving while listening closes the mic", async ({ page, agent }) => {
    await installFakeSpeech(page);
    const held = deferred();
    agent.reply(deleteGate("evt_w01"), { hold: held.promise });
    await open(page);
    await ask(page, "delete standup today");
    await expect(page.locator(".ph-chat__working")).toBeVisible();

    await mic(page).tap();
    await expect(listening(page)).toBeVisible();
    held.release();

    await expect(page.getByRole("alertdialog")).toBeVisible();
    await expect(listening(page)).toHaveCount(0);
    await expect(mic(page)).toHaveAttribute("aria-pressed", "false");
    await expect(mic(page)).toBeDisabled();
    expect(await page.evaluate(() => (window.__fakeSpeech?.stopCalls ?? 0) + (window.__fakeSpeech?.abortCalls ?? 0))).toBeGreaterThan(0);
  });
});

/* ------------------------------------------------------------ install -- */

test("manifest: standalone, named, 192 + 512 icons that all resolve", async ({ page, request }) => {
  await page.goto("/");
  const href = await page.locator('link[rel="manifest"]').getAttribute("href");
  expect(href).toBeTruthy();
  const manifestUrl = new URL(href ?? "", page.url());
  const res = await request.get(manifestUrl.href);
  expect(res.status()).toBe(200);
  const manifest = (await res.json()) as {
    name?: string;
    start_url?: string;
    display?: string;
    icons?: { src: string; sizes?: string }[];
    shortcuts?: { icons?: { src: string }[] }[];
  };
  expect(manifest.name).toBeTruthy();
  expect(manifest.start_url).toBeTruthy();
  expect(manifest.display).toBe("standalone");
  const sizes = (manifest.icons ?? []).flatMap((i) => (i.sizes ?? "").split(/\s+/));
  expect(sizes).toContain("192x192");
  expect(sizes).toContain("512x512");

  const srcs = [
    ...(manifest.icons ?? []).map((i) => i.src),
    ...(manifest.shortcuts ?? []).flatMap((s) => (s.icons ?? []).map((i) => i.src)),
  ];
  for (const src of new Set(srcs)) {
    const icon = await request.get(new URL(src, manifestUrl).href);
    expect(icon.status(), src).toBe(200);
    expect(icon.headers()["content-type"] ?? "", src).toMatch(/^image\//);
  }
});
