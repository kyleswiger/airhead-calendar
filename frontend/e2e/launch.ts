/**
 * The sign-in screen's checks. `Launch` is one component shared by both
 * shells, so `launch.kiosk.spec.ts` and `launch.phone.spec.ts` run the same
 * tests at each project's size.
 */

import type { Page } from "@playwright/test";

import { ApiMode, box, deferred, expect, horizontalOverflow, test } from "./helpers";

const BASE = "http://localhost:4173";

type CognitoAnswer = { status: number; json: unknown; hold?: Promise<void> };

const NEW_PASSWORD: CognitoAnswer = {
  status: 200,
  json: { ChallengeName: "NEW_PASSWORD_REQUIRED", Session: "placeholder-session" },
};
const REJECTED: CognitoAnswer = {
  status: 400,
  json: { __type: "NotAuthorizedException", message: "Incorrect username or password." },
};

/** Opens the sign-in step with family sign-in switched on and Cognito scripted. Returns the calls it got. */
export async function openSignIn(page: Page, answers: CognitoAnswer[] = []): Promise<string[]> {
  await new ApiMode().install(page, "demo", BASE);
  // Routes registered later win, so these two sit in front of ApiMode and the network guard.
  await page.route("**/api/auth/config", (route) =>
    route.fulfill({ json: { familyLogin: true, region: "us-east-1", clientId: "placeholder" } }),
  );
  const calls: string[] = [];
  await page.route("https://cognito-idp.us-east-1.amazonaws.com/", async (route) => {
    calls.push(route.request().headers()["x-amz-target"]?.split(".").pop() ?? "");
    const answer = answers.shift() ?? REJECTED;
    if (answer.hold !== undefined) await answer.hold;
    await route.fulfill({
      status: answer.status,
      json: answer.json,
      headers: { "Access-Control-Allow-Origin": "*" },
    });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "Sign in to our calendar" }).click();
  await expect(page.getByLabel("Username")).toBeFocused();
  return calls;
}

const show = (page: Page) => page.getByRole("button", { name: "Show password" });
const hide = (page: Page) => page.getByRole("button", { name: "Hide password" });

/** On the open step: starts hidden, flips both ways, keeps the focus, moves nothing, submits nothing. */
async function expectToggleWorks(page: Page, label: string, autocomplete: string): Promise<void> {
  const field = page.getByLabel(label, { exact: true });
  await field.fill("placeholder-1234");
  await expect(field).toHaveAttribute("type", "password");
  await expect(field).toHaveAttribute("autocomplete", autocomplete);
  await expect(show(page)).toHaveAttribute("aria-pressed", "false");
  const before = [await box(field), await box(show(page)), await box(page.locator(".launch__card"))];
  expect(before[1]?.width).toBeGreaterThanOrEqual(44);
  expect(before[1]?.height).toBeGreaterThanOrEqual(44);
  expect(await horizontalOverflow(page)).toEqual([]);
  // A page wider than a phone grows `innerWidth` with it, so compare with the screen too.
  expect(await page.evaluate(() => document.documentElement.scrollWidth - screen.width)).toBeLessThanOrEqual(0);

  await show(page).click();
  await expect(field).toHaveAttribute("type", "text");
  await expect(field).toHaveAttribute("autocomplete", autocomplete);
  await expect(field).toHaveAttribute("spellcheck", "false");
  await expect(field).toHaveValue("placeholder-1234");
  await expect(field).toBeFocused();
  await expect(hide(page)).toHaveAttribute("aria-pressed", "true");
  expect([await box(field), await box(hide(page)), await box(page.locator(".launch__card"))]).toEqual(before);

  // Typing carries on where it was.
  await page.keyboard.type("5");
  await expect(field).toHaveValue("placeholder-12345");

  await hide(page).click();
  await expect(field).toHaveAttribute("type", "password");
  await expect(field).toBeFocused();
}

export function passwordToggleTests(): void {
  test("show/hide password: works on both steps, each starts hidden, and never submits", async ({ page }) => {
    const calls = await openSignIn(page, [NEW_PASSWORD]);
    await page.getByLabel("Username").fill("placeholder");
    await expectToggleWorks(page, "Password", "current-password");
    expect(calls, "the toggle submitted the form").toEqual([]);

    // Left readable on submit: the next step still starts hidden.
    await show(page).click();
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByLabel(/^Choose a new password/)).toBeFocused();
    await expectToggleWorks(page, "Choose a new password (12+ characters, with a number)", "new-password");
    expect(calls).toEqual(["InitiateAuth"]);
  });

  test("the password is hidden again on submit and on leaving the step", async ({ page }) => {
    const held = deferred();
    await openSignIn(page, [{ ...REJECTED, hold: held.promise }]);
    const field = page.getByLabel("Password", { exact: true });
    await page.getByLabel("Username").fill("placeholder");
    await field.fill("placeholder-1234");

    await show(page).click();
    await expect(field).toHaveAttribute("type", "text");
    await field.press("Enter");
    // While the request is still in flight, not only after it.
    await expect(page.getByRole("button", { name: "Signing in…" })).toBeVisible();
    await expect(field).toHaveAttribute("type", "password");
    held.release();
    await expect(page.getByRole("alert")).toBeVisible();
    await expect(field).toHaveAttribute("type", "password");

    await show(page).click();
    await page.getByRole("button", { name: "Back" }).click();
    await page.getByRole("button", { name: "Sign in to our calendar" }).click();
    await expect(field).toHaveAttribute("type", "password");
  });
}
