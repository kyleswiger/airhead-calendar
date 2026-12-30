/** Task lists have no kiosk UI; all the kitchen screen ever says is that the agent changed one. */

import { expect, test } from "./helpers";

test("an agent's list change says Lists updated, not Calendar updated", async ({ page, agent }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Ask the calendar" }).click();
  const chat = page.getByRole("dialog", { name: "Ask the calendar" });
  agent.reply({ reply: "Added it.", actions: [{ tool: "add_task", status: "ok", detail: "tl_1" }] });
  await chat.getByRole("textbox").fill("add feed the cat to my list");
  await chat.getByRole("textbox").press("Enter");
  await expect(chat.locator(".bubble--agent")).toHaveText("Added it.✓ Lists updated");
});
