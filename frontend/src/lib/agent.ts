/**
 * Pure helpers over an agent turn. No React, no fetch.
 *
 * Everything here is a *read* of what the server said. Nothing in this file
 * decides whether a write is allowed or whether a gate can be skipped - those
 * are the server's calls, and the display only reflects them.
 */

import type { AgentAction, PendingConfirmation } from "../types";

/**
 * Tools that only look at the calendar. The contract says `actions` reports
 * writes only, so this list exists to be defensive in the other direction: an
 * unknown tool is treated as a write and triggers a re-fetch, because a
 * needless refresh is cheap and a stale kitchen screen is the actual failure.
 */
const READ_TOOLS: ReadonlySet<string> = new Set([
  "get_agenda",
  "find_conflicts",
  "list_members",
  // Meals and personal lists (docs/MEALS-CONTRACT.md, docs/TASKS-CONTRACT.md).
  "get_meals",
  "portion_plan",
  "list_my_tasks",
]);

/** Sends a note to the maintainer. It changes nothing on the calendar. */
const NOTE_TOOL = "send_feedback";

/** Starts reading a shared calendar. It only proposes events; nothing is written until a person approves. */
const IMPORT_TOOL = "start_import";

/** Changes to the speaker's own task lists, which are never on the calendar (docs/TASKS-CONTRACT.md). */
const LIST_TOOLS: ReadonlySet<string> = new Set([
  "create_task_list",
  "add_task",
  "set_task_done",
  "remove_task",
  "delete_task_list",
]);

/** Changes to the dinner plan: shown beside the calendar, never an event on it (docs/MEALS-CONTRACT.md). */
const MEAL_TOOLS: ReadonlySet<string> = new Set(["set_meal", "clear_meal"]);

const NOT_CALENDAR_WRITES: ReadonlySet<string> = new Set([
  ...READ_TOOLS,
  ...LIST_TOOLS,
  ...MEAL_TOOLS,
  NOTE_TOOL,
  IMPORT_TOOL,
]);

/** The server's own word that the write landed. */
export function isApplied(action: AgentAction): boolean {
  return action.status === "ok" && !NOT_CALENDAR_WRITES.has(action.tool);
}

/** The server's own word that a note to the maintainer was stored. */
export function isNoteSent(action: AgentAction): boolean {
  return action.status === "ok" && action.tool === NOTE_TOOL;
}

/** The server's own word that one of the speaker's task lists changed. */
export function isListChange(action: AgentAction): boolean {
  return action.status === "ok" && LIST_TOOLS.has(action.tool);
}

/** The server's own word that a planned dinner changed. */
export function isMealChange(action: AgentAction): boolean {
  return action.status === "ok" && MEAL_TOOLS.has(action.tool);
}

/** The id of the calendar import this action started, or null if it did not start one. */
export function startedImport(action: AgentAction): string | null {
  if (action.status !== "ok" || action.tool !== IMPORT_TOOL) return null;
  return action.detail !== undefined && action.detail.length > 0 ? action.detail : null;
}

/** True when the day on screen, its dinner line included, is now out of date and must be re-fetched. */
export function hasAppliedWrite(actions: readonly AgentAction[]): boolean {
  return actions.some((action) => isApplied(action) || isMealChange(action));
}

/**
 * Whether a gate destroys something. Only `delete_event` does today, but the
 * substring check means a future `delete_*` / `remove_*` tool is treated as
 * dangerous by default rather than getting the friendly two-button treatment.
 */
export function isDestructive(tool: string): boolean {
  return /delete|remove|purge/i.test(tool);
}

export interface ConfirmLabels {
  /** The affirmative. Deliberately never the word "OK" - it says what happens. */
  approve: string;
  reject: string;
}

export function confirmLabels(pending: PendingConfirmation): ConfirmLabels {
  if (isDestructive(pending.tool)) return { approve: "Delete it", reject: "Keep it" };
  if (pending.tool === "update_event") return { approve: "Change it", reject: "Leave it" };
  return { approve: "Yes, do it", reject: "No, cancel" };
}

const CHANGE_VERBS: Readonly<Record<string, string>> = {
  create_event: "Added",
  update_event: "Changed",
  confirm_event: "Confirmed",
  delete_event: "Deleted",
  set_tier: "Updated",
  set_visibility: "Updated",
  merge_events: "Updated",
  unmerge: "Updated",
  log_done: "Marked done",
  create_routine: "Routine added",
  update_routine: "Routine changed",
  delete_routine: "Routine deleted",
  undo_completion: "Undone",
};

/** The past-tense label for an applied action. An unknown tool is "Updated", never a guess. */
export function changeVerb(tool: string): string {
  return CHANGE_VERBS[tool] ?? "Updated";
}

/**
 * The message body that rides along with a `confirm` answer. The contract
 * requires `message` on every request, and a gate answer is still a turn, so
 * the human's decision is spelled out in words the transcript can show.
 */
export function confirmMessage(approved: boolean): string {
  return approved ? "Yes - go ahead." : "No - cancel that.";
}
