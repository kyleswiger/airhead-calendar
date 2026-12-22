import { useEffect, useSyncExternalStore } from "react";

import {
  ApiError,
  applyImport,
  createImport,
  discardImport,
  fetchImport,
  fetchImportConfig,
  listImports,
  SignedOutError,
  startImport,
  undoImport,
  uploadImportFile,
} from "../api";
import type { CalendarImport, CreatedImport, ImportConfig, ImportStatus } from "../types";
import { events, requestErrorText } from "./importFormat";

/**
 * Every calendar import this page knows about, for the life of the page.
 *
 * It lives outside React because an import outlasts what is on screen: handing
 * the phone to someone else remounts the whole app, and an upload or a batch of
 * events that has started must still finish, as the person who started it.
 *
 * The server's row is the truth about an import. What is kept beside it is only
 * what this phone is doing to it right now and how that last went.
 */

/** One page takes under a minute, so ask often at first; two school years take several. */
const POLL_MS = 2_500;
const SLOW_POLL_MS = 10_000;
const SLOW_AFTER_MS = 2 * 60_000;
/**
 * The server gives up on a job after 16 minutes and says so. This is a little
 * longer, because that answer should come from there.
 */
const GIVE_UP_MS = 16 * 60_000 + 20_000;
const RECENT = 5;
/** How long after the last change an import on the calendar is still offered for undo. */
const UNDO_DAYS = 7;
const DAY_MS = 86_400_000;

export type ImportActivity =
  | { kind: "uploading"; done: number; total: number }
  | { kind: "adding"; done: number; total: number }
  | { kind: "removing"; done: number; total: number }
  | { kind: "discarding" };

export interface ImportItem {
  /** Names the import on this page: from the first tap, before the server has given it an id. */
  readonly key: string;
  readonly importId: string | null;
  /** Null until the server has answered about it once. */
  readonly job: CalendarImport | null;
  readonly activity: ImportActivity | null;
  /** Why the last thing asked of it did not work, in plain words. */
  readonly problem: string | null;
  /** The files never all arrived. */
  readonly unsent: boolean;
  /** ...but they are still here, and `resend` picks up where it stopped. */
  readonly canResend: boolean;
  /** It has been reading for longer than a short calendar takes. */
  readonly slow: boolean;
  /** Nothing new for so long that asking again is up to the person. */
  readonly stalled: boolean;
  /**
   * An add ended without a clear answer, so the calendar may hold events nobody
   * here knows about. These are the drafts it was sent: sending them again is
   * safe (the server never adds one twice), and so is undo when there is nothing.
   */
  readonly unsure: readonly string[] | null;
  /** Set when the last thing done to it was a finished undo: how many events that removed. */
  readonly undone: number | null;
}

interface ImportsState {
  readonly config: ImportConfig | null;
  readonly items: ReadonlyMap<string, ImportItem>;
}

const EMPTY: ImportsState = { config: null, items: new Map() };

let state: ImportsState = EMPTY;
/** Bumped on sign-out: whatever is still running then belongs to nobody. */
let era = 0;
let seq = 0;
const listeners = new Set<() => void>();
const writeListeners = new Set<() => void>();

/** What an unfinished upload still needs. Never rendered, dropped once the job starts. */
interface Outbox {
  files: readonly File[];
  note: string;
  member: string;
  created: CreatedImport | null;
  uploaded: number;
}
const outboxes = new Map<string, Outbox>();
/** The person's ticks, kept while the review is closed. */
const selections = new Map<string, ReadonlySet<string>>();
/** When this page began asking about an import, or was last told to check again. */
const askingSince = new Map<string, number>();

function publish(next: ImportsState): void {
  state = next;
  for (const listener of listeners) listener();
}

function put(item: ImportItem): void {
  const items = new Map(state.items);
  items.set(item.key, item);
  publish({ ...state, items });
}

function patch(key: string, change: Partial<ImportItem>): void {
  const item = state.items.get(key);
  if (item !== undefined) put({ ...item, ...change });
}

function newItem(key: string, importId: string | null, job: CalendarImport | null): ImportItem {
  return {
    key,
    importId,
    job,
    activity: null,
    problem: null,
    unsent: false,
    canResend: false,
    slow: false,
    stalled: false,
    unsure: null,
    undone: null,
  };
}

