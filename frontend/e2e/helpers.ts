/**
 * Shared pieces of the smoke suite: a `test` with the network guard and the
 * fixed clock built in, an agent-turn stub, an overflow check, a fake speech
 * recogniser, and the bundled fixtures read straight from `src/fixtures/`.
 */

import { readFileSync } from "node:fs";
import { createServer, type IncomingHttpHeaders, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { fileURLToPath } from "node:url";

import { test as base, expect, type Locator, type Page, type Route } from "@playwright/test";

export { sized } from "./sized";

/* -------------------------------------------------------------- clock -- */

/** Wednesday, Sep 30 2026, 8:44 AM in the household zone (the config pins `timezoneId`). */
export const FIXED_NOW = new Date("2026-09-30T08:44:00-04:00");
export const TODAY = "2026-09-30";

/* ----------------------------------------------------------- fixtures -- */

function readJson<T>(relative: string): T {
  return JSON.parse(readFileSync(fileURLToPath(new URL(relative, import.meta.url)), "utf8")) as T;
}

export interface FixtureMember {
  memberId: string;
  displayName: string;
}

export interface FixtureEvent {
  eventId: string;
  title: string;
  startLocal: string;
  endLocal: string;
  memberIds: string[];
}

interface AgendaFixture {
  range: { start: string; end: string; tz: string };
  members: FixtureMember[];
  days: { date: string; rows: { kind: string; eventIds?: string[] }[] }[];
}

export const AGENDA = readJson<AgendaFixture>("../src/fixtures/agenda.sample.json");
export const EVENTS = readJson<{ events: Record<string, FixtureEvent> }>("../src/fixtures/events.sample.json").events;

/** The app shifts every fixture date by this many days so day one is today (`api.ts`). */
const DAY_MS = 86_400_000;
export const FIXTURE_DELTA = Math.round((Date.parse(TODAY) - Date.parse(AGENDA.range.start)) / DAY_MS);

export function memberName(memberId: string): string {
  const member = AGENDA.members.find((m) => m.memberId === memberId);
  if (member === undefined) throw new Error(`fixture has no member ${memberId}`);
  return member.displayName;
}

/** A regex for `text` that tolerates any whitespace (ICU puts U+202F before "AM"). */
export function looseText(text: string): RegExp {
  const escaped = text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(escaped.replace(/\s+/g, "\\s+"));
}

/* ------------------------------------------------------- agent stub -- */

export interface TurnRequest {
  message: string;
  now: string;
  tz: string;
  conversationId?: string;
  confirm?: { callId: string; approved: boolean };
}

export interface TurnBody {
  reply?: string;
  actions?: { tool: string; status: string; eventId?: string; detail?: string }[];
  pendingConfirmation?: { callId: string; tool: string; summary: string; eventId?: string };
}

export interface Deferred {
  promise: Promise<void>;
  release: () => void;
}

export function deferred(): Deferred {
  let release = () => {};
  const promise = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

/**
 * Stands in for `POST /api/agent/turn`. Replies are scripted in order; a
 * request with nothing scripted gets a 500 and fails the test at teardown.
 * `hold` keeps a reply in flight until the test releases it.
 */
export class AgentStub {
  readonly requests: TurnRequest[] = [];
  unscripted = 0;
  private readonly script: { body: TurnBody; hold?: Promise<void> }[] = [];
  private turn = 0;

  async install(page: Page): Promise<void> {
    await page.route("**/api/agent/turn", (route) => this.handle(route));
  }

  /** Queue the next reply. */
  reply(body: TurnBody, options: { hold?: Promise<void> } = {}): this {
    this.script.push(options.hold !== undefined ? { body, hold: options.hold } : { body });
    return this;
  }

  private async handle(route: Route): Promise<void> {
    const request = route.request();
    if (request.method() !== "POST") {
      await route.fulfill({ status: 405, body: "" });
      return;
    }
    this.requests.push(request.postDataJSON() as TurnRequest);
    const next = this.script.shift();
    if (next === undefined) {
      this.unscripted += 1;
      await route.fulfill({
        status: 500,
        json: { error: { code: "unscripted", message: "The test did not script this agent turn" } },
      });
      return;
    }
    if (next.hold !== undefined) await next.hold;
    this.turn += 1;
    await route.fulfill({
      json: {
        conversationId: "cnv_test",
        turnId: `turn_${this.turn}`,
        reply: next.body.reply ?? "",
        actions: next.body.actions ?? [],
        ...(next.body.pendingConfirmation !== undefined
          ? { pendingConfirmation: next.body.pendingConfirmation }
          : {}),
        usage: { inputTokens: 0, outputTokens: 0, cacheReadInputTokens: 0 },
      },
    });
  }
}

/** A delete gate for one fixture event. */
export function deleteGate(eventId: string, callId = "call_del_1"): TurnBody {
  const event = EVENTS[eventId];
  if (event === undefined) throw new Error(`fixture has no event ${eventId}`);
  return {
    reply: "I can delete that for you.",
    pendingConfirmation: {
      callId,
      tool: "delete_event",
      summary: `Delete "${event.title}"?`,
      eventId,
    },
  };
}

/* --------------------------------------------------------- API mode -- */

export interface ApiRequest {
  method: string;
  path: string;
  headers: Record<string, string>;
  body: unknown;
}

/** One scripted answer to `POST …/api/feedback`. */
export interface FeedbackAnswer {
  status: number;
  json: unknown;
  hold?: Promise<void>;
}

export const FEEDBACK_OK: FeedbackAnswer = {
  status: 201,
  json: { feedbackId: "fb_0123456789ab", createdAt: "2026-09-30T12:44:00Z" },
};

/** One scripted answer to a calendar import route. */
export interface ImportAnswer {
  status?: number;
  json: unknown;
  hold?: Promise<void>;
  /** The connection drops instead: the server may or may not have done it. */
  drop?: boolean;
}

export const IMPORT_CONFIG = {
  enabled: true,
  maxUrls: 5,
  maxFiles: 5,
  maxPdfBytes: 8 * 1024 * 1024,
  maxImageBytes: 3_500_000,
  accept: ["application/pdf", "image/jpeg", "image/png", "image/webp", "image/gif"],
  dailyCap: 10,
};

/**
 * The same built bundle, talking to a real API that is stubbed here.
 *
 * Vite inlines `VITE_API_BASE` as a plain string and everything downstream
 * reads it at run time, so filling in that one empty string in the served
 * script is exactly the build the deploy workflow makes. Nothing leaves the
 * page: every API path is answered below, and an unknown one still trips the
 * `blocked` guard. The agent turn is left to `AgentStub`.
 */
export class ApiMode {
  readonly requests: ApiRequest[] = [];
  /** Answers every agenda request with a 500, as when the connection is down. */
  agendaDown = false;
  private readonly feedback: FeedbackAnswer[] = [];
  /** What `GET /api/imports/config` says. Not set up unless a test turns it on. */
  importConfig: unknown = { ...IMPORT_CONFIG, enabled: false };
  private readonly imports = new Map<string, ImportAnswer[]>();

  /** `family` starts signed in (a seeded session); `demo` starts on the launch screen. */
  async install(page: Page, realm: "family" | "demo", baseURL: string): Promise<void> {
    const origin = new URL(baseURL).origin;
    await page.route("**/assets/*.js", async (route) => {
      const response = await route.fetch();
      const source = await response.text();
      const inlined = 'VITE_API_BASE:""';
      if (source.split(inlined).length !== 2) {
        throw new Error("the bundle no longer inlines VITE_API_BASE the way ApiMode expects");
      }
      await route.fulfill({ response, body: source.replace(inlined, `VITE_API_BASE:${JSON.stringify(origin)}`) });
    });
    await page.route(/\/api\//, (route) => this.handle(route));
    if (realm === "family") {
      await page.addInitScript(
        (expiresAt: number) => {
          window.localStorage.setItem(
            "airhead.session.v1",
            JSON.stringify({
              username: "placeholder",
              region: "us-east-1",
              clientId: "placeholder",
              refreshToken: "placeholder-refresh",
              accessToken: "placeholder-access",
              expiresAt,
            }),
          );
        },
        FIXED_NOW.getTime() + DAY_MS,
      );
    }
  }

  answerFeedback(answer: FeedbackAnswer): this {
    this.feedback.push(answer);
    return this;
  }

  /**
   * Script an import route, named from `/api/imports` on: `"POST "`,
   * `"GET /imp_1"`, `"POST /imp_1/apply"`. Answers are given in order and the
   * last one repeats (the phone polls). A route nobody scripted fails the test.
   */
  answerImport(route: string, ...answers: ImportAnswer[]): this {
    this.imports.set(route, answers);
    return this;
  }

  /** The import requests made so far, in order, named the same way. Config and list calls are left out. */
  importCalls(): string[] {
    return this.requests
      .filter((r) => r.path.startsWith("/family/api/imports"))
      .map((r) => `${r.method} ${r.path.slice("/family/api/imports".length)}`)
      .filter((call) => call !== "GET /config" && call !== "GET ");
  }

  count(method: string, pathSuffix: string): number {
    return this.requests.filter((r) => r.method === method && r.path.endsWith(pathSuffix)).length;
  }

  private async handle(route: Route): Promise<void> {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/api/agent/turn")) return route.fallback();
    this.requests.push({
      method: request.method(),
      path,
      headers: await request.allHeaders(),
      body: request.postDataJSON() as unknown,
    });
    if (path === "/api/auth/config") {
      return route.fulfill({ json: { familyLogin: false, region: null, clientId: null } });
    }
    if (/^(\/family)?\/api\/members$/.test(path)) return route.fulfill({ json: { members: AGENDA.members } });
    if (/^(\/family)?\/api\/routines$/.test(path)) return route.fulfill({ json: { routines: [] } });
    if (/^(\/family)?\/api\/agenda$/.test(path)) {
      return this.agendaDown
        ? route.fulfill({ status: 500, json: { error: { code: "internal", message: "Down" } } })
        : route.fulfill({ json: AGENDA });
    }
    const event = /^(?:\/family)?\/api\/events\/([^/]+)$/.exec(path)?.[1];
    if (event !== undefined && EVENTS[event] !== undefined) return route.fulfill({ json: EVENTS[event] });
    if (path === "/family/api/imports/config") return route.fulfill({ json: this.importConfig });
    if (path.startsWith("/family/api/imports")) {
      const script = this.imports.get(`${request.method()} ${path.slice("/family/api/imports".length)}`) ?? [];
      const answer = script.length > 1 ? script.shift() : script[0];
      if (answer !== undefined) {
        if (answer.hold !== undefined) await answer.hold;
        if (answer.drop === true) return route.abort("connectionreset");
        return route.fulfill({ status: answer.status ?? 200, json: answer.json });
      }
    }
    if (path === "/family/api/feedback" && request.method() === "POST") {
      const answer = this.feedback.shift();
      if (answer !== undefined) {
        if (answer.hold !== undefined) await answer.hold;
        return route.fulfill({ status: answer.status, json: answer.json });
      }
    }
    return route.fallback();
  }
}

/* ------------------------------------------------------ upload bucket -- */

export interface FormPart {
  name: string;
  filename?: string;
  contentType?: string;
  data: Buffer;
}

export interface UploadedForm {
  headers: IncomingHttpHeaders;
  parts: FormPart[];
}

function parseForm(contentType: string, body: Buffer): FormPart[] {
  const boundary = /boundary=(.+)$/.exec(contentType)?.[1];
  if (boundary === undefined) throw new Error(`not a multipart form: ${contentType}`);
  // latin1 keeps one character per byte, so offsets are byte offsets.
  const text = body.toString("latin1");
  return text
    .split(`--${boundary}`)
    .slice(1, -1)
    .map((raw) => {
      const split = raw.indexOf("\r\n\r\n");
      const head = raw.slice(0, split);
      const part: FormPart = {
        name: /\bname="([^"]*)"/.exec(head)?.[1] ?? "",
        data: Buffer.from(raw.slice(split + 4, -2), "latin1"),
      };
      const filename = /filename="([^"]*)"/.exec(head)?.[1];
      if (filename !== undefined) part.filename = Buffer.from(filename, "latin1").toString("utf8");
      const type = /Content-Type: (.+)/i.exec(head)?.[1];
      if (type !== undefined) part.contentType = type.trim();
      return part;
    });
}

