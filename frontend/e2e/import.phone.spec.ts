/**
 * Calendar import (`docs/IMPORT-CONTRACT.md`) on the phone: attach, upload,
 * reading, review, add in batches, undo.
 *
 * Mostly API mode against scripted answers (`ApiMode.answerImport`), with a
 * real second server as the upload bucket. All people, schools and dates here
 * are invented.
 */

import type { Page } from "@playwright/test";

import { importAllowed, importOffered } from "../src/phone/importPolicy";
import {
  type FormPart,
  type ImportAnswer,
  type UploadBucket,
  AGENDA,
  ApiMode,
  FIXED_NOW,
  IMPORT_CONFIG,
  box,
  deferred,
  deleteGate,
  expect,
  horizontalOverflow,
  looseText,
  memberName,
  setVisualViewportHeight,
  sized,
  test,
} from "./helpers";

const BASE = "http://localhost:4173";
const NOTE = "Riley is in 4th grade at the elementary school, orchestra and chess club, I want this year and next";
/** The contract's cap on a note. */
const NOTE_MAX = 1000;
/** The phone asks every 2.5 s, so an answer can take a little longer than that to show. */
const POLL = { timeout: 8_000 };

const composer = (page: Page) => page.locator("#ph-chat-input");
const sendButton = (page: Page) => page.getByRole("button", { name: "Send", exact: true });
const attach = (page: Page) => page.getByRole("button", { name: "Attach photos or PDFs of a calendar" });
const picker = (page: Page) => page.locator('.ph-chat__composer input[type="file"]');
const chips = (page: Page) => page.locator(".ph-tray__name");
const problems = (page: Page) => page.locator(".ph-tray__problem");
const card = (page: Page) => page.getByRole("article", { name: "Calendar import" });
const banner = (page: Page) => page.locator(".ph-import-banner");
const sheet = (page: Page) => page.getByRole("dialog", { name: "Review events" });
const rows = (page: Page) => sheet(page).locator(".ph-draft");
const row = (page: Page, title: string) => rows(page).filter({ has: page.getByText(title, { exact: true }) });
const addButton = (page: Page) => sheet(page).locator(".ph-review__add");
const sheetStatus = (page: Page) => sheet(page).getByRole("status");
const askPending = (page: Page) => page.getByRole("alertdialog");

/* -------------------------------------------------------------- data -- */

type Draft = Record<string, unknown> & { draftId: string; title: string };

function draft(draftId: string, title: string, startDate: string, extra: Record<string, unknown> = {}): Draft {
  return {
    draftId,
    title,
    allDay: true,
    startDate,
    involves: ["mem_riley"],
    tier: "T2",
    confidence: "high",
    selectedByDefault: true,
    ...extra,
  };
}

const DRAFTS: Draft[] = [
  draft("d_break", "Winter break", "2026-12-21", { endDate: "2027-01-01" }),
  draft("d_concert", "Chess club tournament", "2026-10-08", {
    allDay: false,
    startTime: "18:30",
    endTime: "19:45",
    location: "Auditorium",
    involves: ["mem_riley", "mem_sam"],
  }),
  draft("d_picture", "Picture day", "2026-10-01", { selectedByDefault: false, duplicateOfEventId: "evt_picture_day" }),
  draft("d_festival", "Orchestra festival", "2027-01-30", {
    selectedByDefault: false,
    confidence: "low",
    note: "The photo cuts off this row.",
  }),
];

function manyDrafts(count: number): Draft[] {
  return Array.from({ length: count }, (_, i) =>
    draft(
      `d_${String(i).padStart(3, "0")}`,
      `Orchestra practice ${i + 1}`,
      new Date(Date.UTC(2026, 9, 1 + i * 2)).toISOString().slice(0, 10),
      { allDay: false, startTime: "15:15", endTime: "16:30" },
    ),
  );
}

function job(status: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
  const drafts = extra["drafts"] as Draft[] | undefined;
  return {
    importId: "imp_1",
    status,
    createdAt: "2026-09-30T12:44:00Z",
    updatedAt: "2026-09-30T12:44:00Z",
    createdBy: "mem_alex",
    note: NOTE,
    sources: [{ kind: "file", label: "fall.pdf", status: status === "ready" ? "ok" : "pending" }],
    counts: { drafts: drafts?.length ?? 0, applied: 0 },
    ...extra,
  };
}

const ready = (drafts: Draft[] = DRAFTS, extra: Record<string, unknown> = {}) =>
  job("ready", { drafts, summary: "Riley’s 4th-grade dates, plus orchestra and chess club.", ...extra });
/** With the given drafts on the calendar. */
const applied = (drafts: Draft[], ids: readonly string[]) =>
  job("applied", {
    drafts: drafts.map((d) => (ids.includes(d.draftId) ? { ...d, eventId: `evt_${d.draftId}` } : d)),
    counts: { drafts: drafts.length, applied: ids.length },
  });
/** The two ticked by default. */
const DEFAULTS = ["d_break", "d_concert"];
/** As the list route sends it: everything but the drafts. */
function listed(full: Record<string, unknown>, extra: Record<string, unknown> = {}): Record<string, unknown> {
  const { drafts: _left, ...rest } = full;
  return { ...rest, ...extra };
}
const failure = (status: number, code: string): ImportAnswer => ({
  status,
  json: { error: { code, message: "server words" } },
});

const PDF = { name: "fall.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4 invented calendar") };

/** A picture made by the browser itself, so the test carries no binary. */
async function picture(page: Page, width: number, height: number, type = "image/png"): Promise<Buffer> {
  const url = await page.evaluate(
    ([w, h, t]) => {
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const context = canvas.getContext("2d");
      if (context === null) throw new Error("no canvas");
      // Left half red, the rest transparent.
      context.fillStyle = "#f00";
      context.fillRect(0, 0, w / 2, h);
      return canvas.toDataURL(t);
    },
    [width, height, type] as const,
  );
  return Buffer.from(url.slice(url.indexOf(",") + 1), "base64");
}

/** The same JPEG, tagged the way a phone held upright tags it: rotate 90° clockwise to view. */
function withOrientation6(jpeg: Buffer): Buffer {
  const tiff = Buffer.from("4d4d002a00000008000101120003000000010006000000000000", "hex");
  const exif = Buffer.concat([Buffer.from("Exif\0\0", "latin1"), tiff]);
  const length = Buffer.alloc(2);
  length.writeUInt16BE(exif.length + 2);
  return Buffer.concat([jpeg.subarray(0, 2), Buffer.from([0xff, 0xe1]), length, exif, jpeg.subarray(2)]);
}

/** Decodes an uploaded JPEG in the page: its size and the colour near two corners. */
async function look(page: Page, data: Buffer) {
  return page.evaluate(async (base64) => {
    const image = new Image();
    image.src = `data:image/jpeg;base64,${base64}`;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    const context = canvas.getContext("2d");
    if (context === null) throw new Error("no canvas");
    context.drawImage(image, 0, 0);
    const at = (x: number, y: number) => Array.from(context.getImageData(x, y, 1, 1).data.slice(0, 3));
    return {
      width: canvas.width,
      height: canvas.height,
      topLeft: at(5, 5),
      topRight: at(canvas.width - 6, 5),
      bottomLeft: at(5, canvas.height - 6),
    };
  }, data.toString("base64"));
}

/* ------------------------------------------------------------- steps -- */

async function openFixture(page: Page): Promise<void> {
  await page.goto("/");
  await expect(attach(page)).toBeVisible();
}

/** Signed in, with calendar import set up. Script answers before calling. */
async function openFamily(page: Page, api: ApiMode, recent: unknown[] = []): Promise<void> {
  api.importConfig = IMPORT_CONFIG;
  api.answerImport("GET ", { json: { imports: recent } });
  await api.install(page, "family", BASE);
  await page.goto("/");
  await expect(attach(page)).toBeVisible();
}

function upload(bucket: UploadBucket, fileId = 0) {
  return {
    fileId,
    url: bucket.url,
    // Every value here is made up; the order is what S3 cares about.
    fields: { key: `imports/hh/imp_1/${fileId}`, "Content-Type": "application/pdf", policy: "p", "x-amz-signature": "s" },
  };
}

/** Create, one upload, start; reading until the test says what `GET /imp_1` answers. */
function scriptUpload(api: ApiMode, bucket: UploadBucket, ...reads: ImportAnswer[]): void {
  api.answerImport("POST ", { status: 201, json: { import: job("awaiting_upload"), uploads: [upload(bucket)] } });
  api.answerImport("POST /imp_1/start", { status: 202, json: { import: job("queued") } });
  api.answerImport("GET /imp_1", ...reads);
}

async function sendPdf(page: Page, text = NOTE): Promise<void> {
  await picker(page).setInputFiles(PDF);
  await composer(page).fill(text);
  await expect(sendButton(page)).toBeEnabled();
  await sendButton(page).tap();
}

