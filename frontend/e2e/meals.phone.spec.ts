/**
 * Dinner planning (`docs/MEALS-CONTRACT.md`) on the phone: the line under each
 * day of the agenda and the sheet behind it. Fixture mode for how it looks and
 * handles; the wire is checked in API mode against `MealsStub`.
 */

import type { Page } from "@playwright/test";

import { mealsAllowed } from "../src/phone/mealsPolicy";
import {
  AGENDA,
  ApiMode,
  MealsStub,
  box,
  expect,
  horizontalOverflow,
  mealRecord,
  setVisualViewportHeight,
  sized,
  test,
  TODAY,
} from "./helpers";

const BASE = "http://localhost:4173";
const TOMORROW = "2026-10-01";
const DAY_3 = "2026-10-02";

const day = (page: Page, index: number) => page.locator(".ph-agenda section.day").nth(index);
const line = (page: Page, index: number) => day(page, index).locator(".ph-dinner");
const sheet = (page: Page) => page.getByRole("dialog", { name: "Dinner" });
const title = (page: Page) => sheet(page).getByRole("textbox", { name: "What’s for dinner?" });
const servings = (page: Page) => sheet(page).getByRole("textbox", { name: "Servings" });
const eaters = (page: Page) => sheet(page).getByRole("textbox", { name: "People eating" });
const note = (page: Page) => sheet(page).getByRole("textbox", { name: "Note" });
const kind = (page: Page, name: "Fresh" | "Leftovers") => sheet(page).getByRole("radio", { name });
const save = (page: Page) => sheet(page).getByRole("button", { name: "Save" });
const cancel = (page: Page) => sheet(page).getByRole("button", { name: "Cancel" });
const remove = (page: Page) => sheet(page).getByRole("button", { name: "Remove" });

async function open(page: Page): Promise<void> {
  await page.goto("/?tab=agenda");
  await expect(page.locator(".ph-agenda section.day")).toHaveCount(7);
}

async function openFamily(page: Page, stub: MealsStub, actor = "mem_alex"): Promise<ApiMode> {
  const api = new ApiMode();
  await page.addInitScript((id) => window.localStorage.setItem("airhead.member.family", id), actor);
  await api.install(page, "family", BASE);
  await stub.install(page);
  await open(page);
  const name = AGENDA.members.find((m) => m.memberId === actor)?.displayName ?? "";
  await expect(page.getByRole("button", { name: new RegExp(`^Acting as ${name}\\.`) })).toBeVisible();
  return api;
}

/* ------------------------------------------------------ who may see it -- */

test("policy: family and fixture mode, never the public demo", () => {
  expect(mealsAllowed("family", false)).toBe(true);
  expect(mealsAllowed("demo", true)).toBe(true);
  expect(mealsAllowed("demo", false)).toBe(false);
});

test("the public demo shows no dinner and asks for none", async ({ page }) => {
  const asked: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/meals")) asked.push(request.url());
  });
  await new ApiMode().install(page, "demo", BASE);
  await page.goto("/?tab=agenda");
  await page.getByRole("button", { name: "View the demo" }).tap();
  await expect(page.locator(".ph-agenda section.day")).toHaveCount(7);
  await page.waitForTimeout(250);
  await expect(page.getByText(/dinner/i)).toHaveCount(0);
  expect(asked).toEqual([]);
});

test("a minor reads the plan and has nothing to change it with", async ({ page }) => {
  const stub = new MealsStub(mealRecord(TODAY, "Tacos"));
  await openFamily(page, stub, "mem_riley");
  await expect(line(page, 0)).toHaveText("Dinner: Tacos · fresh");
  await expect(page.locator(".ph-dinner")).toHaveCount(1);
  await expect(page.getByRole("button", { name: /dinner/i })).toHaveCount(0);
  await line(page, 0).tap();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(stub.requests[0]?.member).toBe("mem_riley");
});

/* ----------------------------------------------------------- the line -- */

test("fixture mode: a line for each planned day, Plan dinner on the others", async ({ page }) => {
  await open(page);
  await expect(page.locator(".ph-dinner")).toHaveText([
    "Dinner: Tacos · fresh",
    "Dinner: leftovers (tacos)",
    "Plan dinner",
    "Dinner: Chili · fresh",
    "Dinner: leftovers (chili)",
    "Plan dinner",
    "Dinner: Pasta bake · fresh",
  ]);
  for (const el of await page.locator(".ph-dinner").all()) {
    expect((await box(el)).height).toBeGreaterThanOrEqual(44);
  }
  expect(await horizontalOverflow(page)).toEqual([]);
});