/**
 * Stands in for the presigned S3 POST. A real server on another origin, not a
 * route stub: the browser does not show file contents to Playwright, and what
 * matters here is the bytes on the wire, their order, and the headers.
 */
export class UploadBucket {
  readonly forms: UploadedForm[] = [];
  /** Statuses for the next uploads, then 204 as S3 answers. */
  readonly statuses: number[] = [];
  /** Awaited before each answer. */
  hold: Promise<void> | null = null;
  private server: Server | null = null;
  url = "";

  async start(): Promise<void> {
    const server = createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => {
        const answer = async () => {
          if (req.method === "POST") {
            this.forms.push({
              headers: req.headers,
              parts: parseForm(req.headers["content-type"] ?? "", Buffer.concat(chunks)),
            });
          }
          if (this.hold !== null) await this.hold;
          // A preflight means the request carried a header it should not have: refuse it, as the bucket would.
          res.writeHead(req.method === "POST" ? (this.statuses.shift() ?? 204) : 403, {
            "Access-Control-Allow-Origin": "*",
          });
          res.end();
        };
        void answer();
      });
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    this.server = server;
    this.url = `http://127.0.0.1:${(server.address() as AddressInfo).port}/bucket`;
  }

  async stop(): Promise<void> {
    const server = this.server;
    if (server === null) return;
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

/* ------------------------------------------------- on-screen keyboard -- */

/**
 * What an on-screen keyboard does on iOS and on Chrome for Android: the
 * *visual* viewport shrinks to `height` and the layout viewport stays put.
 * `null` puts the keyboard away.
 */
export async function setVisualViewportHeight(page: Page, height: number | null): Promise<void> {
  await page.evaluate((h) => {
    const vv = window.visualViewport;
    if (vv === null) throw new Error("no visualViewport");
    // Shadows the prototype getter; deleting it brings the real value back.
    if (h === null) Reflect.deleteProperty(vv, "height");
    else Object.defineProperty(vv, "height", { configurable: true, get: () => h });
    vv.dispatchEvent(new Event("resize"));
  }, height);
}

/* ------------------------------------------------------------- test -- */

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

interface Fixtures {
  /** Requests that tried to leave localhost, or hit `/api/` without a stub. */
  blocked: string[];
  agent: AgentStub;
  bucket: UploadBucket;
}

export const test = base.extend<Fixtures>({
  blocked: [
    async ({ context }, use) => {
      const blocked: string[] = [];
      await context.route("**/*", async (route) => {
        const url = new URL(route.request().url());
        if (!LOCAL_HOSTS.has(url.hostname)) {
          blocked.push(`${route.request().method()} ${url.href}`);
          await route.abort("blockedbyclient");
          return;
        }
        // Fixture mode makes no API calls of its own; the agent turn is stubbed per page.
        if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/family/")) {
          blocked.push(`${route.request().method()} ${url.pathname} (unstubbed API call)`);
          await route.fulfill({ status: 599, body: "" });
          return;
        }
        await route.continue();
      });
      await use(blocked);
      expect(blocked, "requests that left localhost or reached an unstubbed API").toEqual([]);
    },
    { auto: true },
  ],
  page: async ({ page }, use) => {
    await page.clock.setFixedTime(FIXED_NOW);
    await use(page);
  },
  // Playwright reads the fixtures it needs from this pattern: none.
  bucket: async ({}, use) => {
    const bucket = new UploadBucket();
    await bucket.start();
    await use(bucket);
    await bucket.stop();
  },
  agent: async ({ page }, use) => {
    const stub = new AgentStub();
    await stub.install(page);
    await use(stub);
    expect(stub.unscripted, "agent turns the test did not script").toBe(0);
  },
});

