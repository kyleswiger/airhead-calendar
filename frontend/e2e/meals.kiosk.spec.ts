/**
 * Dinner on the kitchen display: one line per day, to read and not to tap.
 * That it fits at every tablet size is covered by `responsive.spec.ts`, which
 * runs in fixture mode and so has the lines on screen.
 */

import type { Page } from "@playwright/test";

import { ApiMode, MealsStub, expect, horizontalOverflow, mealRecord, test, TODAY } from "./helpers";

const BASE = "http://localhost:4173";
const nav = (page: Page, name: string) =>
  page.getByRole("navigation", { name: "Day navigation" }).getByRole("button", { name, exact: true });
const lines = (page: Page) => page.locator(".dinner-line");

async function open(page: Page): Promise<void> {
  await page.goto("/");
  await expect(page.locator(".shell .day")).toBeVisible();
}

test("fixture mode: the day view and the week view show the line, at 28px, without a tap target", async ({ page }) => {
  await open(page);
  await expect(lines(page)).toHaveText("Dinner: Tacos · fresh");
  await expect(lines(page)).toBeInViewport({ ratio: 1 });
  await nav(page, "Tomorrow").click();
  await expect(lines(page)).toHaveText("Dinner: leftovers (tacos)");
  await nav(page, "Next").click();
  await expect(lines(page)).toHaveCount(0);

  await nav(page, "Today").click();
  await nav(page, "Week").click();
  await expect(page.getByRole("region", { name: "Week view" })).toBeVisible();
  await expect(lines(page)).toHaveText([
    "Dinner: Tacos · fresh",
    "Dinner: leftovers (tacos)",
    "Dinner: Chili · fresh",
    "Dinner: leftovers (chili)",
    "Dinner: Pasta bake · fresh",
  ]);
  for (const el of await lines(page).all()) {
    expect(await el.evaluate((node) => parseFloat(getComputedStyle(node).fontSize))).toBeGreaterThanOrEqual(28);
  }
  await expect(page.getByRole("button", { name: /dinner/i })).toHaveCount(0);
  await lines(page).first().click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(await horizontalOverflow(page)).toEqual([]);
});

test("signed in: the plan comes from /family/api/meals, and a long title wraps", async ({ page }) => {
  await new ApiMode().install(page, "family", BASE);
  const stub = await new MealsStub(mealRecord(TODAY, "Slow-cooked pulled-pork sandwiches ".repeat(2).trim())).install(page);
  await open(page);
  await expect(lines(page)).toContainText("Slow-cooked");
  await nav(page, "Week").click();
  await expect(lines(page)).toHaveCount(1);
  expect(await horizontalOverflow(page)).toEqual([]);
  expect(stub.requests.map((r) => `${r.method} ${r.path}${r.query}`)).toEqual([
    "GET /family/api/meals?start=2026-09-30&end=2026-10-06",
  ]);
});

test("a failing /api/meals changes nothing on the screen", async ({ page }) => {
  await new ApiMode().install(page, "family", BASE);
  const stub = new MealsStub();
  stub.down = true;
  await stub.install(page);
  await open(page);
  await expect.poll(() => stub.requests.length).toBeGreaterThan(0);
  await page.waitForTimeout(250);
  await expect(page.locator(".day")).toHaveText("Nothing scheduled.");
  await expect(page.locator(".content__error, .status--stale")).toHaveCount(0);
});

test("the public demo shows no dinner and asks for none", async ({ page }) => {
  const asked: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/meals")) asked.push(request.url());
  });
  await new ApiMode().install(page, "demo", BASE);
  await page.goto("/");
  await page.getByRole("button", { name: "View the demo" }).click();
  await expect(page.locator(".shell .day")).toBeVisible();
  await nav(page, "Week").click();
  await expect(page.getByRole("region", { name: "Week view" })).toBeVisible();
  await page.waitForTimeout(250);
  await expect(page.getByText(/dinner/i)).toHaveCount(0);
  expect(asked).toEqual([]);
});

for (const { tool, before, after } of [
  { tool: "set_meal", before: [], after: ["Dinner: Tacos · fresh"] },
  { tool: "clear_meal", before: ["Dinner: Tacos · fresh"], after: [] },
]) {
  test(`${tool} by the agent: Dinner plan updated, and the line follows`, async ({ page, agent }) => {
    await new ApiMode().install(page, "family", BASE);
    const tacos = mealRecord(TODAY, "Tacos");
    const stub = await new MealsStub(...(before.length > 0 ? [tacos] : [])).install(page);
    await open(page);
    await expect(lines(page)).toHaveText(before);
    await page.getByRole("button", { name: "Ask the calendar" }).click();
    const chat = page.getByRole("dialog", { name: "Ask the calendar" });
    agent.reply({ reply: "Done.", actions: [{ tool, status: "ok", detail: TODAY }] });
    if (after.length > 0) stub.meals.set(TODAY, tacos);
    else stub.meals.clear();
    await chat.getByRole("textbox").fill("change dinner");
    await chat.getByRole("textbox").press("Enter");
    await expect(chat.locator(".bubble--agent")).toHaveText("Done.✓ Dinner plan updated");
    await expect(lines(page)).toHaveText(after);
  });
}