test("a leftover day is named after its source when that is known, else after itself", async ({ page }) => {
  await openFamily(
    page,
    new MealsStub(
      mealRecord(TODAY, "Chili bowls", { kind: "leftover", leftoverFrom: "2026-09-29" }),
      mealRecord(TOMORROW, "BBQ ribs"),
      mealRecord(DAY_3, "Ribs again", { kind: "leftover", leftoverFrom: TOMORROW }),
      mealRecord("2026-10-03", "Leftovers", { kind: "leftover" }),
    ),
  );
  await expect(line(page, 0)).toHaveText("Dinner: leftovers (chili bowls)");
  await expect(line(page, 2)).toHaveText("Dinner: leftovers (BBQ ribs)");
  await expect(line(page, 3)).toHaveText("Dinner: leftovers");
});

test("a failing /api/meals leaves the agenda as it was, and offers no blind planning", async ({ page }) => {
  const stub = new MealsStub();
  stub.down = true;
  await openFamily(page, stub);
  await expect.poll(() => stub.requests.length).toBeGreaterThan(0);
  await page.waitForTimeout(250);
  await expect(page.locator(".ph-agenda section.day")).toHaveCount(7);
  await expect(day(page, 0)).toContainText("Nothing scheduled.");
  await expect(page.locator(".ph-dinner")).toHaveCount(0);
  await expect(page.locator(".ph-agenda__error, .ph-agenda__stale, .status--stale")).toHaveCount(0);
});

/* ---------------------------------------------------------- the wire -- */

test("reads the visible week in one request, as the acting member", async ({ page }) => {
  const stub = new MealsStub();
  await openFamily(page, stub);
  await expect(line(page, 0)).toHaveText("Plan dinner");
  expect(stub.requests).toEqual([
    { method: "GET", path: "/family/api/meals", query: "?start=2026-09-30&end=2026-10-06", member: "mem_alex", body: null },
  ]);
});

test("plan a dinner: POST with only the fields that were filled in", async ({ page }) => {
  const stub = new MealsStub();
  await openFamily(page, stub);
  await line(page, 1).tap();
  await expect(sheet(page)).toContainText("Thursday, Oct 1");
  await expect(title(page)).toBeFocused();
  await expect(save(page)).toBeDisabled();
  await expect(remove(page)).toHaveCount(0);
  await title(page).fill("  Tacos ");
  await save(page).tap();
  await expect(sheet(page)).toHaveCount(0);
  await expect(line(page, 1)).toHaveText("Dinner: Tacos · fresh");
  await expect(line(page, 1)).toBeFocused();

  await line(page, 2).tap();
  await title(page).fill("Chili");
  await kind(page, "Leftovers").check();
  await servings(page).fill("6");
  await eaters(page).fill("4");
  await expect(sheet(page)).toContainText("2 portions left over");
  await note(page).fill("Mild for one bowl");
  await save(page).tap();
  await expect(line(page, 2)).toHaveText("Dinner: leftovers (chili)");

  expect(stub.writes).toEqual([
    { call: "POST /family/api/meals", body: { date: TOMORROW, title: "Tacos", kind: "fresh" } },
    {
      call: "POST /family/api/meals",
      body: { date: DAY_3, title: "Chili", kind: "leftover", servings: 6, eaters: 4, note: "Mild for one bowl" },
    },
  ]);
  // Each write is followed by a fresh read.
  await expect.poll(() => stub.requests.filter((r) => r.method === "GET").length).toBe(3);
});

test("change a dinner: PATCH with only what changed, null for what was cleared", async ({ page }) => {
  const stub = new MealsStub(mealRecord(TODAY, "Tacos", { servings: 4, eaters: 3, note: "Hot sauce" }));
  await openFamily(page, stub);
  await line(page, 0).tap();
  await expect(title(page)).toHaveValue("Tacos");
  await expect(kind(page, "Fresh")).toBeChecked();
  await expect(servings(page)).toHaveValue("4");
  await expect(eaters(page)).toHaveValue("3");
  await expect(note(page)).toHaveValue("Hot sauce");
  await expect(sheet(page)).toContainText("1 portion left over");

  await servings(page).fill("6");
  await note(page).fill("");
  await save(page).tap();
  await expect(sheet(page)).toHaveCount(0);
  expect(stub.writes).toEqual([{ call: `PATCH /family/api/meals/${TODAY}`, body: { servings: 6, note: null } }]);

  // Nothing changed, nothing sent.
  await line(page, 0).tap();
  await expect(sheet(page)).toContainText("3 portions left over");
  await save(page).tap();
  await expect(sheet(page)).toHaveCount(0);
  expect(stub.writes).toHaveLength(1);
});