/** An import from an earlier visit, opened through the banner. */
async function openReady(page: Page, api: ApiMode, drafts: Draft[] = DRAFTS): Promise<void> {
  api.answerImport("GET /imp_1", { json: ready(drafts) });
  await openFamily(page, api, [listed(ready(drafts))]);
  await banner(page).getByRole("button", { name: "Review" }).tap();
  await expect(sheet(page)).toBeVisible();
  await expect(rows(page)).toHaveCount(drafts.length);
}

const draftIds = (api: ApiMode) =>
  api.requests
    .filter((r) => r.method === "POST" && r.path.endsWith("/apply"))
    .map((r) => (r.body as { draftIds: string[] }).draftIds);

/* ------------------------------------------------------ who may see it -- */

test("policy: family and fixture mode, never the public demo, and only when set up", () => {
  expect(importAllowed("family", false)).toBe(true);
  expect(importAllowed("demo", true)).toBe(true);
  expect(importAllowed("demo", false)).toBe(false);
  expect(importOffered("family", false, IMPORT_CONFIG)).toBe(true);
  expect(importOffered("family", false, { ...IMPORT_CONFIG, enabled: false })).toBe(false);
  expect(importOffered("family", false, null)).toBe(false);
  expect(importOffered("demo", false, IMPORT_CONFIG)).toBe(false);
});

test("not set up: no way in, and nothing is asked beyond the config", async ({ page }) => {
  const api = new ApiMode();
  await api.install(page, "family", BASE);
  await page.goto("/");
  await expect(composer(page)).toBeVisible();
  await expect.poll(() => api.count("GET", "/api/imports/config")).toBe(1);
  await page.waitForTimeout(250);
  await expect(attach(page)).toHaveCount(0);
  await expect(picker(page)).toHaveCount(0);
  expect(api.requests.filter((r) => r.path.endsWith("/api/imports"))).toEqual([]);
});

test("the public demo: no way in, no request, and no card even if an agent claimed one", async ({ page, agent }) => {
  const api = new ApiMode();
  api.importConfig = IMPORT_CONFIG;
  await api.install(page, "demo", BASE);
  agent.reply({ reply: "Okay.", actions: [{ tool: "start_import", status: "ok", detail: "imp_1" }] });
  await page.goto("/");
  await page.getByRole("button", { name: "View the demo" }).tap();
  await expect(composer(page)).toBeVisible();
  await composer(page).fill("hello");
  await sendButton(page).tap();
  await expect(page.locator(".ph-bubble--agent")).toHaveText("Okay.");
  await page.waitForTimeout(250);
  await expect(attach(page)).toHaveCount(0);
  await expect(card(page)).toHaveCount(0);
  await expect(page.locator(".ph-change")).toHaveCount(0);
  expect(api.requests.filter((r) => r.path.includes("/imports"))).toEqual([]);
});

/* --------------------------------------------------------- attaching -- */

test("the paperclip opens a picker for several photos or PDFs; chips can be removed", async ({ page }) => {
  await openFixture(page);
  const chooser = page.waitForEvent("filechooser");
  await attach(page).tap();
  const opened = await chooser;
  expect(opened.isMultiple()).toBe(true);
  await expect(picker(page)).toHaveAttribute("accept", /image\/\*.*application\/pdf/);
  const photo = await picture(page, 40, 30);
  await opened.setFiles([PDF, { name: "orchestra.png", mimeType: "image/png", buffer: photo }]);

  await expect(chips(page)).toHaveText(["fall.pdf", "orchestra.png"]);
  await expect(page.getByRole("group", { name: "Suggestions" })).toHaveCount(0);
  await expect(sendButton(page), "a note is optional").toBeEnabled();
  const remove = page.getByRole("button", { name: "Remove fall.pdf" });
  const b = await box(remove);
  expect(Math.min(b.width, b.height)).toBeGreaterThanOrEqual(44);
  await remove.tap();
  await expect(chips(page)).toHaveText(["orchestra.png"]);
  await page.getByRole("button", { name: "Remove orchestra.png" }).tap();
  await expect(chips(page)).toHaveCount(0);
  await expect(sendButton(page)).toBeDisabled();

  // The same file again: removing it must not have made the picker forget to report it.
  await picker(page).setInputFiles(PDF);
  await expect(chips(page)).toHaveText(["fall.pdf"]);
});

test("what cannot be sent is refused before any upload, in plain words", async ({ page }) => {
  const api = new ApiMode();
  await openFamily(page, api);
  api.requests.length = 0;

  await picker(page).setInputFiles({ ...PDF, name: "yearbook.pdf", buffer: Buffer.alloc(8 * 1024 * 1024 + 1) });
  await expect(problems(page)).toHaveText("“yearbook.pdf” is too big. PDFs can be up to 8 MB: try just the pages you need.");
  await picker(page).setInputFiles({ name: "dates.docx", mimeType: "application/msword", buffer: Buffer.from("x") });
  await expect(problems(page)).toHaveText("“dates.docx” isn’t a photo or a PDF.");
  await picker(page).setInputFiles({ name: "broken.png", mimeType: "image/png", buffer: Buffer.from("not a picture") });
  await expect(problems(page)).toHaveText("“broken.png” couldn’t be opened as a picture.");
  await expect(chips(page)).toHaveCount(0);
  await expect(sendButton(page)).toBeDisabled();

  await picker(page).setInputFiles(Array.from({ length: 7 }, (_, i) => ({ ...PDF, name: `page${i + 1}.pdf` })));
  await expect(chips(page)).toHaveCount(5);
  await expect(problems(page)).toHaveText("You can send up to 5 files at a time, so 2 were left out.");

  await composer(page).fill("x".repeat(NOTE_MAX + 1));
  await expect(problems(page).last()).toContainText("up to 1,000 characters");
  await expect(sendButton(page)).toBeDisabled();
  await composer(page).fill("x".repeat(NOTE_MAX));
  await expect(sendButton(page)).toBeEnabled();
  expect(api.importCalls()).toEqual([]);
});

test("an open gate blocks attaching and sending files", async ({ page, agent }) => {
  agent.reply(deleteGate("evt_w01"));
  await openFixture(page);
  await composer(page).fill("delete standup today");
  await sendButton(page).tap();
  await picker(page).setInputFiles(PDF);
  await expect(askPending(page)).toBeVisible();
  await expect(attach(page)).toBeDisabled();
  await expect(sendButton(page)).toBeDisabled();
  await page.locator(".ph-chat__composer").evaluate((form: HTMLFormElement) => form.requestSubmit());
  await expect(card(page)).toHaveCount(0);
});

/* ---------------------------------------------------- upload and read -- */

test("attach, upload, start, read, review: the requests, their order and their headers", async ({ page, bucket, agent }) => {
  const api = new ApiMode();
  scriptUpload(api, bucket, { json: job("reading") }, { json: ready() });
  await openFamily(page, api);

  const held = deferred();
  bucket.hold = held.promise;
  await sendPdf(page, `  ${NOTE} `);
  await expect(page.locator(".ph-bubble--you .ph-bubble__text")).toHaveText(NOTE);
  await expect(page.locator(".ph-bubble--you .ph-sent__name")).toHaveText(["fall.pdf"]);
  await expect(composer(page)).toHaveValue("");
  await expect(chips(page)).toHaveCount(0);
  await expect(card(page)).toContainText("Sending your files");
  await expect(card(page)).toContainText("Uploading 1 of 1…");
  held.release();
  await expect(card(page)).toContainText("Reading the calendar");
  await expect(card(page)).toContainText("This usually takes a minute or two.");
  await expect(card(page)).toContainText("Found 4 events", POLL);
  await expect(card(page).getByRole("button", { name: "Review" })).toBeVisible();

  expect(api.importCalls()).toEqual(["POST ", "POST /imp_1/start", "GET /imp_1", "GET /imp_1"]);
  const create = api.requests.find((r) => r.method === "POST" && r.path === "/family/api/imports");
  expect(create?.body).toEqual({
    note: NOTE,
    files: [{ name: "fall.pdf", contentType: "application/pdf", size: PDF.buffer.length }],
  });
  expect(create?.headers).toMatchObject({ "x-airhead-member": "mem_alex", authorization: "Bearer placeholder-access" });

  expect(bucket.forms).toHaveLength(1);
  const form = bucket.forms[0];
  expect(form?.headers["content-type"]).toMatch(/^multipart\/form-data/);
  expect(form?.headers.authorization).toBeUndefined();
  expect(form?.headers["x-airhead-member"]).toBeUndefined();
  expect(form?.parts.map((p) => p.name), "S3 ignores every field after the file").toEqual([
    ...Object.keys(upload(bucket).fields),
    "file",
  ]);
  const sent = form?.parts.at(-1);
  expect(sent?.filename).toBe("fall.pdf");
  expect(sent?.contentType).toBe("application/pdf");
  expect(sent?.data.equals(PDF.buffer), "a PDF is sent as it is").toBe(true);

  // Ready is the end of it: no more asking. And none of this was an agent turn.
  await page.waitForTimeout(3_000);
  expect(api.importCalls()).toHaveLength(4);
  expect(agent.requests).toEqual([]);
});

