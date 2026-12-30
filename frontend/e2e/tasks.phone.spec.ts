/**
 * Personal task lists (`docs/TASKS-CONTRACT.md`) on the phone.
 *
 * Fixture mode where that is enough: `tasksFixture.ts` plays the server there,
 * access rules included. Anything about the network runs the same bundle in
 * API mode against stubs. The access rules themselves are the backend's tests.
 */

import type { Page, Route } from "@playwright/test";

import { tasksAllowed } from "../src/phone/tasksPolicy";
import {
  ApiMode,
  box,
  type Deferred,
  deferred,
  expect,
  horizontalOverflow,
  setVisualViewportHeight,
  sized,
  test,
  TODAY,
} from "./helpers";

const BASE = "http://localhost:4173";

const tabs = (page: Page) => page.getByRole("navigation", { name: "Sections" }).getByRole("button");
const listsTab = (page: Page) => tabs(page).filter({ hasText: "Lists" });
const actingAs = (page: Page) => page.getByRole("button", { name: /^Acting as / });
const panel = (page: Page) => page.locator(".ph-tasks");
const card = (page: Page, name: string) => panel(page).getByRole("article", { name, exact: true });
const item = (page: Page, title: string) => panel(page).getByRole("checkbox", { name: title, exact: true });
const button = (page: Page, name: string) => panel(page).getByRole("button", { name, exact: true });
const titles = (page: Page, name: string) => card(page, name).locator(".ph-tasks__item-title");

/** Opens Lists as one of the fixture's people. The header button cycles Alex, Sam, Riley. */
async function openAs(page: Page, person: "Alex" | "Sam" | "Riley"): Promise<void> {
  await page.goto("/?tab=tasks");
  await expect(panel(page)).toBeVisible();
  for (let i = 0; i < 3; i += 1) {
    const label = (await actingAs(page).getAttribute("aria-label")) ?? "";
    if (label.startsWith(`Acting as ${person}.`)) return;
    await actingAs(page).tap();
    await expect(actingAs(page)).not.toHaveAttribute("aria-label", label);
  }
  throw new Error(`the fixture has nobody called ${person}`);
}

/* ------------------------------------------------------ who may see it -- */

test("policy: family and fixture mode, never the public demo", () => {
  expect(tasksAllowed("family", false)).toBe(true);
  expect(tasksAllowed("demo", true)).toBe(true);
  expect(tasksAllowed("demo", false)).toBe(false);
});

test("fixture mode: Lists is the fourth tab, and a tap opens it", async ({ page }) => {
  await page.goto("/");
  await expect(tabs(page)).toHaveText(["Ask", "Agenda", "Routines", "Lists"]);
  await listsTab(page).tap();
  await expect(listsTab(page)).toHaveAttribute("aria-current", "page");
  await expect(panel(page)).toBeVisible();
  await expect(page).toHaveURL(/tab=tasks/);
});

test("the public demo has no Lists tab, asks for no lists, and ?tab=tasks opens Ask", async ({ page }) => {
  const api = new ApiMode();
  await api.install(page, "demo", BASE);
  await page.goto("/?tab=tasks");
  await page.getByRole("button", { name: "View the demo" }).tap();
  await expect(tabs(page)).toHaveText(["Ask", "Agenda", "Routines"]);
  await expect(tabs(page).first()).toHaveAttribute("aria-current", "page");
  await expect(page.locator("#ph-chat-input")).toBeVisible();
  await expect(panel(page)).toHaveCount(0);
  expect(api.requests.filter((r) => r.path.includes("/tasks"))).toEqual([]);
  // Three tabs still fill the bar.
  const last = await box(tabs(page).last());
  expect(last.x + last.width).toBeGreaterThan(388);
});

/* ---------------------------------------------------- fixture: the lists -- */