export { expect };

/* ---------------------------------------------------------- overflow -- */

/**
 * Everything that is cut off or scrolls sideways, as a list of descriptions.
 *
 *  - the document is wider than the viewport;
 *  - any element below the page shell whose `overflow-x` is not `visible`
 *    has content wider than itself (it scrolls sideways, or silently clips);
 *  - any element sticks out past the left or right edge of the viewport and
 *    nothing below the page shell clips it (the shell or the screen edge would).
 *
 * Exempt: the listed horizontal scrollers (and their contents), text that
 * truncates visibly with `text-overflow: ellipsis`, form controls, and
 * visually-hidden (1px) elements.
 */
export async function horizontalOverflow(page: Page, scrollers: readonly string[] = [".ph-chips"]): Promise<string[]> {
  return page.evaluate((allowed) => {
    const vw = window.innerWidth;
    const problems: string[] = [];
    const doc = document.documentElement;
    if (doc.scrollWidth > vw) problems.push(`documentElement.scrollWidth ${doc.scrollWidth} > innerWidth ${vw}`);

    const shell = new Set<Element | null>([
      doc,
      document.body,
      document.getElementById("root"),
      document.querySelector(".phone"),
      document.querySelector(".shell"),
    ]);
    const scroller = allowed.join(", ");
    const name = (el: Element) => {
      const cls = typeof el.className === "string" && el.className.length > 0 ? `.${el.className.trim().split(/\s+/).join(".")}` : "";
      const text = (el.textContent ?? "").trim().slice(0, 30);
      return `<${el.tagName.toLowerCase()}${cls}> "${text}"`;
    };
    const exempt = (el: Element, r: DOMRect) =>
      r.width <= 1 ||
      el.matches("input, textarea, select") ||
      (scroller.length > 0 && el.closest(scroller) !== null);

    for (const el of Array.from(document.body.querySelectorAll("*"))) {
      if (el.getClientRects().length === 0) continue;
      const style = getComputedStyle(el);
      if (style.visibility === "hidden") continue;
      const r = el.getBoundingClientRect();
      if ((r.width === 0 && r.height === 0) || exempt(el, r)) continue;

      if (
        !shell.has(el) &&
        style.overflowX !== "visible" &&
        style.textOverflow !== "ellipsis" &&
        el.scrollWidth > el.clientWidth + 1
      ) {
        problems.push(`${name(el)} content is wider than the box (${el.scrollWidth} > ${el.clientWidth}, overflow-x ${style.overflowX})`);
      }

      if (r.right <= vw + 1 && r.left >= -1) continue;
      let clipped = false;
      for (let a = el.parentElement; a !== null && !shell.has(a); a = a.parentElement) {
        if (getComputedStyle(a).overflowX !== "visible") {
          clipped = true; // reported above as that ancestor's overflow
          break;
        }
      }
      if (!clipped) problems.push(`${name(el)} spans x ${Math.round(r.left)}..${Math.round(r.right)} of ${vw}`);
    }
    return problems;
  }, scrollers);
}