test("photos are shrunk, turned upright and sent as JPEG, each to its own form", async ({ page, bucket }) => {
  const api = new ApiMode();
  scriptUpload(api, bucket, { json: job("reading") });
  api.answerImport("POST ", {
    status: 201,
    // Out of order on purpose: `fileId` says which file a form is for.
    json: { import: job("awaiting_upload"), uploads: [upload(bucket, 1), upload(bucket, 0)] },
  });
  await openFamily(page, api);
  const wide = await picture(page, 3000, 1500);
  const phone = withOrientation6(await picture(page, 400, 200, "image/jpeg"));
  await picker(page).setInputFiles([
    { name: "wall calendar.png", mimeType: "image/png", buffer: wide },
    { name: "IMG_1.jpeg", mimeType: "image/jpeg", buffer: phone },
  ]);
  await expect(sendButton(page)).toBeEnabled();
  await sendButton(page).tap();
  await expect(card(page)).toContainText("Reading the calendar");

  const file = (parts: FormPart[] | undefined) => {
    const part = parts?.at(-1);
    if (part === undefined) throw new Error("nothing was uploaded");
    return part;
  };
  expect(bucket.forms.map((f) => f.parts[0]?.data.toString())).toEqual(["imports/hh/imp_1/0", "imports/hh/imp_1/1"]);
  const [first, second] = [file(bucket.forms[0]?.parts), file(bucket.forms[1]?.parts)];
  expect([first.filename, first.contentType]).toEqual(["wall calendar.jpg", "image/jpeg"]);
  expect([second.filename, second.contentType]).toEqual(["IMG_1.jpg", "image/jpeg"]);
  const create = api.requests.find((r) => r.method === "POST" && r.path === "/family/api/imports")?.body as {
    note?: string;
    files: { size: number }[];
  };
  expect(create.files.map((f) => f.size)).toEqual([first.data.length, second.data.length]);
  expect(create.note, "an empty note is left out").toBeUndefined();

  const red = (rgb: number[]) => (rgb[0] ?? 0) > 200 && (rgb[1] ?? 255) < 60;
  const white = (rgb: number[]) => rgb.every((c) => c > 240);
  const shrunk = await look(page, first.data);
  expect([shrunk.width, shrunk.height]).toEqual([1568, 784]);
  expect(red(shrunk.topLeft)).toBe(true);
  expect(white(shrunk.topRight), "transparent becomes white, not black").toBe(true);
  // Red on the left, turned clockwise, is red on top.
  const upright = await look(page, second.data);
  expect([upright.width, upright.height]).toEqual([200, 400]);
  expect(red(upright.topLeft) && red(upright.topRight)).toBe(true);
  expect(red(upright.bottomLeft)).toBe(false);
  expect(second.data.includes("Exif"), "what the camera wrote is gone").toBe(false);
});

test("a failed upload can be tried again and picks up where it stopped", async ({ page, bucket }) => {
  const api = new ApiMode();
  scriptUpload(api, bucket, { json: ready() });
  api.answerImport("POST /imp_1/start", failure(500, "internal"), { status: 202, json: { import: job("queued") } });
  api.answerImport("POST /imp_1/discard", { json: { import: job("discarded") } });
  bucket.statuses.push(403);
  await openFamily(page, api);
  await sendPdf(page);
  await expect(card(page)).toContainText("Your files weren’t sent");
  await expect(card(page)).not.toContainText("adults");
  // The bucket refused the form, so that import is cleaned up and the retry asks for a new one. Then the start fails.
  await expect.poll(() => api.importCalls()).toEqual(["POST ", "POST /imp_1/discard"]);
  await card(page).getByRole("button", { name: "Try again" }).tap();
  await expect.poll(() => api.importCalls().slice(2)).toEqual(["POST ", "POST /imp_1/start"]);
  await expect(card(page)).toContainText("Something went wrong");
  // Now everything is uploaded, and only the start is left to do.
  await card(page).getByRole("button", { name: "Try again" }).tap();
  await expect(card(page)).toContainText("Found 4 events", POLL);
  expect(api.importCalls().slice(4)).toEqual(["POST /imp_1/start", "GET /imp_1"]);
  expect(bucket.forms).toHaveLength(2);
});

test("a start that finds a file missing: the retry uploads again, to the same import", async ({ page, bucket }) => {
  const api = new ApiMode();
  scriptUpload(api, bucket, { json: ready() });
  api.answerImport("POST /imp_1/start", failure(422, "validation_error"), { status: 202, json: { import: job("queued") } });
  await openFamily(page, api);
  await sendPdf(page);
  await expect(card(page)).toContainText("Not all of them arrived.");
  await card(page).getByRole("button", { name: "Try again" }).tap();
  await expect(card(page)).toContainText("Found 4 events", POLL);
  expect(bucket.forms).toHaveLength(2);
  expect(api.importCalls()).toEqual(["POST ", "POST /imp_1/start", "POST /imp_1/start", "GET /imp_1"]);
});

test("cancelling a failed upload discards what was created for it", async ({ page, bucket }) => {
  const api = new ApiMode();
  scriptUpload(api, bucket);
  api.answerImport("POST /imp_1/start", failure(500, "internal"));
  api.answerImport("POST /imp_1/discard", { json: { import: job("discarded") } });
  await openFamily(page, api);
  await sendPdf(page);
  await card(page).getByRole("button", { name: "Cancel" }).tap();
  await expect(card(page)).toContainText("Cancelled. Nothing was added.");
  await expect(card(page).getByRole("button")).toHaveCount(0);
  await expect.poll(() => api.importCalls()).toEqual(["POST ", "POST /imp_1/start", "POST /imp_1/discard"]);
});

test("a start whose answer was lost is not an error on the second try", async ({ page, bucket }) => {
  const api = new ApiMode();
  scriptUpload(api, bucket, { json: ready() });
  api.answerImport("POST /imp_1/start", failure(500, "internal"), failure(409, "conflict"));
  await openFamily(page, api);
  await sendPdf(page);
  await card(page).getByRole("button", { name: "Try again" }).tap();
  await expect(card(page)).toContainText("Found 4 events");
});

test("handing the phone over mid-upload: every request still goes out as the person who sent it", async ({ page, bucket }) => {
  const api = new ApiMode();
  scriptUpload(api, bucket, { json: ready() });
  const held = deferred();
  bucket.hold = held.promise;
  await openFamily(page, api);
  await sendPdf(page);
  await expect.poll(() => bucket.forms.length).toBe(1);
  await page.getByRole("button", { name: /^Acting as / }).tap();
  await expect(page.getByRole("button", { name: /^Acting as / })).toHaveAccessibleName(/^Acting as Sam\./);
  await expect(card(page), "the conversation belongs to the last person").toHaveCount(0);
  held.release();
  await expect(banner(page)).toBeVisible(POLL);
  const writers = api.requests
    .filter((r) => r.method === "POST" && r.path.includes("/imports"))
    .map((r) => r.headers["x-airhead-member"]);
  expect(writers).toEqual(["mem_alex", "mem_alex"]);
});

/* ------------------------------------------------- refusals and errors -- */

for (const { status, body, says, retry } of [
  { status: 403, body: { error: { code: "forbidden", message: "x" } }, says: "Only adults can import a calendar. Ask a grown-up to do this part.", retry: false },
  { status: 429, body: { error: { code: "rate_limited", message: "x" } }, says: "Your family has reached today’s limit for calendar imports. Try again tomorrow.", retry: false },
  { status: 429, body: { message: "Too Many Requests" }, says: "Too busy right now. Try again in a minute.", retry: true },
  { status: 503, body: { error: { code: "not_configured", message: "The reader couldn’t be started. Try again shortly." } }, says: "The reader couldn’t be started. Try again shortly.", retry: true },
  { status: 422, body: { error: { code: "validation_error", message: "x" } }, says: "The server didn’t accept it.", retry: false },
  { status: 500, body: { error: { code: "internal", message: "kaboom" } }, says: "Something went wrong.", retry: true },
]) {
  test(`create answers ${status} ${body.error?.code ?? "from the gateway"}: said plainly`, async ({ page }) => {
    const api = new ApiMode();
    api.answerImport("POST ", { status, json: body });
    await openFamily(page, api);
    await sendPdf(page);
    await expect(card(page)).toContainText("Your files weren’t sent");
    await expect(card(page)).toContainText(says);
    await expect(card(page)).not.toContainText("kaboom");
    await expect(card(page).getByRole("button", { name: "Try again" })).toHaveCount(retry ? 1 : 0);
    expect(api.importCalls()).toEqual(["POST "]);
  });
}