/** Takes the server's row. Every answer but the list's carries the drafts. */
function takeJob(key: string, job: CalendarImport, change: Partial<ImportItem> = {}): void {
  patch(key, { importId: job.importId, job, ...change });
}

/** Signing out: nothing of this family stays behind for whoever is next. */
export function forgetImports(): void {
  era += 1;
  outboxes.clear();
  selections.clear();
  askingSince.clear();
  publish(EMPTY);
}

/** Runs a piece of work and reports its failure on the item, unless it has been forgotten meanwhile. */
async function attempt(key: string, work: () => Promise<void>, explain: (err: unknown) => string): Promise<boolean> {
  const started = era;
  try {
    await work();
    return started === era;
  } catch (err) {
    if (err instanceof SignedOutError) forgetImports();
    if (started === era) patch(key, { activity: null, problem: explain(err) });
    return false;
  }
}

/* ------------------------------------------------------------ reading -- */

let watching = false;
let timer: number | undefined;
let polling = false;

/** Being read by the server, so worth asking about. */
export function isReading(item: ImportItem): boolean {
  if (item.unsent || item.activity !== null) return false;
  if (item.job === null) return item.importId !== null;
  return item.job.status === "awaiting_upload" || item.job.status === "queued" || item.job.status === "reading";
}

function due(): ImportItem[] {
  return [...state.items.values()].filter((item) => isReading(item) && !item.stalled);
}

/** By the clock, so time spent out of sight counts: the server was reading then too. */
function askedFor(key: string): number {
  const now = Date.now();
  const since = askingSince.get(key) ?? now;
  askingSince.set(key, since);
  return now - since;
}

async function pollOne({ key, importId, slow }: ImportItem): Promise<void> {
  if (importId === null) return;
  const started = era;
  const asked = askedFor(key);
  let change: Partial<ImportItem>;
  try {
    const job = await fetchImport(importId);
    if (started !== era) return;
    change = { problem: null };
    takeJob(key, job);
  } catch (err) {
    if (err instanceof SignedOutError) forgetImports();
    if (started !== era) return;
    // Gone, or not ours to see: asking again will not change that.
    const final = err instanceof ApiError && (err.status === 403 || err.status === 404);
    change = {
      problem: final ? "This import can’t be found any more." : "Can’t reach the calendar right now. Still trying.",
      stalled: final,
    };
  }
  if (asked >= SLOW_AFTER_MS && !slow) change = { ...change, slow: true };
  if (asked >= GIVE_UP_MS) change = { ...change, stalled: true };
  patch(key, change);
}

function schedule(): void {
  if (timer !== undefined || !watching || document.hidden) return;
  const waits = due().map(({ key }) => (askedFor(key) < SLOW_AFTER_MS ? POLL_MS : SLOW_POLL_MS));
  if (waits.length > 0) timer = window.setTimeout(() => void poll(), Math.min(...waits));
}

async function poll(): Promise<void> {
  window.clearTimeout(timer);
  timer = undefined;
  if (polling || !watching || document.hidden) return;
  polling = true;
  try {
    await Promise.all(due().map(pollOne));
  } finally {
    polling = false;
  }
  schedule();
}

/** Follow an import something else started (the agent, or an earlier visit). */
export function trackImport(importId: string): void {
  if (findImport(state.items, importId) !== undefined) return;
  put(newItem(importId, importId, null));
  void poll();
}

/** Ask once more about an import that went quiet, and keep asking. */
export function checkAgain(key: string): void {
  askingSince.delete(key);
  patch(key, { stalled: false, problem: null });
  void poll();
}

/** By the page's key or the server's id: an agent's reply only knows the latter. */
export function findImport(items: ReadonlyMap<string, ImportItem>, ref: string): ImportItem | undefined {
  const direct = items.get(ref);
  if (direct !== undefined) return direct;
  for (const item of items.values()) if (item.importId === ref) return item;
  return undefined;
}

/**
 * The import most recently put on the calendar, for a week after: long enough
 * to notice that it was wrong, wherever the conversation it came from has gone.
 */
export function lastApplied(items: ReadonlyMap<string, ImportItem>): ImportItem | undefined {
  let latest: ImportItem | undefined;
  for (const item of items.values()) {
    if (item.job?.status !== "applied") continue;
    if (latest?.job == null || item.job.updatedAt > latest.job.updatedAt) latest = item;
  }
  const age = Date.now() - Date.parse(latest?.job?.updatedAt ?? "");
  return age <= UNDO_DAYS * DAY_MS ? latest : undefined;
}