test("a leftover day turned fresh, or renamed, lets go of the day it came from", async ({ page }) => {
  const stub = new MealsStub(
    mealRecord(TODAY, "Tacos"),
    mealRecord(TOMORROW, "Tacos", { kind: "leftover", leftoverFrom: TODAY }),
    mealRecord(DAY_3, "Tacos", { kind: "leftover", leftoverFrom: TODAY }),
  );
  await openFamily(page, stub);
  await line(page, 1).tap();
  await kind(page, "Fresh").check();
  await save(page).tap();
  await expect(line(page, 1)).toHaveText("Dinner: Tacos · fresh");
  await line(page, 2).tap();
  await title(page).fill("Soup");
  await save(page).tap();
  await expect(line(page, 2)).toHaveText("Dinner: leftovers (soup)");
  expect(stub.writes).toEqual([
    { call: `PATCH /family/api/meals/${TOMORROW}`, body: { kind: "fresh", leftoverFrom: null } },
    { call: `PATCH /family/api/meals/${DAY_3}`, body: { title: "Soup", leftoverFrom: null } },
  ]);
});

test("remove a dinner: DELETE, and the day can be planned again", async ({ page }) => {
  const stub = new MealsStub(mealRecord(TODAY, "Tacos"));
  await openFamily(page, stub);
  await line(page, 0).tap();
  await remove(page).tap();
  await expect(sheet(page)).toHaveCount(0);
  await expect(line(page, 0)).toHaveText("Plan dinner");
  await expect(line(page, 0)).toBeFocused();
  expect(stub.writes).toEqual([{ call: `DELETE /family/api/meals/${TODAY}`, body: null }]);
});

test("a dinner the agent planned shows up without a reload", async ({ page, agent }) => {
  const stub = new MealsStub();
  await openFamily(page, stub);
  await expect(line(page, 0)).toHaveText("Plan dinner");
  agent.reply({ reply: "Tacos it is.", actions: [{ tool: "set_meal", status: "ok" }] });
  stub.meals.set(TODAY, mealRecord(TODAY, "Tacos"));
  await page.getByRole("button", { name: /^Ask/ }).tap();
  await page.locator("#ph-chat-input").fill("tacos tonight");
  await page.locator(".ph-chat__send").tap();
  await expect(line(page, 0)).toHaveText("Dinner: Tacos · fresh");
});

test("the agent's dinner changes say Dinner plan updated, once a turn, and the line follows", async ({ page, agent }) => {
  const stub = new MealsStub(mealRecord(TODAY, "Tacos"));
  await openFamily(page, stub);
  await expect(line(page, 0)).toHaveText("Dinner: Tacos · fresh");
  agent.reply({
    reply: "Moved it to tomorrow.",
    actions: [
      { tool: "clear_meal", status: "ok", detail: TODAY },
      { tool: "set_meal", status: "ok", detail: TOMORROW },
    ],
  });
  stub.meals.clear();
  stub.meals.set(TOMORROW, mealRecord(TOMORROW, "Tacos"));
  await page.getByRole("button", { name: /^Ask/ }).tap();
  await page.locator("#ph-chat-input").fill("tacos tomorrow instead");
  await page.locator(".ph-chat__send").tap();
  await expect(page.locator(".ph-change")).toHaveText(["✓ Dinner plan updated"]);
  await expect(page.getByText("Calendar updated")).toHaveCount(0);
  await expect(line(page, 0)).toHaveText("Plan dinner");
  await expect(line(page, 1)).toHaveText("Dinner: Tacos · fresh");
});

test("a dinner change that failed says nothing", async ({ page, agent }) => {
  await openFamily(page, new MealsStub());
  agent.reply({ reply: "Only a grown-up can.", actions: [{ tool: "set_meal", status: "error", detail: "forbidden" }] });
  await page.getByRole("button", { name: /^Ask/ }).tap();
  await page.locator("#ph-chat-input").fill("tacos tonight");
  await page.locator(".ph-chat__send").tap();
  await expect(page.locator(".ph-bubble--agent")).toHaveText("Only a grown-up can.");
  await expect(page.locator(".ph-change")).toHaveCount(0);
});

/* ---------------------------------------------------------- failures -- */