test("an adult sees their own lists, then a child's shared lists under the child's name", async ({ page }) => {
  await openAs(page, "Alex");
  const yours = panel(page).getByRole("region", { name: "Your lists" });
  const rileys = panel(page).getByRole("region", { name: "Riley’s lists" });
  await expect(yours.getByRole("article")).toHaveCount(1);
  await expect(yours.getByRole("heading", { name: "Before work" })).toBeVisible();
  await expect(rileys.locator(".member-tag__name")).toHaveText("Riley");
  await expect(rileys.locator(".ph-tasks__name")).toHaveText(["Morning", "Bedtime"]);
  await expect(panel(page).getByRole("region")).toHaveCount(2);
  const [a, b] = [await box(yours), await box(rileys)];
  expect(b.y).toBeGreaterThan(a.y);
});

test("a child sees only their own, and is told who else can open each", async ({ page }) => {
  await openAs(page, "Riley");
  await expect(panel(page).locator(".ph-tasks__name")).toHaveText(["Morning", "Secret club", "Bedtime"]);
  await expect(card(page, "Morning").locator(".ph-tasks__meta")).toHaveText("Morning · 1 of 3 done · Adults can open it");
  await expect(card(page, "Secret club").locator(".ph-tasks__meta")).toHaveText("Anytime · 0 of 1 done · Only you");
  // Hiding a list is not a child's to do.
  await button(page, "Edit Morning").tap();
  await expect(card(page, "Morning").getByRole("button", { name: "Delete list" })).toBeVisible();
  await expect(card(page, "Morning").getByRole("checkbox")).toHaveCount(0);
  await expect(button(page, "Hide from adults")).toHaveCount(0);
  await expect(button(page, "Share with adults again")).toHaveCount(0);
});

test("one tap ticks, one tap unticks", async ({ page }) => {
  await openAs(page, "Riley");
  const bag = item(page, "Pack school bag");
  await expect(bag).toHaveAttribute("aria-checked", "false");
  expect((await box(bag)).height).toBeGreaterThanOrEqual(44);
  await bag.tap();
  await expect(bag).toHaveAttribute("aria-checked", "true");
  await expect(card(page, "Morning").locator(".ph-tasks__meta")).toContainText("2 of 3 done");
  await bag.tap();
  await expect(bag).toHaveAttribute("aria-checked", "false");
});

test("a parent's tick on a child's list is there when the child looks", async ({ page }) => {
  await openAs(page, "Alex");
  await item(page, "Feed the cat").tap();
  await expect(item(page, "Feed the cat")).toHaveAttribute("aria-checked", "true");
  await actingAs(page).tap(); // Sam
  await actingAs(page).tap(); // Riley
  await expect(actingAs(page)).toHaveAccessibleName(/^Acting as Riley\./);
  await expect(item(page, "Feed the cat")).toHaveAttribute("aria-checked", "true");
});

test("ticks are gone the next day, without a reload", async ({ page }) => {
  await openAs(page, "Riley");
  await expect(item(page, "Brush teeth")).toHaveAttribute("aria-checked", "true");
  await page.clock.setFixedTime(new Date("2026-10-01T06:30:00-04:00"));
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(item(page, "Brush teeth")).toHaveAttribute("aria-checked", "false");
});

test("adding tasks: the field stays ready for the next one", async ({ page }) => {
  await openAs(page, "Alex");
  await button(page, "Add a task to Before work").tap();
  const field = card(page, "Before work").getByRole("textbox", { name: "New task for Before work" });
  await expect(field).toBeFocused();
  await field.fill("  Pack lunch ");
  await field.press("Enter");
  await expect(field).toHaveValue("");
  await expect(field).toBeFocused();
  await field.fill("Find keys");
  await card(page, "Before work").getByRole("button", { name: "Add", exact: true }).tap();
  await expect(titles(page, "Before work")).toHaveText(["Water the plants", "Start the dishwasher", "Pack lunch", "Find keys"]);
  await button(page, "Stop adding").tap();
  await expect(field).toHaveCount(0);
});