const JOB_ERRORS: Record<string, string> = {
  fetch_blocked:
    "That site blocks automated readers. Send the document’s own link, a PDF, or a screenshot of the calendar instead.",
  fetch_failed: "That link didn’t open. Check that anyone with the link can view it",
  unsupported_type: "That kind of file can’t be read.",
  too_large: "That document is too big to read.",
  no_events_found: "No matching events were found.",
  model_error: "Something went wrong while reading it. Nothing was added.",
  timeout: "Reading it took too long, so it stopped.",
  not_configured: "The reader couldn’t be started.",
  something_new: "Something went wrong while reading it.",
};

test("a failed job says why and what to do instead, for every error code", async ({ page, agent }) => {
  const api = new ApiMode();
  const codes = Object.keys(JOB_ERRORS);
  for (const code of codes) {
    api.answerImport(`GET /imp_${code}`, {
      json: job("failed", { importId: `imp_${code}`, error: { code, message: code === "not_configured" ? "The reader couldn’t be started." : "server words" } }),
    });
    agent.reply({ reply: "Reading it now.", actions: [{ tool: "start_import", status: "ok", detail: `imp_${code}` }] });
  }
  await openFamily(page, api);
  for (const [index, code] of codes.entries()) {
    await composer(page).fill(`read https://example.org/${index}`);
    await sendButton(page).tap();
    await expect(card(page)).toHaveCount(index + 1);
    await expect(card(page).last()).toContainText("Couldn’t read that calendar");
    await expect(card(page).last()).toContainText(JOB_ERRORS[code] ?? "missing");
    await expect(card(page).last()).not.toContainText("server words");
  }
});

/* ---------------------------------------------------- the agent's card -- */

test("an import the agent started gets the same card, and is not a calendar change", async ({ page, agent }) => {
  const api = new ApiMode();
  api.answerImport("GET /imp_1", { json: job("queued") }, { json: ready() });
  agent.reply({
    reply: "I’m reading that calendar now.",
    actions: [{ tool: "start_import", status: "ok", detail: "imp_1" }],
  });
  agent.reply({ reply: "I couldn’t start that.", actions: [{ tool: "start_import", status: "error", detail: "rate_limited" }] });
  await openFamily(page, api);
  const before = api.count("GET", "/api/agenda");
  await composer(page).fill("add the dates from https://example.org/calendar for Riley");
  await sendButton(page).tap();
  await expect(card(page)).toContainText("Reading the calendar");
  await expect(page.locator(".ph-change")).toHaveCount(0);
  await expect(card(page)).toContainText("Found 4 events", POLL);
  await expect(banner(page), "the card is right there").toHaveCount(0);
  expect(api.count("GET", "/api/agenda")).toBe(before);

  await card(page).getByRole("button", { name: "Review" }).tap();
  await expect(rows(page)).toHaveCount(4);
  await sheet(page).getByRole("button", { name: "Close" }).tap();
  await expect(card(page)).toBeFocused();

  await composer(page).fill("and another");
  await sendButton(page).tap();
  await expect(page.locator(".ph-bubble--agent")).toHaveCount(2);
  await expect(card(page)).toHaveCount(1);
  await expect(page.getByText("Calendar updated")).toHaveCount(0);
});

test("a turn that starts an import without a word still shows its card, in its place", async ({ page, agent }) => {
  const api = new ApiMode();
  api.answerImport("GET /imp_1", { json: ready() });
  agent.reply({ actions: [{ tool: "start_import", status: "ok", detail: "imp_1" }] });
  agent.reply({ reply: "You’re welcome." });
  agent.reply({ actions: [{ tool: "start_import", status: "error", detail: "rate_limited" }] });
  await openFamily(page, api);
  for (const [i, text] of ["https://example.org/calendar for Riley", "thanks", "and another"].entries()) {
    await composer(page).fill(text);
    await sendButton(page).tap();
    await expect(page.locator(".ph-bubble--you")).toHaveCount(i + 1);
    await expect(page.locator(".ph-chat__working")).toHaveCount(0);
  }
  await expect(card(page)).toHaveCount(1);
  await expect(card(page)).toContainText("Found 4 events");
  await expect(banner(page)).toHaveCount(0);
  await expect(page.locator(".ph-bubble--agent"), "no empty bubble").toHaveText(["You’re welcome."]);
  const order = await page
    .locator(".ph-bubble--you, .ph-bubble--agent, .ph-import")
    .evaluateAll((els) => els.map((el) => (el.classList.contains("ph-import") ? "card" : (el.textContent ?? ""))));
  expect(order).toEqual(["https://example.org/calendar for Riley", "card", "thanks", "You’re welcome.", "and another"]);
  await card(page).getByRole("button", { name: "Review" }).tap();
  await expect(rows(page)).toHaveCount(4);
});

/* ------------------------------------------------------------ polling -- */