async function loadConfig(): Promise<void> {
  const started = era;
  try {
    const config = await fetchImportConfig();
    if (started === era) publish({ ...state, config });
  } catch {
    // Not known to be set up, so not offered. Asked again when the app is next opened.
  }
}

/** Waiting for a review, about to be, or possibly regretted. The rest is history. */
const WORTH_SHOWING: ReadonlySet<ImportStatus> = new Set(["ready", "queued", "reading", "applied"]);

/** Imports from an earlier visit that may still need something from a person. */
async function loadRecent(): Promise<void> {
  const started = era;
  let jobs: CalendarImport[];
  try {
    jobs = await listImports(RECENT);
  } catch {
    return; // Only what is offered from an earlier visit depends on it.
  }
  if (started !== era) return;
  const items = new Map(state.items);
  for (const job of jobs) {
    const known = findImport(items, job.importId);
    if (known !== undefined) {
      // Changed on another phone meanwhile, and the drafts here are out of date with it.
      // `updatedAt`, because this answer may be older than something just done here.
      const idle = known.activity === null && !known.unsent;
      if (idle && known.job !== null && job.updatedAt > known.job.updatedAt) {
        // Still `ready` settles nothing about an unclear add; any other status does.
        const settled = known.unsure !== null && job.status !== "ready";
        items.set(known.key, { ...known, job, undone: null, ...(settled ? { unsure: null, problem: null } : {}) });
      }
      continue;
    }
    if (!WORTH_SHOWING.has(job.status)) continue;
    items.set(job.importId, newItem(job.importId, job.importId, job));
  }
  publish({ ...state, items });
  schedule();
}

async function refresh(): Promise<void> {
  if (document.hidden) return;
  void poll();
  await loadConfig();
  if (state.config?.enabled === true) await loadRecent();
}

/* ------------------------------------------------------------ sending -- */

/** The server's last word: sending the same thing again would get the same answer. */
function isRefusal(err: unknown): boolean {
  if (!(err instanceof ApiError) || err.code === "upload_rejected" || err.code === "upload_missing") return false;
  if (err.status === 429) return err.code !== "http_error"; // The daily cap, not a busy moment.
  return err.status === 403 || err.status === 422;
}

/** Nothing will ever be uploaded to it now. Best effort: the server forgets its files within a day anyway. */
function cleanUp(created: CreatedImport, member: string): void {
  discardImport(created.import.importId, member).catch(() => undefined);
}

async function deliver(key: string, outbox: Outbox): Promise<void> {
  const started = era;
  const { files, note, member } = outbox;
  const total = files.length;
  const uploading = () => patch(key, { activity: { kind: "uploading", done: outbox.uploaded, total }, problem: null, unsent: false });
  uploading();
  let refused = false;
  const sent = await attempt(
    key,
    async () => {
      if (outbox.created === null) {
        outbox.uploaded = 0;
        const created = await createImport(
          {
            ...(note.length > 0 ? { note } : {}),
            files: files.map((file) => ({ name: file.name, contentType: file.type, size: file.size })),
          },
          member,
        );
        if (started !== era) return;
        outbox.created = created;
        takeJob(key, created.import);
      }
      const { import: job, uploads } = outbox.created;
      while (outbox.uploaded < total) {
        // `fileId` is the file's place in the list that was declared.
        const index = outbox.uploaded;
        const upload = uploads.find((u) => u.fileId === index);
        const file = files[index];
        if (upload === undefined || file === undefined) throw new Error("no upload form for a declared file");
        try {
          await uploadImportFile(upload, file);
        } catch (err) {
          // The form was refused, most likely because it expired: a retry needs a new one.
          if (err instanceof ApiError && err.code === "upload_rejected") {
            cleanUp(outbox.created, member);
            outbox.created = null;
          }
          throw err;
        }
        if (started !== era) return;
        outbox.uploaded += 1;
        uploading();
      }
      let next: CalendarImport;
      try {
        next = await startImport(job.importId, member);
      } catch (err) {
        if (err instanceof ApiError && err.status === 422) {
          // A file is missing from the bucket. The same forms still take it.
          outbox.uploaded = 0;
          throw new ApiError(err.message, "upload_missing", err.status);
        }
        // Already started: an earlier attempt got through and only its answer was lost.
        if (!(err instanceof ApiError && err.status === 409)) throw err;
        next = await fetchImport(job.importId);
      }
      takeJob(key, next, { activity: null });
    },
    (err) => {
      refused = isRefusal(err);
      return requestErrorText(err);
    },
  );
  if (started !== era) return;
  if (sent || refused) outboxes.delete(key);
  if (sent) schedule();
  else patch(key, { unsent: true, canResend: !refused });
}