test("a list from creation to deletion", async ({ page }) => {
  await openAs(page, "Riley");
  await button(page, "New list").tap();
  const form = panel(page).getByRole("form", { name: "New list" });
  await expect(form.getByRole("textbox", { name: "Name" })).toBeFocused();
  await expect(form.getByRole("button", { name: "Create" })).toBeDisabled();
  // Neither choice is a child's to make.
  await expect(form.getByRole("combobox")).toHaveCount(0);
  await expect(form.getByRole("checkbox")).toHaveCount(0);
  await expect(form).toContainText("The adults in the family can open this list too.");
  await form.getByRole("textbox", { name: "Name" }).fill("After school");
  await form.getByRole("radio", { name: "Evening" }).tap();
  await expect(form.getByRole("radio", { name: "Evening" })).toBeChecked();
  await form.getByRole("button", { name: "Create" }).tap();

  await expect(form).toHaveCount(0);
  await expect(card(page, "After school")).toContainText("Nothing on this list yet.");
  await expect(card(page, "After school").getByRole("textbox")).toBeFocused();
  await expect(card(page, "After school").locator(".ph-tasks__meta")).toHaveText("Evening · Adults can open it");

  await button(page, "Edit After school").tap();
  const mine = card(page, "After school");
  await mine.getByRole("button", { name: "Delete list" }).tap();
  await expect(mine.getByRole("button", { name: "Keep it" })).toBeFocused();
  await mine.getByRole("button", { name: "Keep it" }).tap();
  await expect(mine.getByRole("button", { name: "Delete list" })).toBeFocused();
  await mine.getByRole("button", { name: "Delete list" }).tap();
  await mine.getByRole("button", { name: "Delete it" }).tap();
  await expect(mine).toHaveCount(0);
  await expect(panel(page).getByRole("heading", { name: "Lists", exact: true })).toBeFocused();
});

test("an adult makes a list for a child, and may share one of their own", async ({ page }) => {
  await openAs(page, "Alex");
  await button(page, "New list").tap();
  const form = panel(page).getByRole("form", { name: "New list" });
  await expect(form.getByRole("combobox", { name: "Whose list" }).getByRole("option")).toHaveText(["Mine", "Riley"]);
  await expect(form.getByRole("checkbox", { name: "Let the other adults open it too" })).not.toBeChecked();
  await form.getByRole("textbox", { name: "Name" }).fill("Piano");
  await form.getByRole("combobox", { name: "Whose list" }).selectOption({ label: "Riley" });
  await expect(form.getByRole("checkbox")).toHaveCount(0);
  await form.getByRole("button", { name: "Create" }).tap();
  await expect(panel(page).getByRole("region", { name: "Riley’s lists" }).getByRole("article", { name: "Piano" })).toBeVisible();

  await button(page, "Edit Before work").tap();
  await card(page, "Before work").getByRole("checkbox", { name: "Let the other adults open it too" }).tap();
  await expect(card(page, "Before work").locator(".ph-tasks__meta")).toContainText("Other adults can open it");
  await actingAs(page).tap(); // Sam
  await expect(panel(page).getByRole("region", { name: "Alex’s lists" }).getByRole("article", { name: "Before work" })).toBeVisible();
});

test("editing: rename, reorder, remove, and an emptied field goes back", async ({ page }) => {
  await openAs(page, "Alex");
  await button(page, "Edit Before work").tap();
  const mine = card(page, "Before work");
  await mine.getByRole("textbox", { name: "Task: Water the plants" }).fill("Water the ferns");
  // Leaving through Done saves, even where a tapped button takes no focus.
  await button(page, "Finish editing Before work").tap();
  await expect(titles(page, "Before work")).toHaveText(["Water the ferns", "Start the dishwasher"]);

  await button(page, "Edit Before work").tap();
  await button(page, "Move Start the dishwasher up").tap();
  await expect(button(page, "Move Start the dishwasher up")).toBeDisabled();
  await button(page, "Remove Water the ferns").tap();
  await expect(button(page, "Remove Water the ferns")).toHaveCount(0);
  const name = mine.getByRole("textbox", { name: "List name" });
  await name.fill(" ");
  await name.press("Enter");
  await expect(name).toHaveValue("Before work");
  await name.fill("Weekdays");
  await name.press("Enter");
  await button(page, "Finish editing Weekdays").tap();
  await expect(titles(page, "Weekdays")).toHaveText(["Start the dishwasher"]);
});