test("a 403 is said in plain words, and what was typed stays", async ({ page }) => {
  const stub = new MealsStub();
  stub.refusals.push(403);
  await openFamily(page, stub);
  await line(page, 0).tap();
  await title(page).fill("Tacos");
  await save(page).tap();
  await expect(sheet(page).locator(".ph-meal__status")).toHaveText("Only the adults in the family can change dinner.");
  await expect(title(page)).toHaveValue("Tacos");
  await expect(save(page)).toBeFocused();
  await cancel(page).tap();
  await expect(line(page, 0)).toHaveText("Plan dinner");
});

test("a dinner removed by someone else meanwhile can be put back, or stay removed", async ({ page }) => {
  const stub = new MealsStub(mealRecord(TODAY, "Tacos"), mealRecord(TOMORROW, "Chili"));
  await openFamily(page, stub);
  await line(page, 0).tap();
  stub.meals.clear();
  await title(page).fill("Tacos again");
  await save(page).tap();
  await expect(sheet(page).locator(".ph-meal__status")).toContainText("Save again to put it back");
  await save(page).tap();
  await expect(line(page, 0)).toHaveText("Dinner: Tacos again · fresh");
  expect(stub.writes.map((w) => w.call)).toEqual([
    `PATCH /family/api/meals/${TODAY}`,
    "POST /family/api/meals",
  ]);

  stub.meals.set(TOMORROW, mealRecord(TOMORROW, "Chili"));
  await page.reload();
  await line(page, 1).tap();
  stub.meals.delete(TOMORROW);
  await remove(page).tap();
  await expect(sheet(page)).toHaveCount(0);
  await expect(line(page, 1)).toHaveText("Plan dinner");
});

/* --------------------------------------------------------- the sheet -- */

test("Escape and Cancel close it and give focus back; focus stays inside while it is open", async ({ page }) => {
  await open(page);
  for (const close of [() => page.keyboard.press("Escape"), () => cancel(page).tap()]) {
    await line(page, 0).tap();
    await expect(sheet(page)).toBeFocused();
    await expect(page.locator(".ph-shell")).toHaveAttribute("inert", "");
    for (const key of ["Shift+Tab", ...Array<string>(9).fill("Tab"), ...Array<string>(9).fill("Shift+Tab")]) {
      await page.keyboard.press(key);
      expect(await page.evaluate(() => document.activeElement?.closest('[role="dialog"]') !== null), key).toBe(true);
    }
    await close();
    await expect(sheet(page)).toHaveCount(0);
    await expect(line(page, 0)).toBeFocused();
  }
});

test("numbers only, within the contract's limits", async ({ page }) => {
  await open(page);
  await line(page, 2).tap();
  await title(page).fill("x".repeat(100));
  await expect(title(page)).toHaveValue("x".repeat(80));
  await servings(page).fill("5a");
  await expect(servings(page)).toHaveValue("5");
  await servings(page).fill("51");
  await expect(sheet(page)).toContainText("From 1 to 50");
  await expect(save(page)).toBeDisabled();
  await servings(page).fill("50");
  await eaters(page).fill("0");
  await expect(sheet(page)).toContainText("From 1 to 20");
  await expect(save(page)).toBeDisabled();
  await eaters(page).fill("20");
  await expect(sheet(page)).toContainText("30 portions left over");
  await expect(save(page)).toBeEnabled();
});

for (const size of [
  { width: 360, height: 740 },
  { width: 390, height: 844 },
  { width: 844, height: 390 },
  { width: 744, height: 1133 },
]) {
  test.describe(`at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("the sheet fits, its targets are finger-sized, and Save stays above the keyboard", async ({ page }) => {
      await page.goto("/?surface=phone&tab=agenda");
      await line(page, 0).tap();
      expect(await horizontalOverflow(page)).toEqual([]);
      for (const el of await sheet(page).locator("button, input, textarea").all()) {
        const b = await box(el);
        expect(Math.min(b.width, b.height)).toBeGreaterThanOrEqual(44);
      }
      for (const el of await sheet(page).locator(".ph-meal__field").all()) {
        expect(await el.evaluate((node) => parseFloat(getComputedStyle(node).fontSize))).toBeGreaterThanOrEqual(16);
      }
      await remove(page).scrollIntoViewIfNeeded();
      await expect(remove(page)).toBeInViewport({ ratio: 1 });
      await note(page).focus();
      const visible = Math.round(size.height * 0.5);
      await setVisualViewportHeight(page, visible);
      await expect.poll(async () => (await box(sheet(page))).height).toBeLessThanOrEqual(visible);
      const b = await box(save(page));
      expect(b.y + b.height).toBeLessThanOrEqual(visible);
    });
  });
}