async function setHidden(page: Page, hidden: boolean): Promise<void> {
  await page.evaluate((value) => {
    Object.defineProperty(document, "hidden", { configurable: true, get: () => value });
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
}

test("nothing is asked while the app is out of sight; coming back asks at once", async ({ page, bucket }) => {
  const api = new ApiMode();
  scriptUpload(api, bucket, { json: job("reading") });
  await openFamily(page, api);
  await sendPdf(page);
  await expect.poll(() => api.count("GET", "/imp_1"), POLL).toBe(1);
  await setHidden(page, true);
  await page.waitForTimeout(3_200);
  expect(api.count("GET", "/imp_1")).toBe(1);
  api.answerImport("GET /imp_1", { json: ready() });
  await setHidden(page, false);
  await expect(card(page)).toContainText("Found 4 events", { timeout: 1_500 });
});

/** Lets `ms` pass in steps, so each answer can arrive before the next question is due. */
async function pass(page: Page, ms: number, step = 2_500): Promise<void> {
  for (let gone = 0; gone < ms; gone += step) {
    await page.clock.runFor(step);
    // One real round trip: answers are fetched for real, only the timers are faked.
    await page.evaluate(() => fetch("/manifest.json"));
  }
}

/** Reading, on a clock the test moves by hand. */
async function openReading(page: Page, bucket: UploadBucket): Promise<ApiMode> {
  await page.clock.install({ time: FIXED_NOW });
  const api = new ApiMode();
  scriptUpload(api, bucket, { json: job("reading") });
  await openFamily(page, api);
  await sendPdf(page);
  await expect(card(page)).toContainText("Reading the calendar");
  return api;
}

const BIG = "Big calendars can take several minutes. You can leave this screen; it’ll be here when you come back.";

test("a long read: often for two minutes, then every ten seconds, until sixteen; then it can be told to look again", async ({ page, bucket }) => {
  test.setTimeout(90_000);
  const api = await openReading(page, bucket);
  const asked = () => api.count("GET", "/imp_1");

  await pass(page, 110_000);
  await expect(card(page)).toContainText("This usually takes a minute or two.");
  const early = asked();
  expect(early, "every 2.5 s").toBeGreaterThanOrEqual(40);
  expect(early).toBeLessThanOrEqual(45);

  await pass(page, 20_000);
  await expect(card(page)).toContainText(BIG);
  const slow = asked();
  await pass(page, 120_000);
  expect(asked() - slow, "every 10 s").toBeGreaterThanOrEqual(10);
  expect(asked() - slow).toBeLessThanOrEqual(13);

  // 4:10 so far. Still asking just before the server's own limit of 16 minutes...
  await pass(page, 690_000, 10_000);
  await expect(card(page)).toContainText("Reading the calendar");
  await expect(card(page)).toContainText(BIG);
  // ...and just after it, so that the server's answer is the one shown. Then it stops.
  await pass(page, 80_000, 10_000);
  await expect(card(page)).toContainText("Still reading");
  await expect(card(page)).toContainText("This is taking longer than usual.");
  const stopped = asked();
  await pass(page, 60_000, 10_000);
  expect(asked()).toBe(stopped);

  await card(page).getByRole("button", { name: "Check again" }).tap();
  await expect.poll(asked).toBe(stopped + 1);
  await expect(card(page), "it is still a big one").toContainText(BIG);
  api.answerImport("GET /imp_1", { json: ready() });
  await pass(page, 5_000);
  await expect(card(page)).toContainText("Found 4 events");
});

test("the server's own timeout, just after sixteen minutes, is what a person sees", async ({ page, bucket }) => {
  test.setTimeout(60_000);
  const api = await openReading(page, bucket);
  await pass(page, 960_000, 10_000);
  await expect(card(page)).toContainText("Reading the calendar");
  api.answerImport("GET /imp_1", { json: job("failed", { error: { code: "timeout", message: "x" } }) });
  await pass(page, 20_000, 10_000);
  await expect(card(page)).toContainText("Reading it took too long, so it stopped.");
});

test("left for twenty minutes: nothing is asked meanwhile, and one look on coming back", async ({ page, bucket }) => {
  test.setTimeout(60_000);
  const api = await openReading(page, bucket);
  await setHidden(page, true);
  await pass(page, 1_200_000, 60_000);
  expect(api.count("GET", "/imp_1")).toBe(0);
  api.answerImport("GET /imp_1", { json: ready() });
  await setHidden(page, false);
  await expect(card(page)).toContainText("Found 4 events");
  expect(api.count("GET", "/imp_1")).toBe(1);
});

test("a dropped connection while reading is not the end of it; a vanished import is", async ({ page, bucket }) => {
  const api = new ApiMode();
  scriptUpload(api, bucket, failure(500, "internal"), { json: job("reading") }, failure(404, "not_found"));
  await openFamily(page, api);
  await sendPdf(page);
  await expect(card(page)).toContainText("Still trying", POLL);
  await expect(card(page)).toContainText("Nothing is added until", POLL);
  await expect(card(page)).toContainText("can’t be found any more", POLL);
  const asked = api.count("GET", "/imp_1");
  await page.waitForTimeout(3_000);
  expect(api.count("GET", "/imp_1")).toBe(asked);
});

/* ------------------------------------------------------------- review -- */

test("the review: summary, sources, months in order, dates, people, badges and defaults", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("GET /imp_1", {
    json: ready(DRAFTS, {
      sources: [
        { kind: "file", label: "fall.pdf", status: "ok" },
        { kind: "url", label: "example.org/spring", status: "failed", detail: "The site asked for a sign-in" },
      ],
    }),
  });
  await openFamily(page, api, [listed(ready())]);
  await banner(page).getByRole("button", { name: "Review" }).tap();

  await expect(sheet(page)).toContainText("Riley’s 4th-grade dates, plus orchestra and chess club.");
  await expect(sheet(page).getByRole("list", { name: "What was read" }).getByRole("listitem")).toHaveText([
    "Read fall.pdf",
    "Couldn’t read example.org/spring. The site asked for a sign-in",
  ]);
  await expect(sheet(page).locator(".ph-review__month")).toHaveText(["October 2026", "December 2026", "January 2027"]);
  await expect(rows(page).locator(".ph-draft__title")).toHaveText(["Picture day", "Chess club tournament", "Winter break", "Orchestra festival"]);
  await expect(row(page, "Chess club tournament").locator(".ph-draft__when")).toHaveText(looseText("Thu, Oct 8 · 6:30 PM – 7:45 PM"));
  await expect(row(page, "Winter break").locator(".ph-draft__when")).toHaveText("Mon, Dec 21 – Fri, Jan 1 · All day");
  await expect(row(page, "Picture day").locator(".ph-draft__when")).toHaveText("Thu, Oct 1 · All day");
  await expect(row(page, "Chess club tournament").locator(".member-tag__name")).toHaveText([memberName("mem_riley"), memberName("mem_sam")]);
  await expect(row(page, "Picture day")).toContainText("Already on your calendar");
  await expect(row(page, "Orchestra festival")).toContainText("Not sure about this one");
  await expect(row(page, "Orchestra festival")).toContainText("The photo cuts off this row.");

  const checked = () => rows(page).getByRole("checkbox").evaluateAll((els) => els.map((el) => (el as HTMLInputElement).checked));
  expect(await checked()).toEqual([false, true, true, false]);
  await expect(addButton(page)).toHaveText("Add 2 events");
  await sheet(page).getByRole("button", { name: "Select all" }).tap();
  expect(await checked()).toEqual([true, true, true, true]);
  await expect(addButton(page)).toHaveText("Add 4 events");
  await sheet(page).getByRole("button", { name: "Select none" }).tap();
  await expect(addButton(page)).toBeDisabled();
  await row(page, "Chess club tournament").tap();
  await expect(addButton(page)).toHaveText("Add 1 event");

  // The ticks are kept while the sheet is closed.
  await page.keyboard.press("Escape");
  await expect(sheet(page)).toHaveCount(0);
  await expect(card(page)).toBeFocused();
  await card(page).getByRole("button", { name: "Review" }).tap();
  expect(await checked()).toEqual([false, true, false, false]);
});

test("focus stays inside the review, and everything behind it is inert", async ({ page }) => {
  await openReady(page, new ApiMode());
  await expect(sheet(page)).toBeFocused();
  await expect(page.locator(".ph-shell")).toHaveAttribute("inert", "");
  for (const key of ["Shift+Tab", "Tab", "Tab", "Shift+Tab", "Shift+Tab", "Tab", "Tab", "Tab"]) {
    await page.keyboard.press(key);
    expect(await page.evaluate(() => document.activeElement?.closest('[role="dialog"]') !== null), key).toBe(true);
  }
});

test("130 drafts, 125 chosen: three batches, each acknowledged, then undo until none are left", async ({ page }) => {
  const api = new ApiMode();
  const all = manyDrafts(130);
  const ids = all.map((d) => d.draftId);
  const held = deferred();
  api.answerImport(
    "POST /imp_1/apply",
    { json: { import: applied(all, ids.slice(5, 65)), created: 60, skipped: 0, eventIds: [] } },
    { json: { import: applied(all, ids.slice(5, 125)), created: 60, skipped: 0, eventIds: [] }, hold: held.promise },
    { json: { import: applied(all, ids.slice(5)), created: 5, skipped: 0, eventIds: [] } },
  );
  await openReady(page, api, all);
  const before = api.count("GET", "/api/agenda");
  for (const i of [1, 2, 3, 4, 5]) await row(page, `Orchestra practice ${i}`).tap();
  await expect(addButton(page)).toHaveText("Add 125 events");
  await addButton(page).tap();
  await expect(sheetStatus(page)).toHaveText("Adding 60 of 125…");
  await expect(addButton(page)).toBeDisabled();
  await expect(rows(page).last().getByRole("checkbox")).toBeDisabled();
  held.release();

  await expect(sheet(page)).toHaveCount(0);
  await expect(card(page)).toContainText("Added 125 events");
  await expect(card(page)).toBeFocused();
  const batches = draftIds(api);
  expect(batches.map((b) => b.length)).toEqual([60, 60, 5]);
  expect(batches.flat()).toEqual(ids.slice(5));
  await expect.poll(() => api.count("GET", "/api/agenda"), "the agenda is fetched again").toBe(before + 1);

  api.answerImport(
    "POST /imp_1/undo",
    { json: { import: applied(all, ids.slice(65)), removed: 60, remaining: 65 } },
    { json: { import: applied(all, ids.slice(125)), removed: 60, remaining: 5 } },
    { json: { import: ready(all), removed: 5, remaining: 0 } },
  );
  await card(page).getByRole("button", { name: "Undo" }).tap();
  await expect(card(page)).toContainText("Taken off your calendar again");
  expect(api.count("POST", "/undo")).toBe(3);
  await expect.poll(() => api.count("GET", "/api/agenda")).toBe(before + 2);

  // And it can all be added again: nothing is still marked as added.
  await card(page).getByRole("button", { name: "Review" }).tap();
  await expect(rows(page).locator(".ph-draft__badge--added")).toHaveCount(0);
  await expect(addButton(page)).toHaveText("Add 125 events");
});

test("a batch that fails half-way keeps what was added and adds only the rest on a retry", async ({ page }) => {
  const api = new ApiMode();
  const all = manyDrafts(130);
  const ids = all.map((d) => d.draftId);
  api.answerImport(
    "POST /imp_1/apply",
    { json: { import: applied(all, ids.slice(0, 60)), created: 60, skipped: 0, eventIds: [] } },
    failure(500, "internal"),
    { json: { import: applied(all, ids.slice(0, 120)), created: 0, skipped: 60, eventIds: [] } },
    { json: { import: applied(all, ids), created: 10, skipped: 0, eventIds: [] } },
  );
  await openReady(page, api, all);
  const before = api.count("GET", "/api/agenda");
  await addButton(page).tap();
  await expect(sheetStatus(page)).toHaveText("At least 60 of 130 were added, then it stopped. Something went wrong.");
  await expect(rows(page).locator(".ph-draft__badge--added")).toHaveCount(60);
  await expect(addButton(page)).toHaveText("Try again with 70 events");
  await expect(addButton(page)).toBeFocused();
  await expect.poll(() => api.count("GET", "/api/agenda"), "what was added shows").toBe(before + 1);

  await page.keyboard.press("Escape");
  await expect(card(page)).toContainText("Added 60 events");
  await expect(card(page).getByRole("button")).toHaveText(["Try again", "Undo", "Review"]);
  await card(page).getByRole("button", { name: "Review" }).tap();
  await expect(sheetStatus(page), "still unsettled, so still said").toContainText("At least 60 of 130");
  await expect(addButton(page)).toHaveText("Try again with 70 events");
  await addButton(page).tap();
  await expect(sheet(page)).toHaveCount(0);
  await expect(card(page)).toContainText("Added 130 events");
  await expect(card(page).getByRole("button")).toHaveText(["Undo", "Review"]);
  expect(draftIds(api)).toEqual([ids.slice(0, 60), ids.slice(60, 120), ids.slice(60, 120), ids.slice(120)]);
});

for (const { how, answer, reason } of [
  { how: "a dropped connection", answer: { json: null, drop: true }, reason: "The server couldn’t be reached. Check your connection." },
  { how: "a 500", answer: failure(500, "internal"), reason: "Something went wrong." },
  { how: "a gateway timeout page", answer: { status: 504, json: { message: "Endpoint request timed out" } }, reason: "Something went wrong." },
]) {
  test(`${how} while adding: says events may have been added, and trying again sends the same ones`, async ({ page }) => {
    const api = new ApiMode();
    api.answerImport("POST /imp_1/apply", answer, {
      // The first attempt had got through: everything is skipped, nothing is added twice.
      json: { import: applied(DRAFTS, DEFAULTS), created: 0, skipped: 2, eventIds: [] },
    });
    await openReady(page, api);
    await addButton(page).tap();
    await expect(sheetStatus(page)).toHaveText(`Some events may have been added. ${reason}`);
    await expect(sheet(page)).not.toContainText("Nothing was added");
    await expect(addButton(page)).toHaveText("Try again with 2 events");
    await expect(sheet(page).getByRole("button", { name: "Undo" })).toBeVisible();
    await expect(sheet(page).getByRole("button", { name: "Discard" }), "would strand them").toHaveCount(0);
    expect(await horizontalOverflow(page)).toEqual([]);

    await sheet(page).getByRole("button", { name: "Close" }).tap();
    await expect(card(page)).toContainText("Adding didn’t finish");
    await expect(card(page)).toContainText("Some events may have been added.");
    await expect(card(page)).not.toContainText("Nothing");
    await expect(card(page).getByRole("button")).toHaveText(["Try again", "Undo", "Review"]);
    expect(await horizontalOverflow(page)).toEqual([]);
    const fill = (name: string) =>
      card(page).getByRole("button", { name }).evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(await fill("Try again"), "the main way on stands out").not.toBe(await fill("Undo"));

    await card(page).getByRole("button", { name: "Try again" }).tap();
    await expect(card(page)).toContainText("Added 2 events");
    await expect(card(page)).not.toContainText("may have been");
    await expect(card(page).getByRole("button")).toHaveText(["Undo", "Review"]);
    const [first, second] = draftIds(api);
    expect(first).toEqual(["d_concert", "d_break"]);
    expect(second).toEqual(first);
  });
}

test("no answer at all while adding counts as unclear too", async ({ page }) => {
  await page.clock.install({ time: FIXED_NOW });
  const api = new ApiMode();
  const never = deferred();
  api.answerImport("POST /imp_1/apply", { ...failure(500, "internal"), hold: never.promise });
  await openReady(page, api);
  await addButton(page).tap();
  await expect(sheetStatus(page)).toHaveText("Adding 0 of 2…");
  await page.clock.runFor(36_000);
  await expect(sheetStatus(page)).toHaveText("Some events may have been added. No answer came back. Check your connection.");
  never.release();
});

for (const { from, removed, says } of [
  { from: "the card", removed: 2, says: "Taken off your calendar again" },
  { from: "the sheet", removed: 0, says: "Nothing left on your calendar" },
]) {
  test(`after an unclear add, Undo from ${from} removes ${removed} and settles it`, async ({ page }) => {
    const api = new ApiMode();
    api.answerImport("POST /imp_1/apply", failure(500, "internal"));
    // The import never left `ready`: the server allows undo there for exactly this.
    api.answerImport("POST /imp_1/undo", { json: { import: ready(), removed, remaining: 0 } });
    await openReady(page, api);
    await addButton(page).tap();
    await expect(sheetStatus(page)).toContainText("may have been added");
    const before = api.count("GET", "/api/agenda");
    if (from === "the card") await sheet(page).getByRole("button", { name: "Close" }).tap();
    await (from === "the card" ? card(page) : sheet(page)).getByRole("button", { name: "Undo" }).tap();
    await expect(sheet(page)).toHaveCount(0);
    await expect(card(page)).toContainText(says);
    await expect(card(page)).toContainText("The 4 events it found are still here");
    await expect(card(page).getByRole("button")).toHaveText(["Review"]);
    expect(api.count("POST", "/undo")).toBe(1);
    await expect.poll(() => api.count("GET", "/api/agenda")).toBeGreaterThan(before);

    await card(page).getByRole("button", { name: "Review" }).tap();
    await expect(addButton(page)).toHaveText("Add 2 events");
    await expect(sheet(page).getByRole("button", { name: "Discard", exact: true })).toBeVisible();
  });
}

test("trying again after an unclear add finds that everything is there after all", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("POST /imp_1/apply", failure(500, "internal"), failure(409, "conflict"));
  await openReady(page, api);
  await addButton(page).tap();
  await expect(addButton(page)).toHaveText("Try again with 2 events");
  api.answerImport("GET /imp_1", { json: applied(DRAFTS, DEFAULTS) });
  await sheet(page).getByRole("button", { name: "Close" }).tap();
  await card(page).getByRole("button", { name: "Try again" }).tap();
  await expect(card(page)).toContainText("Added 2 events");
  await expect(card(page)).not.toContainText("may have been");
  await expect(card(page).getByRole("button")).toHaveText(["Undo", "Review"]);
});