test("an adult hides a child's list, and the child shares it again", async ({ page }) => {
  await openAs(page, "Alex");
  await button(page, "Edit Bedtime").tap();
  const bedtime = card(page, "Bedtime");
  await bedtime.getByRole("button", { name: "Hide from adults" }).tap();
  await expect(bedtime).toContainText("Adults will stop seeing “Bedtime”. Riley can share it again.");
  await bedtime.getByRole("button", { name: "Hide it" }).tap();
  await expect(bedtime).toHaveCount(0);
  await expect(card(page, "Morning")).toBeVisible();

  await actingAs(page).tap(); // Sam: hidden from every adult, not just the one who did it
  await expect(card(page, "Evening reset")).toBeVisible();
  await expect(bedtime).toHaveCount(0);
  await actingAs(page).tap(); // Riley
  await expect(bedtime.locator(".ph-tasks__meta")).toContainText("Only you");
  await button(page, "Edit Bedtime").tap();
  const share = bedtime.getByRole("button", { name: "Share with adults again" });
  expect((await box(share)).height).toBeGreaterThanOrEqual(44);
  await share.tap();
  await expect(share).toHaveCount(0);
  await expect(bedtime.locator(".ph-tasks__meta")).toContainText("Adults can open it");
  await actingAs(page).tap(); // Alex
  await expect(bedtime).toBeVisible();
});

test("the kiosk shell has no lists", async ({ page }) => {
  await page.goto("/?surface=kiosk&tab=tasks");
  await expect(page.locator(".shell")).toBeVisible();
  await expect(page.getByText("Lists", { exact: true })).toHaveCount(0);
  await expect(panel(page)).toHaveCount(0);
});

/* -------------------------------------------------------------- layout -- */