/** Uploads the files and starts reading them, as `member`. Returns the key to show it by. */
export function sendFiles(files: readonly File[], note: string, member: string): string {
  seq += 1;
  const key = `local${seq}`;
  const outbox: Outbox = { files, note: note.trim(), member, created: null, uploaded: 0 };
  outboxes.set(key, outbox);
  put(newItem(key, null, null));
  void deliver(key, outbox);
  return key;
}

export function resend(key: string): void {
  const outbox = outboxes.get(key);
  if (outbox !== undefined && state.items.get(key)?.unsent === true) void deliver(key, outbox);
}

/** The person would rather not try again. */
export function giveUp(key: string): void {
  const outbox = outboxes.get(key);
  if (outbox === undefined || state.items.get(key)?.unsent !== true) return;
  outboxes.delete(key);
  if (outbox.created !== null) cleanUp(outbox.created, outbox.member);
  patch(key, { canResend: false, problem: "Cancelled. Nothing was added." });
}

/* ---------------------------------------------------------- reviewing -- */

/** What is ticked when the review opens: the person's own ticks if they have been here before. */
export function initialSelection(item: ImportItem): ReadonlySet<string> {
  const kept = selections.get(item.key);
  if (kept !== undefined) return kept;
  // Some of it is on the calendar already, so what was left out was left out on purpose.
  if (item.job?.status === "applied") return new Set();
  return new Set((item.job?.drafts ?? []).filter((d) => d.selectedByDefault).map((d) => d.draftId));
}

export function rememberSelection(key: string, selection: ReadonlySet<string>): void {
  selections.set(key, selection);
}

/** Opening the review: how the last attempt went is old news, unless it is still open. */
export function settle(key: string): void {
  if (state.items.get(key)?.unsure === null) patch(key, { problem: null });
}

/** The list route leaves drafts out; the review cannot open without them. */
export async function loadDrafts(key: string): Promise<void> {
  const item = state.items.get(key);
  if (item === undefined || item.importId === null) return;
  const { importId } = item;
  const started = era;
  patch(key, { problem: null });
  await attempt(
    key,
    async () => {
      const job = await fetchImport(importId);
      if (started === era) takeJob(key, job);
    },
    (err) => `The list didn’t load. ${requestErrorText(err)}`,
  );
}

/** Someone else got there first: show what is true now. */
async function resync(key: string, importId: string, err: unknown): Promise<void> {
  if (!(err instanceof ApiError && err.status === 409)) return;
  const started = era;
  try {
    const job = await fetchImport(importId);
    if (started === era) takeJob(key, job);
  } catch {
    // The conflict is already explained; the row stays as it was.
  }
}

function changed(): void {
  for (const listener of writeListeners) listener();
}

/** The server said no, so it did nothing. Anything else may have happened before the answer went missing. */
function isDefinite(err: unknown): boolean {
  return err instanceof ApiError && err.status >= 400 && err.status < 500;
}

