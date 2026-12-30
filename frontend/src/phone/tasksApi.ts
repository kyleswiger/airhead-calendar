/**
 * Personal task lists over the wire (`docs/TASKS-CONTRACT.md` § HTTP).
 *
 * The server decides who may see a list. Nothing here or above it filters:
 * what came back is what the acting person may open. In fixture mode
 * `tasksFixture.ts` plays the server, and `actorId` is for it alone; the real
 * API reads the acting person from the header `api.ts` puts on every request.
 */

import { ApiError, deleteRequest, postJson, request, sendJson, usingFixture } from "../api";
import { isRecord } from "../lib/parse";
import {
  fixtureAddItem,
  fixtureCreateList,
  fixtureDeleteItem,
  fixtureDeleteList,
  fixtureLists,
  fixturePatchItem,
  fixturePatchList,
} from "./tasksFixture";

export type TaskPeriod = "morning" | "evening" | "anytime";

export interface TaskItem {
  itemId: string;
  title: string;
  /** Ticked today. The server works it out on every read; nothing here resets it. */
  done: boolean;
}

export interface TaskList {
  listId: string;
  ownerMemberId: string;
  name: string;
  period: TaskPeriod;
  adultsCanSee: boolean;
  canChangeSharing: boolean;
  items: readonly TaskItem[];
}

export interface CreateTaskListBody {
  name: string;
  period: TaskPeriod;
  ownerMemberId?: string;
  adultsCanSee?: boolean;
}

export type TaskListPatch = Partial<Pick<TaskList, "name" | "period" | "adultsCanSee">>;

export interface TaskItemPatch {
  title?: string;
  done?: boolean;
  /** 0-based. */
  position?: number;
}

export const LIST_NAME_MAX = 60;
export const ITEM_TITLE_MAX = 120;

/* ------------------------------------------------------------- parse -- */

function parsePeriod(value: unknown): TaskPeriod {
  return value === "morning" || value === "evening" ? value : "anytime";
}

function parseItem(raw: unknown): TaskItem | null {
  if (!isRecord(raw)) return null;
  const { itemId, title, done } = raw;
  if (typeof itemId !== "string" || typeof title !== "string") return null;
  return { itemId, title, done: done === true };
}

function parseList(raw: unknown): TaskList | null {
  if (!isRecord(raw)) return null;
  const { listId, ownerMemberId, name, items } = raw;
  if (typeof listId !== "string" || typeof ownerMemberId !== "string" || typeof name !== "string") return null;
  return {
    listId,
    ownerMemberId,
    name,
    period: parsePeriod(raw["period"]),
    adultsCanSee: raw["adultsCanSee"] === true,
    canChangeSharing: raw["canChangeSharing"] === true,
    items: Array.isArray(items) ? items.map(parseItem).filter((i): i is TaskItem => i !== null) : [],
  };
}

function oneList(raw: unknown): TaskList {
  const list = parseList(raw);
  if (list === null) throw new ApiError("Unexpected answer", "bad_response", 200);
  return list;
}

/* ------------------------------------------------------------- calls -- */

const TASKS = "/api/tasks";

function listPath(listId: string): string {
  return `${TASKS}/${encodeURIComponent(listId)}`;
}

function itemPath(listId: string, itemId: string): string {
  return `${listPath(listId)}/items/${encodeURIComponent(itemId)}`;
}

/** The API answers within 30 s or not at all; a dead connection may never say so. */
const TIMEOUT_MS = 35_000;

async function withDeadline<T>(run: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    return await run(controller.signal);
  } finally {
    window.clearTimeout(timer);
  }
}

export async function fetchTaskLists(actorId: string): Promise<TaskList[]> {
  if (usingFixture) return fixtureLists(actorId);
  const body = await withDeadline((signal) => request(TASKS, signal));
  const raw = isRecord(body) ? body["lists"] : undefined;
  if (!Array.isArray(raw)) throw new ApiError("Unexpected answer", "bad_response", 200);
  return raw.map(parseList).filter((l): l is TaskList => l !== null);
}

export async function createTaskList(actorId: string, body: CreateTaskListBody): Promise<TaskList> {
  if (usingFixture) return fixtureCreateList(actorId, body);
  return oneList(await withDeadline((signal) => postJson(TASKS, body, signal)));
}

export async function patchTaskList(actorId: string, listId: string, patch: TaskListPatch): Promise<TaskList> {
  if (usingFixture) return fixturePatchList(actorId, listId, patch);
  return oneList(await withDeadline((signal) => sendJson("PATCH", listPath(listId), patch, signal)));
}

export async function deleteTaskList(actorId: string, listId: string): Promise<void> {
  if (usingFixture) return fixtureDeleteList(actorId, listId);
  await withDeadline((signal) => deleteRequest(listPath(listId), signal));
}

export async function addTaskItem(actorId: string, listId: string, title: string): Promise<TaskList> {
  if (usingFixture) return fixtureAddItem(actorId, listId, title);
  return oneList(await withDeadline((signal) => postJson(`${listPath(listId)}/items`, { title }, signal)));
}

export async function patchTaskItem(
  actorId: string,
  listId: string,
  itemId: string,
  patch: TaskItemPatch,
): Promise<TaskList> {
  if (usingFixture) return fixturePatchItem(actorId, listId, itemId, patch);
  return oneList(await withDeadline((signal) => sendJson("PATCH", itemPath(listId, itemId), patch, signal)));
}

/** The API answers with the list, but `deleteRequest` does not read a body: the caller drops the item itself. */
export async function deleteTaskItem(actorId: string, listId: string, itemId: string): Promise<void> {
  if (usingFixture) return fixtureDeleteItem(actorId, listId, itemId);
  await withDeadline((signal) => deleteRequest(itemPath(listId, itemId), signal));
}