test("a refusal after an unclear add does not claim that nothing was added", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("POST /imp_1/apply", failure(500, "internal"), failure(403, "forbidden"));
  await openReady(page, api);
  await addButton(page).tap();
  await expect(addButton(page)).toHaveText("Try again with 2 events");
  await addButton(page).tap();
  await expect(sheetStatus(page)).toContainText("Some events may have been added. Only adults can import a calendar.");
  await expect(sheet(page).getByRole("button", { name: "Undo" })).toBeVisible();
});

test("a minor is told plainly that adding is for adults; an undo that fails says so", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("POST /imp_1/apply", failure(403, "forbidden"), {
    json: { import: applied(DRAFTS, DEFAULTS), created: 2, skipped: 0, eventIds: [] },
  });
  api.answerImport("POST /imp_1/undo", failure(403, "forbidden"));
  await openReady(page, api);
  await addButton(page).tap();
  await expect(sheetStatus(page)).toHaveText(
    "Nothing was added. Only adults can import a calendar. Ask a grown-up to do this part.",
  );
  await expect(row(page, "Chess club tournament").getByRole("checkbox")).toBeChecked();
  // A clear no: nothing to recover from, so nothing is offered for it.
  await expect(sheet(page).getByRole("button", { name: "Undo" })).toHaveCount(0);
  await expect(addButton(page)).toHaveText("Add 2 events");
  await addButton(page).tap();
  await expect(card(page)).toContainText("Added 2 events");
  await card(page).getByRole("button", { name: "Undo" }).tap();
  await expect(card(page)).toContainText("Nothing was removed. Only adults");
  await expect(card(page)).toContainText("Added 2 events");
});

test("undo carries on past a batch that was already deleted by hand", async ({ page }) => {
  const api = new ApiMode();
  const all = manyDrafts(70);
  const ids = all.map((d) => d.draftId);
  const full = applied(all, ids);
  // A `ready` status part-way is an answer like any other: undo is allowed there too.
  api.answerImport(
    "POST /imp_1/undo",
    { json: { import: { ...applied(all, ids.slice(60)), status: "ready" }, removed: 0, remaining: 10 } },
    { json: { import: ready(all), removed: 10, remaining: 0 } },
  );
  await openFamily(page, api, [listed(full)]);
  await card(page).getByRole("button", { name: "Undo" }).tap();
  await expect(card(page)).toContainText("Taken off your calendar again");
  expect(api.count("POST", "/undo")).toBe(2);
});

test("undo gives up when what is left does not go down", async ({ page }) => {
  const api = new ApiMode();
  const all = manyDrafts(70);
  const ids = all.map((d) => d.draftId);
  api.answerImport("POST /imp_1/undo", {
    json: { import: applied(all, ids.slice(60)), removed: 0, remaining: 10 },
  });
  await openFamily(page, api, [listed(applied(all, ids))]);
  await card(page).getByRole("button", { name: "Undo" }).tap();
  await expect(card(page)).toContainText("Nothing was removed. Something went wrong.");
  expect(api.count("POST", "/undo")).toBe(2);
  await expect(card(page).getByRole("button", { name: "Undo" })).toBeVisible();
});

