/**
 * The fixture-mode stand-in for the task list API.
 *
 * This module *is* the fake server, so it applies the server's access rules
 * (`docs/TASKS-CONTRACT.md` § Rules): the screens above it show whatever they
 * are handed. Nothing persists; a reload resets the sample.
 */

import { ApiError } from "../api";
import agendaFixture from "../fixtures/agenda.sample.json";
import { todayIsoDate } from "../lib/format";
import { parseAgenda } from "../lib/parse";
import type { Member } from "../types";
import type { CreateTaskListBody, TaskItemPatch, TaskList, TaskListPatch, TaskPeriod } from "./tasksApi";

interface StoredItem {
  itemId: string;
  title: string;
  doneOn: string | null;
}

interface StoredList {
  listId: string;
  ownerMemberId: string;
  name: string;
  period: TaskPeriod;
  adultsCanSee: boolean;
  items: StoredItem[];
}

const MAX_LISTS = 10;
const MAX_ITEMS = 30;
const PERIOD_ORDER: Record<TaskPeriod, number> = { morning: 0, anytime: 1, evening: 2 };

const ROSTER: ReadonlyMap<string, Member> = new Map(
  parseAgenda(agendaFixture as unknown).members.map((m) => [m.memberId, m]),
);

let seq = 0;
function nextId(prefix: string): string {
  seq += 1;
  return `${prefix}_fx${seq}`;
}

function sample(
  ownerMemberId: string,
  name: string,
  period: TaskPeriod,
  adultsCanSee: boolean,
  titles: readonly string[],
  done = 0,
): StoredList {
  const today = todayIsoDate();
  return {
    listId: nextId("tl"),
    ownerMemberId,
    name,
    period,
    adultsCanSee,
    items: titles.map((title, i) => ({ itemId: nextId("ti"), title, doneOn: i < done ? today : null })),
  };
}

let store: StoredList[] = [
  sample("mem_riley", "Morning", "morning", true, ["Brush teeth", "Pack school bag", "Feed the cat"], 1),
  sample("mem_riley", "Bedtime", "evening", true, ["Shower", "Lay out clothes", "Read for 20 minutes"]),
  sample("mem_riley", "Secret club", "anytime", false, ["Draw the map"]),
  sample("mem_alex", "Before work", "morning", false, ["Water the plants", "Start the dishwasher"]),
  sample("mem_sam", "Evening reset", "evening", false, ["Lock the back door"]),
];

/* ------------------------------------------------------------- rules -- */

function isAdult(memberId: string): boolean {
  return ROSTER.get(memberId)?.role === "adult";
}

function mayOpen(actorId: string, list: StoredList): boolean {
  return list.ownerMemberId === actorId || (isAdult(actorId) && list.adultsCanSee);
}

/** An adult hides a child's list; only the child can share it again. */
function mayChangeSharing(actorId: string, list: StoredList): boolean {
  const own = list.ownerMemberId === actorId;
  return isAdult(list.ownerMemberId) ? own : isAdult(actorId) || (own && !list.adultsCanSee);
}

function open(actorId: string, listId: string): StoredList {
  const list = store.find((l) => l.listId === listId);
  if (list === undefined || !mayOpen(actorId, list)) throw new ApiError("No such list.", "not_found", 404);
  return list;
}

function itemIndex(list: StoredList, itemId: string): number {
  const index = list.items.findIndex((i) => i.itemId === itemId);
  if (index < 0) throw new ApiError("No such item.", "not_found", 404);
  return index;
}

function out(actorId: string, list: StoredList): TaskList {
  const today = todayIsoDate();
  return {
    listId: list.listId,
    ownerMemberId: list.ownerMemberId,
    name: list.name,
    period: list.period,
    adultsCanSee: list.adultsCanSee,
    canChangeSharing: mayChangeSharing(actorId, list),
    items: list.items.map(({ itemId, title, doneOn }) => ({ itemId, title, done: doneOn === today })),
  };
}

/* ------------------------------------------------------------ routes -- */

export function fixtureLists(actorId: string): TaskList[] {
  const name = (id: string) => ROSTER.get(id)?.displayName ?? "";
  return store
    .filter((l) => mayOpen(actorId, l))
    .sort(
      (a, b) =>
        Number(a.ownerMemberId !== actorId) - Number(b.ownerMemberId !== actorId) ||
        name(a.ownerMemberId).localeCompare(name(b.ownerMemberId)) ||
        PERIOD_ORDER[a.period] - PERIOD_ORDER[b.period],
    )
    .map((l) => out(actorId, l));
}

export function fixtureCreateList(actorId: string, body: CreateTaskListBody): TaskList {
  const owner = body.ownerMemberId ?? actorId;
  if (owner !== actorId && (!isAdult(actorId) || isAdult(owner))) {
    throw new ApiError("You can only make lists for yourself or a child.", "forbidden", 403);
  }
  if (store.filter((l) => l.ownerMemberId === owner).length >= MAX_LISTS) {
    throw new ApiError(`One person can have at most ${MAX_LISTS} lists.`, "limit_reached", 409);
  }
  const list: StoredList = {
    listId: nextId("tl"),
    ownerMemberId: owner,
    name: body.name.trim(),
    period: body.period,
    adultsCanSee: body.adultsCanSee ?? !isAdult(owner),
    items: [],
  };
  store.push(list);
  return out(actorId, list);
}

export function fixturePatchList(actorId: string, listId: string, patch: TaskListPatch): TaskList {
  const list = open(actorId, listId);
  if (
    patch.adultsCanSee !== undefined &&
    patch.adultsCanSee !== list.adultsCanSee &&
    !mayChangeSharing(actorId, list)
  ) {
    throw new ApiError("You can't change who sees this list.", "forbidden", 403);
  }
  Object.assign(list, patch);
  return out(actorId, list);
}

export function fixtureDeleteList(actorId: string, listId: string): void {
  const list = open(actorId, listId);
  store = store.filter((l) => l !== list);
}

export function fixtureAddItem(actorId: string, listId: string, title: string): TaskList {
  const list = open(actorId, listId);
  if (list.items.length >= MAX_ITEMS) {
    throw new ApiError(`A list holds at most ${MAX_ITEMS} items.`, "limit_reached", 409);
  }
  list.items.push({ itemId: nextId("ti"), title: title.trim(), doneOn: null });
  return out(actorId, list);
}

export function fixturePatchItem(actorId: string, listId: string, itemId: string, patch: TaskItemPatch): TaskList {
  const list = open(actorId, listId);
  const index = itemIndex(list, itemId);
  const [item] = list.items.splice(index, 1);
  if (item !== undefined) {
    if (patch.title !== undefined) item.title = patch.title.trim();
    if (patch.done !== undefined) item.doneOn = patch.done ? todayIsoDate() : null;
    const at = patch.position === undefined ? index : Math.max(0, Math.min(patch.position, list.items.length));
    list.items.splice(at, 0, item);
  }
  return out(actorId, list);
}

export function fixtureDeleteItem(actorId: string, listId: string, itemId: string): void {
  const list = open(actorId, listId);
  list.items.splice(itemIndex(list, itemId), 1);
}