/** Adds the drafts to the calendar as `member`. True when all of them are there. */
export async function addDrafts(key: string, draftIds: readonly string[], member: string): Promise<boolean> {
  const item = state.items.get(key);
  if (item === undefined || item.importId === null || item.activity !== null || draftIds.length === 0) return false;
  const { importId } = item;
  const total = draftIds.length;
  const started = era;
  let done = 0;
  patch(key, { activity: { kind: "adding", done, total }, problem: null, undone: null });
  let unsure = item.unsure !== null;
  const ok = await attempt(
    key,
    async () => {
      try {
        await applyImport(importId, draftIds, member, (result, batch) => {
          if (started !== era) return;
          done += batch.length;
          takeJob(key, result.import, { activity: { kind: "adding", done, total } });
        });
      } catch (err) {
        await resync(key, importId, err);
        throw err;
      }
      patch(key, { activity: null, unsure: null });
    },
    (err) => {
      unsure ||= !isDefinite(err);
      const reason = requestErrorText(err);
      if (done > 0) return `${unsure ? "At least " : ""}${done} of ${total} were added, then it stopped. ${reason}`;
      return `${unsure ? "Some events may have been added." : "Nothing was added."} ${reason}`;
    },
  );
  if (started !== era) return false;
  changed();
  if (ok || !unsure) return ok;
  const left = notAddedYet(key, draftIds);
  if (left.length === 0) {
    // A conflict brought the current state along, and everything is there after all.
    patch(key, { unsure: null, problem: null });
    return true;
  }
  patch(key, { unsure: left });
  return false;
}

function notAddedYet(key: string, draftIds: readonly string[]): string[] {
  const drafts = state.items.get(key)?.job?.drafts ?? [];
  const there = new Set(drafts.filter((d) => d.eventId !== undefined).map((d) => d.draftId));
  return draftIds.filter((id) => !there.has(id));
}

/** After an unclear end: the same drafts again, less the ones known to be there by now. */
export function addAgain(key: string, member: string): void {
  const item = state.items.get(key);
  if (item === undefined || item.unsure === null) return;
  const left = notAddedYet(key, item.unsure);
  if (left.length === 0) patch(key, { unsure: null, problem: null });
  else void addDrafts(key, left, member);
}

/** Takes everything the import added off the calendar again, as `member`. */
export async function removeAdded(key: string, member: string): Promise<void> {
  const item = state.items.get(key);
  if (item === undefined || item.importId === null || item.activity !== null) return;
  const { importId } = item;
  const total = item.job?.counts.applied ?? 0;
  const started = era;
  let done = 0;
  patch(key, { activity: { kind: "removing", done, total }, problem: null });
  await attempt(
    key,
    async () => {
      try {
        await undoImport(importId, member, (result) => {
          if (started !== era) return;
          done += result.removed;
          const finished = result.remaining === 0;
          takeJob(key, result.import, {
            activity: finished ? null : { kind: "removing", done, total: done + result.remaining },
            ...(finished ? { unsure: null, undone: done } : {}),
          });
        });
      } catch (err) {
        await resync(key, importId, err);
        throw err;
      }
    },
    (err) =>
      done === 0
        ? `Nothing was removed. ${requestErrorText(err)}`
        : `${events(done)} removed, then it stopped. ${requestErrorText(err)}`,
  );
  if (started === era) changed();
}

/** True when it is gone. */
export async function discard(key: string, member: string): Promise<boolean> {
  const item = state.items.get(key);
  if (item === undefined || item.importId === null || item.activity !== null) return false;
  const { importId } = item;
  const started = era;
  patch(key, { activity: { kind: "discarding" }, problem: null });
  return attempt(
    key,
    async () => {
      try {
        const job = await discardImport(importId, member);
        if (started === era) takeJob(key, job, { activity: null });
      } catch (err) {
        await resync(key, importId, err);
        throw err;
      }
    },
    (err) => `It wasn’t discarded. ${requestErrorText(err)}`,
  );
}

/* -------------------------------------------------------------- React -- */

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/**
 * The phone shell's view of all imports. While it is mounted (and `allowed`)
 * the unfinished ones are polled; `onWrite` runs after events were added or
 * removed, so the agenda can be fetched again.
 */
export function useImports(allowed: boolean, onWrite: () => void): ImportsState {
  const current = useSyncExternalStore(subscribe, () => state);

  useEffect(() => {
    if (!allowed) {
      // A family session that ended without a sign-out tap ends up here too.
      forgetImports();
      return;
    }
    watching = true;
    const onVisible = () => {
      if (document.hidden) {
        window.clearTimeout(timer);
        timer = undefined;
      } else {
        void refresh();
      }
    };
    document.addEventListener("visibilitychange", onVisible);
    void refresh();
    return () => {
      watching = false;
      window.clearTimeout(timer);
      timer = undefined;
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [allowed]);

  useEffect(() => {
    writeListeners.add(onWrite);
    return () => {
      writeListeners.delete(onWrite);
    };
  }, [onWrite]);

  return allowed ? current : EMPTY;
}