test("closing mid-way stops nothing: the card carries the progress", async ({ page }) => {
  const api = new ApiMode();
  const held = deferred();
  api.answerImport("POST /imp_1/apply", {
    json: { import: applied(DRAFTS, DEFAULTS), created: 2, skipped: 0, eventIds: [] },
    hold: held.promise,
  });
  await openReady(page, api);
  await addButton(page).tap();
  await sheet(page).getByRole("button", { name: "Close" }).tap();
  await expect(card(page)).toContainText("Adding events");
  await expect(card(page)).toContainText("0 of 2 so far…");
  held.release();
  await expect(card(page)).toContainText("Added 2 events");
});

test("discarding asks first, then closes to the card; the banner is gone too", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("POST /imp_1/discard", { json: { import: job("discarded") } });
  await openReady(page, api);
  await sheet(page).getByRole("button", { name: "Discard", exact: true }).tap();
  await expect(sheet(page).getByRole("button", { name: "Keep it" })).toBeFocused();
  await sheet(page).getByRole("button", { name: "Keep it" }).tap();
  await expect(addButton(page)).toBeVisible();
  expect(api.count("POST", "/discard")).toBe(0);

  await sheet(page).getByRole("button", { name: "Discard", exact: true }).tap();
  await sheet(page).getByRole("button", { name: "Discard it" }).tap();
  await expect(sheet(page)).toHaveCount(0);
  await expect(card(page)).toContainText("Import discarded");
  await expect(card(page)).toContainText("Nothing was added to your calendar.");
  await expect(card(page).getByRole("button")).toHaveCount(0);
  await expect(banner(page)).toHaveCount(0);
});

test("discarded on another phone meanwhile: adding explains itself and the sheet closes", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("POST /imp_1/apply", failure(409, "conflict"));
  await openReady(page, api);
  api.answerImport("GET /imp_1", { json: job("discarded") });
  await addButton(page).tap();
  await expect(sheet(page)).toHaveCount(0);
  await expect(card(page)).toContainText("Import discarded");
});

/* ------------------------------------------------------------- banner -- */

test("the banner: only for a ready import, asks for five, and waits for one still being read", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("GET /imp_2", { json: job("reading", { importId: "imp_2" }) }, { json: ready(DRAFTS, { importId: "imp_2" }) });
  await openFamily(page, api, [
    job("reading", { importId: "imp_2" }),
    job("failed", { importId: "imp_4" }),
    job("discarded", { importId: "imp_5" }),
    job("awaiting_upload", { importId: "imp_6" }),
  ]);
  await expect(banner(page)).toHaveCount(0);
  await expect(banner(page)).toHaveText(/^A calendar import is ready to review/, POLL);
  expect(new Set(api.importCalls())).toEqual(new Set(["GET /imp_2"]));
  const b = await box(banner(page).getByRole("button", { name: "Review" }));
  expect(Math.min(b.width, b.height)).toBeGreaterThanOrEqual(44);
});

test("reviewed on another phone meanwhile: coming back to the app takes the banner away", async ({ page }) => {
  const api = new ApiMode();
  await openFamily(page, api, [job("ready", { counts: { drafts: 4, applied: 0 } })]);
  await expect(banner(page)).toBeVisible();
  api.answerImport("GET ", {
    json: { imports: [listed(job("discarded"), { updatedAt: "2026-09-30T13:00:00Z" })] },
  });
  await setHidden(page, true);
  await setHidden(page, false);
  await expect(banner(page)).toHaveCount(0);
});

/* ------------------------------------------- applied on an earlier visit -- */

const earlier = (page: Page) => page.locator(".ph-import--earlier");
const DAY = 86_400_000;
const ago = (ms: number) => new Date(FIXED_NOW.getTime() - ms).toISOString();

test("added on an earlier visit: a quiet line with Review and Undo, and undo works from it", async ({ page }) => {
  const api = new ApiMode();
  const full = applied(DRAFTS, DEFAULTS);
  api.answerImport("GET /imp_1", { json: full });
  await openFamily(page, api, [listed(full, { updatedAt: ago(6 * DAY) })]);
  await expect(earlier(page)).toContainText("Added 2 events from a calendar import");
  await expect(earlier(page).getByRole("button")).toHaveText(["Undo", "Review"]);
  await expect(banner(page)).toHaveCount(0);
  expect(await horizontalOverflow(page)).toEqual([]);
  expect(api.importCalls(), "an applied import is not polled").toEqual([]);

  await earlier(page).getByRole("button", { name: "Review" }).tap();
  await expect(rows(page).locator(".ph-draft__badge--added")).toHaveCount(2);
  await sheet(page).getByRole("button", { name: "Close" }).tap();
  // One card for one import: it is in the conversation now, and the line is gone.
  await expect(earlier(page)).toHaveCount(0);
  await expect(card(page)).toHaveCount(1);
  await expect(card(page)).toBeFocused();

  // A fresh load offers it again, and Undo can be used without opening anything.
  await page.reload();
  await expect(earlier(page)).toBeVisible();
  const before = api.count("GET", "/api/agenda");
  api.answerImport(
    "POST /imp_1/undo",
    { json: { import: applied(DRAFTS, ["d_break"]), removed: 1, remaining: 1 } },
    { json: { import: ready(), removed: 1, remaining: 0 } },
  );
  await earlier(page).getByRole("button", { name: "Undo" }).tap();
  await expect(card(page)).toHaveCount(1);
  await expect(card(page)).toContainText("Taken off your calendar again");
  await expect(earlier(page)).toHaveCount(0);
  await expect(banner(page)).toHaveCount(0);
  expect(api.count("POST", "/undo")).toBe(2);
  await expect.poll(() => api.count("GET", "/api/agenda")).toBe(before + 1);
});

test("only the most recently applied import, and only for seven days", async ({ page }) => {
  const api = new ApiMode();
  const past = (importId: string, applied: number, updatedAt: string) =>
    job("applied", { importId, updatedAt, counts: { drafts: 9, applied } });
  // Newest created first, as the list is; the older one was changed last.
  await openFamily(page, api, [past("imp_1", 3, ago(2 * DAY)), past("imp_2", 5, ago(DAY))]);
  await expect(earlier(page)).toHaveCount(1);
  await expect(earlier(page)).toContainText("Added 5 events");

  api.answerImport("GET ", { json: { imports: [past("imp_1", 3, ago(7 * DAY + 60_000))] } });
  await page.reload();
  await expect(attach(page)).toBeVisible();
  await expect.poll(() => api.count("GET", "/api/imports")).toBe(2);
  await page.waitForTimeout(250);
  await expect(earlier(page)).toHaveCount(0);
});

for (const status of ["ready", "discarded", "failed"]) {
  test(`a ${status} import does not show the line`, async ({ page }) => {
    const api = new ApiMode();
    await openFamily(page, api, [job(status, { counts: { drafts: 4, applied: 0 } })]);
    await expect.poll(() => api.count("GET", "/api/imports")).toBe(1);
    await expect(banner(page)).toHaveCount(status === "ready" ? 1 : 0);
    await page.waitForTimeout(250);
    await expect(earlier(page)).toHaveCount(0);
    await expect(card(page)).toHaveCount(0);
  });
}

test("added on another phone: the line appears on coming back, and goes when it is discarded there", async ({ page }) => {
  const api = new ApiMode();
  await openFamily(page, api, [listed(ready())]);
  await expect(banner(page)).toBeVisible();
  const comeBack = async (row: Record<string, unknown>) => {
    api.answerImport("GET ", { json: { imports: [row] } });
    await setHidden(page, true);
    await setHidden(page, false);
  };
  await comeBack(listed(applied(DRAFTS, DEFAULTS), { updatedAt: "2026-09-30T12:50:00Z" }));
  await expect(earlier(page)).toContainText("Added 2 events from a calendar import");
  await expect(banner(page)).toHaveCount(0);
  await comeBack(listed(job("discarded"), { updatedAt: "2026-09-30T12:55:00Z" }));
  await expect(earlier(page)).toHaveCount(0);
});

test("just added in this conversation: no second line, until the phone changes hands", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("POST /imp_1/apply", { json: { import: applied(DRAFTS, DEFAULTS), created: 2, skipped: 0, eventIds: [] } });
  await openReady(page, api);
  await addButton(page).tap();
  await expect(card(page)).toHaveCount(1);
  await expect(card(page)).toContainText("Added 2 events");
  await expect(earlier(page)).toHaveCount(0);
  await page.getByRole("button", { name: /^Acting as / }).tap();
  await expect(earlier(page)).toContainText("Added 2 events from a calendar import");
});