/* ------------------------------------------------------------ geometry -- */

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

export async function box(locator: Locator): Promise<Box> {
  const b = await locator.boundingBox();
  if (b === null) throw new Error(`no bounding box for ${locator.toString()}`);
  return b;
}

export function overlaps(a: Box, b: Box): boolean {
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

export async function viewportSize(page: Page): Promise<{ width: number; height: number }> {
  return page.evaluate(() => ({ width: window.innerWidth, height: window.innerHeight }));
}

/* ------------------------------------------------- fake recogniser -- */

export interface FakeSpeechControl {
  startCalls: number;
  stopCalls: number;
  abortCalls: number;
  /** Fire a result on the newest recogniser. */
  say: (text: string, isFinal: boolean) => void;
  /** Fire `end` on the newest recogniser. */
  end: () => void;
}

declare global {
  interface Window {
    __fakeSpeech?: FakeSpeechControl;
  }
}

/**
 * Replaces BOTH `SpeechRecognition` and `webkitSpeechRecognition` (headless
 * Chromium ships a native unprefixed one) with a scriptable fake, or removes
 * both when `absent`. Install before the first navigation.
 */
export async function installFakeSpeech(page: Page, options: { absent?: boolean } = {}): Promise<void> {
  await page.addInitScript((absent: boolean) => {
    const names = ["SpeechRecognition", "webkitSpeechRecognition"] as const;
    const target = window as unknown as Record<string, unknown>;
    if (absent) {
      for (const n of names) {
        delete target[n];
        if (target[n] !== undefined) Object.defineProperty(window, n, { value: undefined, configurable: true, writable: true });
      }
      return;
    }

    type Handler = ((event: Event) => void) | null;
    const instances: FakeRecognition[] = [];
    const control = {
      startCalls: 0,
      stopCalls: 0,
      abortCalls: 0,
      say(text: string, isFinal: boolean) {
        instances[instances.length - 1]?.emitResult(text, isFinal);
      },
      end() {
        instances[instances.length - 1]?.emitEnd();
      },
    };

    class FakeRecognition {
      continuous = false;
      interimResults = false;
      lang = "";
      maxAlternatives = 1;
      onstart: Handler = null;
      onaudiostart: Handler = null;
      onresult: Handler = null;
      onnomatch: Handler = null;
      onerror: Handler = null;
      onend: Handler = null;
      private ended = false;

      constructor() {
        instances.push(this);
      }

      start() {
        control.startCalls += 1;
        window.setTimeout(() => {
          this.onstart?.(new Event("start"));
          this.onaudiostart?.(new Event("audiostart"));
        }, 0);
      }

      // Like a real engine: stop/abort are followed by `end`.
      stop() {
        control.stopCalls += 1;
        window.setTimeout(() => this.emitEnd(), 0);
      }

      abort() {
        control.abortCalls += 1;
        window.setTimeout(() => this.emitEnd(), 0);
      }

      addEventListener() {}
      removeEventListener() {}

      emitResult(text: string, isFinal: boolean) {
        const result = Object.assign([{ transcript: text, confidence: 0.9 }], { isFinal });
        this.onresult?.(Object.assign(new Event("result"), { resultIndex: 0, results: [result] }));
      }

      emitEnd() {
        if (this.ended) return;
        this.ended = true;
        this.onend?.(new Event("end"));
      }
    }

    for (const n of names) {
      Object.defineProperty(window, n, { value: FakeRecognition, configurable: true, writable: true });
    }
    Object.defineProperty(window, "__fakeSpeech", { value: control, configurable: true });
  }, options.absent ?? false);
}

/* ----------------------------------------------------------- meals -- */

/** `MealOut` in `docs/MEALS-CONTRACT.md`. */
export interface MealRecord {
  date: string;
  title: string;
  kind: "fresh" | "leftover";
  servings: number | null;
  eaters: number | null;
  leftoverPortions: number | null;
  leftoverFrom: string | null;
  note: string | null;
}

export function mealRecord(date: string, title: string, rest: Partial<MealRecord> = {}): MealRecord {
  const meal = { kind: "fresh", servings: null, eaters: null, leftoverFrom: null, note: null, ...rest } as const;
  const { servings, eaters } = meal;
  const leftoverPortions = servings === null || eaters === null ? null : Math.max(servings - eaters, 0);
  return { date, title, ...meal, leftoverPortions };
}

/**
 * The family realm's `/api/meals` routes, holding a plan the way the contract
 * says the server does. Install it after `ApiMode`: the later route wins.
 */
export class MealsStub {
  readonly meals = new Map<string, MealRecord>();
  readonly requests: { method: string; path: string; query: string; member: string | undefined; body: unknown }[] = [];
  /** Answers every read with a 500. */
  down = false;
  /** Statuses for the next writes instead of doing them. */
  readonly refusals: number[] = [];

  constructor(...meals: MealRecord[]) {
    for (const meal of meals) this.meals.set(meal.date, meal);
  }

  /** Everything but the reads, as `METHOD path`. */
  get writes(): { call: string; body: unknown }[] {
    return this.requests.filter((r) => r.method !== "GET").map((r) => ({ call: `${r.method} ${r.path}`, body: r.body }));
  }

  async install(page: Page): Promise<this> {
    await page.route(/\/family\/api\/meals(?:[/?]|$)/, (route) => this.handle(route));
    return this;
  }

  private async handle(route: Route): Promise<void> {
    const request = route.request();
    const url = new URL(request.url());
    const method = request.method();
    const body = request.postDataJSON() as Partial<MealRecord> | null;
    this.requests.push({
      method,
      path: url.pathname,
      query: url.search,
      member: request.headers()["x-airhead-member"],
      body,
    });
    const refuse = (status: number) =>
      route.fulfill({ status, json: { error: { code: "refused", message: "server wording" } } });

    if (method === "GET") {
      if (this.down) return refuse(500);
      const start = url.searchParams.get("start") ?? "";
      const end = url.searchParams.get("end") ?? "";
      const meals = [...this.meals.values()].filter((m) => m.date >= start && m.date <= end);
      return route.fulfill({ json: { meals: meals.sort((a, b) => a.date.localeCompare(b.date)) } });
    }
    const refusal = this.refusals.shift();
    if (refusal !== undefined) return refuse(refusal);
    if (method === "POST" && body !== null) {
      const { date = "", title = "", ...rest } = body;
      const meal = mealRecord(date, title, rest);
      this.meals.set(date, meal);
      return route.fulfill({ json: meal });
    }
    const date = url.pathname.split("/").pop() ?? "";
    const old = this.meals.get(date);
    if (old === undefined) return refuse(404);
    if (method === "DELETE") {
      this.meals.delete(date);
      return route.fulfill({ status: 204, body: "" });
    }
    const { title, ...rest } = { ...old, ...body };
    const meal = mealRecord(date, title, rest);
    this.meals.set(date, meal);
    return route.fulfill({ json: meal });
  }
}

/**
 * Signed in, both shells read the dinner plan as soon as they open. A test that
 * is not about meals gets an empty plan. Nothing is answered on the public
 * demo, so a meal request there still trips the `blocked` guard.
 */
const installApiMode = ApiMode.prototype.install;
ApiMode.prototype.install = async function install(page, realm, baseURL) {
  await installApiMode.call(this, page, realm, baseURL);
  if (realm === "family") await new MealsStub().install(page);
};
