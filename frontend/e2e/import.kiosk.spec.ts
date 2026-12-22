/**
 * Calendar import on the kitchen display: only through the agent's reply. No
 * entry, no card, no request, and starting one is not a calendar change.
 */

import type { Page } from "@playwright/test";

import { ApiMode, expect, IMPORT_CONFIG, test } from "./helpers";

const BASE = "http://localhost:4173";
const nav = (page: Page) => page.getByRole("navigation", { name: "Day navigation" });

test("no import entry in the kiosk DOM, in fixture mode or signed in", async ({ page }) => {
  const expectNone = async () => {
    await expect(page.locator(".day")).toBeVisible();
    await nav(page).getByRole("button", { name: "Ask the calendar" }).click();
    await expect(page.locator("#chat-input")).toBeVisible();
    await expect(page.locator('input[type="file"], [class^="ph-"], [class*="import"]')).toHaveCount(0);
    await expect(page.getByText(/import|attach/i)).toHaveCount(0);
  };
  await page.goto("/");
  await expectNone();
  const api = new ApiMode();
  api.importConfig = IMPORT_CONFIG;
  await api.install(page, "family", BASE);
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await expectNone();
  expect(api.requests.filter((r) => r.path.includes("/imports"))).toEqual([]);
});

test("a start_import turn shows only the reply: no 'Calendar updated', no re-fetch, no polling", async ({ page, agent }) => {
  const api = new ApiMode();
  api.importConfig = IMPORT_CONFIG;
  await api.install(page, "family", BASE);
  agent.reply({
    reply: "I’m reading that calendar. Review it on your phone in a minute or two.",
    actions: [{ tool: "start_import", status: "ok", detail: "imp_1" }],
  });
  await page.goto("/");
  await expect(page.locator(".day")).toBeVisible();
  const before = api.count("GET", "/api/agenda");
  expect(before).toBeGreaterThan(0);
  await nav(page).getByRole("button", { name: "Ask the calendar" }).click();
  const input = page.locator("#chat-input");
  await input.fill("add the dates from https://example.org/calendar");
  await input.press("Enter");
  await expect(page.locator(".bubble--agent")).toHaveText(
    "I’m reading that calendar. Review it on your phone in a minute or two.",
  );
  await expect(page.getByText("Calendar updated")).toHaveCount(0);
  await expect(page.locator(".bubble__applied")).toHaveCount(0);
  await page.waitForTimeout(3_000);
  expect(api.count("GET", "/api/agenda"), "no re-fetch for an import").toBe(before);
  expect(api.requests.filter((r) => r.path.includes("/imports"))).toEqual([]);
});