test("when everything was added, the review says so and offers nothing to tick", async ({ page }) => {
  const api = new ApiMode();
  const full = applied(DRAFTS, DRAFTS.map((d) => d.draftId));
  api.answerImport("GET /imp_1", { json: full });
  await openFamily(page, api, [listed(full)]);
  await earlier(page).getByRole("button", { name: "Review" }).tap();
  await expect(sheet(page)).toContainText("All of these are on your calendar.");
  await expect(addButton(page)).toHaveCount(0);
  await expect(sheet(page).getByRole("button", { name: "Discard", exact: true })).toHaveCount(0);
});

test("a list that will not load says so in the sheet and can be tried again", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("GET /imp_1", failure(500, "internal"), { json: ready() });
  await openFamily(page, api, [job("ready", { counts: { drafts: 4, applied: 0 } })]);
  await banner(page).getByRole("button", { name: "Review" }).tap();
  await expect(sheetStatus(page)).toContainText("The list didn’t load.");
  await sheet(page).getByRole("button", { name: "Try again" }).tap();
  await expect(rows(page)).toHaveCount(4);
  await expect(sheetStatus(page)).toHaveText("");
});

test("signing out forgets everything", async ({ page }) => {
  const api = new ApiMode();
  await page.route("https://cognito-idp.us-east-1.amazonaws.com/", (route) => route.fulfill({ json: {} }));
  await openFamily(page, api, [job("ready", { counts: { drafts: 4, applied: 0 } })]);
  await expect(banner(page)).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).tap();
  await page.getByRole("button", { name: "Tap again" }).tap();
  await page.getByRole("button", { name: "View the demo" }).tap();
  await expect(composer(page)).toBeVisible();
  await expect(banner(page)).toHaveCount(0);
  await expect(attach(page)).toHaveCount(0);
});

/* ------------------------------------------------------- fixture mode -- */

test("fixture mode plays the whole flow without a single request, and the agenda shows it", async ({ page }) => {
  await openFixture(page);
  await sendPdf(page);
  await expect(card(page)).toContainText("Reading the calendar");
  await expect(card(page)).toContainText("Found 13 events", POLL);
  await card(page).getByRole("button", { name: "Review" }).tap();
  await expect(sheet(page)).toContainText("Sample data");
  await expect(rows(page).filter({ hasText: "Already on your calendar" })).toHaveCount(1);
  await expect(rows(page).filter({ hasText: "Not sure about this one" })).toHaveCount(1);
  await addButton(page).tap();
  await expect(card(page)).toContainText("Added 11 events");
  const tab = (name: string) => page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name });
  await tab("Agenda").tap();
  await expect(page.locator(".ph-agenda")).toContainText("Chess club trip forms due");
  await tab("Ask").tap();
  await card(page).getByRole("button", { name: "Undo" }).tap();
  await expect(card(page)).toContainText("Taken off your calendar again");
  await tab("Agenda").tap();
  await expect(page.locator(".ph-agenda")).not.toContainText("Chess club trip forms due");
});

/* ------------------------------------------------------------- layout -- */

for (const size of [
  { width: 360, height: 740 },
  { width: 390, height: 844 },
  { width: 740, height: 360 },
]) {
  test.describe(`at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("composer, card and review fit, with targets of 44px or more", async ({ page }) => {
      await openFixture(page);
      const long = `${"very-long-file-name-".repeat(6)}.pdf`;
      await picker(page).setInputFiles([PDF, { ...PDF, name: long }]);
      await composer(page).fill(NOTE);
      expect(await horizontalOverflow(page), "attached").toEqual([]);
      const input = await box(composer(page));
      expect(input.width, "room to type").toBeGreaterThanOrEqual(120);
      const clip = await box(attach(page));
      expect(Math.min(clip.width, clip.height)).toBeGreaterThanOrEqual(44);
      const font = await composer(page).evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
      expect(font).toBeGreaterThanOrEqual(16);

      await sendButton(page).tap();
      expect(await horizontalOverflow(page), "sending").toEqual([]);
      await expect(card(page)).toContainText("Found 13 events", POLL);
      expect(await horizontalOverflow(page), "ready").toEqual([]);
      await card(page).getByRole("button", { name: "Review" }).tap();
      await expect(rows(page)).toHaveCount(13);
      expect(await horizontalOverflow(page), "review").toEqual([]);
      for (const target of await sheet(page).locator("button, .ph-draft__label").all()) {
        await target.scrollIntoViewIfNeeded();
        const b = await box(target);
        expect(Math.min(b.width, b.height), (await target.textContent()) ?? "").toBeGreaterThanOrEqual(44);
      }
      // Always on screen, however far the list is scrolled.
      const add = await box(addButton(page));
      expect(add.y + add.height).toBeLessThanOrEqual(size.height);
      await sheet(page).getByRole("button", { name: "Discard", exact: true }).tap();
      expect(await horizontalOverflow(page), "asking").toEqual([]);
    });
  });
}

for (const { size, visible } of [
  { size: { width: 360, height: 740 }, visible: 420 },
  { size: { width: 740, height: 360 }, visible: 170 },
]) {
  test.describe(`keyboard up at ${size.width}x${size.height}`, () => {
    test.use(sized(size));

    test("with five files attached, the note and Send stay in the visible part", async ({ page }) => {
      await openFixture(page);
      await picker(page).setInputFiles(Array.from({ length: 5 }, (_, i) => ({ ...PDF, name: `calendar page ${i + 1}.pdf` })));
      await expect(chips(page)).toHaveCount(5);
      await composer(page).tap();
      await setVisualViewportHeight(page, visible);
      await expect(page.locator(".phone")).toHaveAttribute("data-keyboard", "open");
      await composer(page).fill("Riley, 4th grade\norchestra\nchess club\nthis year\nand next");
      for (const target of [composer(page), sendButton(page), attach(page)]) {
        const b = await box(target);
        expect(b.y).toBeGreaterThanOrEqual(0);
        expect(b.y + b.height).toBeLessThanOrEqual(visible);
        expect(b.height).toBeGreaterThanOrEqual(44);
      }
      expect(await horizontalOverflow(page)).toEqual([]);
    });
  });
}

test("with reduced motion the busy dots hold still", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("GET /imp_1", { json: job("reading") });
  await openFamily(page, api);
  await page.locator(".phone").waitFor();
  expect(await page.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches)).toBe(true);
  const held = deferred();
  api.answerImport("POST ", { ...failure(500, "internal"), hold: held.promise });
  await sendPdf(page);
  const dots = card(page).locator(".ph-chat__dots i").first();
  await expect(dots).toBeVisible();
  const style = await dots.evaluate((el) => {
    const s = getComputedStyle(el);
    return [parseFloat(s.animationDuration), s.animationIterationCount];
  });
  expect(style[0]).toBeLessThan(0.001);
  expect(style[1]).toBe("1");
  held.release();
  await expect(card(page)).toContainText("weren’t sent");
});

test("300 rows: ticking one is quick and leaves the others alone", async ({ page }) => {
  await openReady(page, new ApiMode(), manyDrafts(300));
  // Rows off screen are skipped by layout; the one ticked is the only one touched.
  const touched = await sheet(page).evaluate(async (dialog) => {
    const changed = new Set<Element>();
    const observer = new MutationObserver((records) => {
      for (const { target } of records) {
        const near = target instanceof Element ? target.closest(".ph-draft") : target.parentElement?.closest(".ph-draft");
        if (near !== null && near !== undefined) changed.add(near);
      }
    });
    observer.observe(dialog, { subtree: true, childList: true, attributes: true, characterData: true });
    dialog.querySelectorAll<HTMLInputElement>(".ph-draft__box")[150]?.click();
    await new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 0)));
    observer.disconnect();
    return changed.size;
  });
  expect(touched).toBeLessThanOrEqual(1);
  await expect(addButton(page)).toHaveText("Add 299 events");
  expect(await rows(page).first().evaluate((el) => getComputedStyle(el).contentVisibility)).toBe("auto");
});

test("the acting member decides who the events belong to", async ({ page }) => {
  const api = new ApiMode();
  api.answerImport("POST /imp_1/apply", { json: { import: applied(DRAFTS, DEFAULTS), created: 2, skipped: 0, eventIds: [] } });
  const full = ready();
  api.answerImport("GET /imp_1", { json: full });
  await openFamily(page, api, [job("ready", { counts: { drafts: 4, applied: 0 } })]);
  await page.getByRole("button", { name: /^Acting as / }).tap();
  const second = AGENDA.members[1];
  if (second === undefined) throw new Error("fixture needs two members");
  await expect(page.getByRole("button", { name: /^Acting as / })).toHaveAccessibleName(new RegExp(`^Acting as ${second.displayName}`));
  await banner(page).getByRole("button", { name: "Review" }).tap();
  await addButton(page).tap();
  await expect(card(page)).toContainText("Added 2 events");
  const apply = api.requests.find((r) => r.path.endsWith("/apply"));
  expect(apply?.headers["x-airhead-member"]).toBe(second.memberId);
});