for (const size of [
  { width: 360, height: 740 },
  { width: 390, height: 844 },
  { width: 740, height: 360 },
  { width: 768, height: 1024 },
]) {
  test.describe(`at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("nothing overflows and every control is at least 44x44", async ({ page }) => {
      await openAs(page, "Alex");
      const controls = panel(page).locator("button, .ph-tasks__input, .ph-tasks__period, .ph-tasks__check");
      const check = async (label: string) => {
        expect(await horizontalOverflow(page), label).toEqual([]);
        for (const control of [...(await controls.all()), ...(await tabs(page).all())]) {
          const b = await box(control);
          expect(Math.min(b.width, b.height), `${label}: ${await control.innerText()}`).toBeGreaterThanOrEqual(44);
        }
      };
      await check("reading");
      await button(page, "Add a task to Before work").tap();
      await button(page, "Edit Morning").tap();
      await button(page, "Hide from adults").tap();
      await button(page, "New list").tap();
      await check("editing");
    });
  });
}

test("the keyboard does not cover the field being typed in", async ({ page }) => {
  await openAs(page, "Riley");
  await button(page, "Add a task to Bedtime").tap();
  const field = card(page, "Bedtime").getByRole("textbox");
  await expect(field).toBeFocused();
  // It slides up in steps: the last one matters, not the first.
  for (const height of [600, 420]) {
    await setVisualViewportHeight(page, height);
    await expect(page.locator(".phone")).toHaveCSS("height", `${height}px`);
    await expect
      .poll(async () => {
        const b = await box(field);
        return b.y + b.height;
      })
      .toBeLessThanOrEqual(height);
  }
});

/* ------------------------------------------------------------- network -- */

interface WireItem {
  itemId: string;
  title: string;
  done: boolean;
}

/** A small stand-in for `/family/api/tasks`: one list, whose PATCHes can be held or refused. */
class TaskApi {
  readonly calls: string[] = [];
  readonly members: string[] = [];
  items: WireItem[] = [
    { itemId: "ti_1", title: "Water the plants", done: false },
    { itemId: "ti_2", title: "Start the dishwasher", done: false },
  ];
  /** Taken in order by the PATCH requests; past the end they are answered at once. */
  readonly script: { hold?: Deferred; status?: number; json?: unknown; drop?: boolean }[] = [];
  down = false;

  async install(page: Page): Promise<ApiMode> {
    const api = new ApiMode();
    await api.install(page, "family", BASE);
    await page.route(/\/family\/api\/tasks/, (route) => this.handle(route));
    return api;
  }

  private list(items = this.items) {
    return {
      listId: "tl_1",
      ownerMemberId: "mem_alex",
      name: "Before work",
      period: "morning",
      adultsCanSee: false,
      canChangeSharing: true,
      items: items.map((i) => ({ ...i })),
    };
  }

  private async handle(route: Route): Promise<void> {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/family/api/tasks", "");
    const body = request.postDataJSON() as { done?: boolean } | null;
    this.calls.push(`${request.method()} ${path}${body === null ? "" : ` ${JSON.stringify(body)}`}`);
    this.members.push((await request.headerValue("x-airhead-member")) ?? "");
    if (this.down) return route.abort("connectionreset");
    if (request.method() === "GET") return route.fulfill({ json: { today: TODAY, lists: [this.list()] } });
    const step = this.script.shift() ?? {};
    if (step.status === undefined && step.drop !== true) {
      this.items = this.items.map((i) => (path.endsWith(i.itemId) ? { ...i, done: body?.done ?? i.done } : i));
    }
    // What this write saw, however late the answer goes out.
    const answer = this.list();
    if (step.hold !== undefined) await step.hold.promise;
    if (step.drop === true) return route.abort("connectionreset");
    return route.fulfill({ status: step.status ?? 200, json: step.json ?? answer });
  }
}

const plants = (page: Page) => item(page, "Water the plants");
const dishes = (page: Page) => item(page, "Start the dishwasher");
const alert = (page: Page) => panel(page).getByRole("alert");

async function openFamily(page: Page, api: TaskApi): Promise<void> {
  await api.install(page);
  await page.goto("/?tab=tasks");
  await expect(plants(page)).toBeVisible();
}

test("signed in: nothing is asked until the tab is opened, then as the acting person", async ({ page }) => {
  const api = new TaskApi();
  await api.install(page);
  await page.goto("/");
  await expect(tabs(page)).toHaveText(["Ask", "Agenda", "Routines", "Lists"]);
  await expect(page.locator(".ph-glance__rows, .ph-glance__note").first()).toBeAttached();
  expect(api.calls).toEqual([]);
  await listsTab(page).tap();
  await expect(plants(page)).toBeVisible();
  expect(api.calls).toEqual(["GET "]);
  expect(api.members).toEqual(["mem_alex"]);
});

test("a tick shows before the server answers", async ({ page }) => {
  const api = new TaskApi();
  await openFamily(page, api);
  const hold = deferred();
  api.script.push({ hold });
  await plants(page).tap();
  await expect(plants(page)).toHaveAttribute("aria-checked", "true");
  hold.release();
  await expect(plants(page)).toHaveAttribute("aria-checked", "true");
  expect(api.calls).toEqual(["GET ", 'PATCH /tl_1/items/ti_1 {"done":true}']);
});

test("a tick that fails rolls back and says so", async ({ page }) => {
  const api = new TaskApi();
  await openFamily(page, api);
  const hold = deferred();
  api.script.push({ hold, status: 500, json: { error: { code: "internal_error", message: "An unexpected error occurred." } } });
  await plants(page).tap();
  await expect(plants(page)).toHaveAttribute("aria-checked", "true");
  hold.release();
  await expect(plants(page)).toHaveAttribute("aria-checked", "false");
  await expect(alert(page)).toContainText("Couldn’t save “Water the plants”.");
  // It read the lists again, in case the write had landed after all, and kept the message.
  await expect.poll(() => api.calls.filter((c) => c === "GET ").length).toBe(2);
  await expect(alert(page)).toBeVisible();
  await alert(page).getByRole("button", { name: "Dismiss" }).tap();
  await expect(alert(page)).toHaveCount(0);
});

test("a second tap while the first is on its way ends unticked, on the server too", async ({ page }) => {
  const api = new TaskApi();
  await openFamily(page, api);
  const hold = deferred();
  api.script.push({ hold });
  await plants(page).tap();
  await expect(plants(page)).toHaveAttribute("aria-checked", "true");
  await plants(page).tap();
  await expect(plants(page)).toHaveAttribute("aria-checked", "false");
  expect(api.calls).toHaveLength(2);
  hold.release();
  await expect.poll(() => api.calls.at(-1)).toBe('PATCH /tl_1/items/ti_1 {"done":false}');
  await expect(plants(page)).toHaveAttribute("aria-checked", "false");
  expect(api.items[0]?.done).toBe(false);
});

test("two ticks at once both stay, whichever answer is late", async ({ page }) => {
  const api = new TaskApi();
  await openFamily(page, api);
  const hold = deferred();
  // The first answer was worked out before the second tick and arrives after it.
  api.script.push({ hold });
  await plants(page).tap();
  await expect.poll(() => api.calls.length).toBe(2);
  await dishes(page).tap();
  await expect.poll(() => api.calls.length).toBe(3);
  await expect(dishes(page)).toHaveAttribute("aria-checked", "true");
  hold.release();
  await expect.poll(() => api.calls.at(-1)).toBe("GET ");
  await expect(plants(page)).toHaveAttribute("aria-checked", "true");
  await expect(dishes(page)).toHaveAttribute("aria-checked", "true");
});

test("a limit is explained in the server's words, and what was typed stays", async ({ page }) => {
  const api = new TaskApi();
  await openFamily(page, api);
  api.script.push({ status: 409, json: { error: { code: "limit_reached", message: "A list holds at most 30 items." } } });
  await button(page, "Add a task to Before work").tap();
  const field = card(page, "Before work").getByRole("textbox");
  await field.fill("One more");
  await field.press("Enter");
  await expect(alert(page)).toContainText("A list holds at most 30 items.");
  await expect(field).toHaveValue("One more");
});

test("no connection: it says so and tries again on request", async ({ page }) => {
  const api = new TaskApi();
  await api.install(page);
  api.down = true;
  await page.goto("/?tab=tasks");
  await expect(alert(page)).toContainText("Couldn’t load the lists.");
  await expect(button(page, "New list")).toHaveCount(0);
  api.down = false;
  await button(page, "Try again").tap();
  await expect(plants(page)).toBeVisible();
  await expect(alert(page)).toHaveCount(0);
});

/* --------------------------------------------------------------- chat -- */

async function ask(page: Page, text: string): Promise<void> {
  await page.locator("#ph-chat-input").fill(text);
  await page.getByRole("button", { name: "Send", exact: true }).tap();
}

test("the agent changes a list: the chat says Lists updated, once, and the calendar is left alone", async ({ page, agent }) => {
  const tasks = new TaskApi();
  const api = await tasks.install(page);
  await page.goto("/");
  await expect(page.locator(".ph-glance__rows, .ph-glance__note").first()).toBeAttached();
  const agendaCalls = api.count("GET", "/agenda");
  agent.reply({
    reply: "Added two tasks.",
    actions: [
      { tool: "add_task", status: "ok", detail: "tl_1" },
      { tool: "add_task", status: "ok", detail: "tl_1" },
    ],
  });
  await ask(page, "add feed the cat and find keys to my list");
  await expect(page.locator(".ph-change")).toHaveText(["✓ Lists updated"]);
  await expect(page.getByText("Calendar updated")).toHaveCount(0);
  expect(api.count("GET", "/agenda")).toBe(agendaCalls);
  expect(tasks.calls).toEqual([]);
});

test("Lists is already open when the agent's change lands: it shows", async ({ page, agent }) => {
  const tasks = new TaskApi();
  await tasks.install(page);
  await page.goto("/");
  const hold = deferred();
  agent.reply({ reply: "Ticked.", actions: [{ tool: "set_task_done", status: "ok", detail: "tl_1" }] }, { hold: hold.promise });
  await ask(page, "I watered the plants");
  await listsTab(page).tap();
  await expect(plants(page)).toHaveAttribute("aria-checked", "false");
  tasks.items = tasks.items.map((i) => (i.itemId === "ti_1" ? { ...i, done: true } : i));
  hold.release();
  await expect(plants(page)).toHaveAttribute("aria-checked", "true");
  expect(tasks.calls).toEqual(["GET ", "GET "]);
});
