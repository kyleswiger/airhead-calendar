/**
 * Feedback on the kitchen display: only through the agent's reply. No entry,
 * no form, and an agent-sent note is not reported as a calendar change.
 */

import type { Page } from "@playwright/test";

import { ApiMode, expect, test } from "./helpers";

const nav = (page: Page) => page.getByRole("navigation", { name: "Day navigation" });

test("no feedback entry or form in the kiosk DOM, in fixture mode or signed in", async ({ page }) => {
  const expectNone = async () => {
    await expect(page.locator(".shell")).toBeVisible();
    await expect(page.locator(".day")).toBeVisible();
    await expect(page.getByText(/feedback/i)).toHaveCount(0);
    await expect(page.locator('[class*="feedback"], [class^="ph-"]')).toHaveCount(0);
  };
  await page.goto("/");
  await expectNone();
  await new ApiMode().install(page, "family", "http://localhost:4173");
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await expectNone();
});

test("an agent-sent note shows the reply, not 'Calendar updated', and re-fetches nothing", async ({ page, agent }) => {
  const api = new ApiMode();
  await api.install(page, "family", "http://localhost:4173");
  agent.reply({
    reply: "I passed that along.",
    actions: [{ tool: "send_feedback", status: "ok", detail: "fb_0123456789ab" }],
  });
  agent.reply({ reply: "Done.", actions: [{ tool: "some_future_tool", status: "ok" }] });
  await page.goto("/");
  await expect(page.locator(".day")).toBeVisible();
  const before = api.count("GET", "/api/agenda");
  expect(before).toBeGreaterThan(0);
  await nav(page).getByRole("button", { name: "Ask the calendar" }).click();

  const input = page.locator("#chat-input");
  await input.fill("tell them the week view is too small");
  await input.press("Enter");
  await expect(page.locator(".bubble--agent")).toHaveText("I passed that along.");
  await expect(page.getByText("Calendar updated")).toHaveCount(0);
  await page.waitForTimeout(250);
  expect(api.count("GET", "/api/agenda"), "no re-fetch for a note").toBe(before);

  // The control: an unknown tool still counts as a write.
  await input.fill("do something new");
  await input.press("Enter");
  await expect(page.locator(".bubble__applied")).toHaveText("✓ Calendar updated");
  await expect.poll(() => api.count("GET", "/api/agenda")).toBe(before + 1);
});
