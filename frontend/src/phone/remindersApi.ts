/**
 * The reminders routes (`docs/REMINDERS-CONTRACT.md`, HTTP), decoded
 * defensively like `lib/parse.ts`, or the in-memory sample in fixture mode.
 *
 * `member` is only for the sample. On the wire `api.ts` says who is acting.
 */

import { ApiError, deleteRequest, postJson, request, sendJson, usingFixture } from "../api";
import { isRecord } from "../lib/parse";
import {
  fixtureReminderConfig,
  fixtureSaveSettings,
  fixtureSubscribe,
  fixtureTestReminder,
  fixtureUnsubscribe,
} from "./remindersFixture";
import { subscriptionIdOf } from "./usePush";

export interface ReminderSettings {
  enabled: boolean;
  /** ISO weekdays, 1 (Monday) to 7 (Sunday). */
  schoolDays: number[];
  /** HH:MM, household local, on a 15-minute grid. */
  schoolDayTime: string;
  otherDayTime: string;
  /** YYYY-MM-DD. Treated as other days. */
  noSchoolDates: string[];
}

export interface ReminderSubscription {
  subscriptionId: string;
  label: string | null;
  createdAt: string;
}

export interface ReminderConfig {
  /** Reminders are set up on the server. Not the household's own on/off, which is in `settings`. */
  enabled: boolean;
  vapidPublicKey: string | null;
  settings: ReminderSettings;
  canEditSettings: boolean;
  /** The acting member's own devices. */
  subscriptions: ReminderSubscription[];
}

export interface SubscribeBody {
  endpoint: string;
  keys: { p256dh: string; auth: string };
  label?: string;
}

export const MAX_NO_SCHOOL_DATES = 120;

const TIME = /^\d{2}:\d{2}$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

function matching(value: unknown, pattern: RegExp): value is string {
  return typeof value === "string" && pattern.test(value);
}

function parseSettings(raw: unknown): ReminderSettings {
  const from = isRecord(raw) ? raw : {};
  const days = from["schoolDays"];
  const dates = from["noSchoolDates"];
  const schoolDayTime = from["schoolDayTime"];
  const otherDayTime = from["otherDayTime"];
  return {
    enabled: from["enabled"] !== false,
    schoolDays: Array.isArray(days)
      ? days.filter((d): d is number => Number.isInteger(d) && d >= 1 && d <= 7).sort((a, b) => a - b)
      : [1, 2, 3, 4, 5],
    schoolDayTime: matching(schoolDayTime, TIME) ? schoolDayTime : "17:00",
    otherDayTime: matching(otherDayTime, TIME) ? otherDayTime : "10:00",
    noSchoolDates: Array.isArray(dates) ? dates.filter((d) => matching(d, DATE)).sort() : [],
  };
}

function parseSubscription(raw: unknown): ReminderSubscription | null {
  if (!isRecord(raw)) return null;
  const { subscriptionId, label, createdAt } = raw;
  if (typeof subscriptionId !== "string") return null;
  return {
    subscriptionId,
    label: typeof label === "string" ? label : null,
    createdAt: typeof createdAt === "string" ? createdAt : "",
  };
}

function parseConfig(raw: unknown): ReminderConfig {
  const from = isRecord(raw) ? raw : {};
  const key = from["vapidPublicKey"];
  const vapidPublicKey = typeof key === "string" && key.length > 0 ? key : null;
  const subscriptions = from["subscriptions"];
  return {
    // Without the key there is nothing a phone could subscribe with.
    enabled: from["enabled"] === true && vapidPublicKey !== null,
    vapidPublicKey,
    settings: parseSettings(from["settings"]),
    canEditSettings: from["canEditSettings"] === true,
    subscriptions: Array.isArray(subscriptions)
      ? subscriptions.map(parseSubscription).filter((s): s is ReminderSubscription => s !== null)
      : [],
  };
}

const devicePath = (id: string) => `/api/reminders/subscriptions/${encodeURIComponent(id)}`;

export async function fetchReminderConfig(member: string, signal?: AbortSignal): Promise<ReminderConfig> {
  if (usingFixture) return fixtureReminderConfig(member);
  return parseConfig(await request("/api/reminders/config", signal));
}

/** Resolves to the id the server filed this device under. */
export async function subscribeDevice(body: SubscribeBody, member: string): Promise<string> {
  if (usingFixture) return fixtureSubscribe(await subscriptionIdOf(body.endpoint), body, member);
  const reply = await postJson("/api/reminders/subscriptions", body);
  const id = isRecord(reply) ? reply["subscriptionId"] : undefined;
  if (typeof id !== "string") throw new ApiError("Bad subscription reply", "bad_response", 201);
  return id;
}

export async function unsubscribeDevice(id: string, member: string): Promise<void> {
  if (usingFixture) return fixtureUnsubscribe(id, member);
  await deleteRequest(devicePath(id));
}

export async function sendTestReminder(id: string): Promise<void> {
  if (usingFixture) return fixtureTestReminder();
  await sendJson("POST", `${devicePath(id)}/test`, undefined);
}

export async function saveReminderSettings(changes: Partial<ReminderSettings>): Promise<ReminderSettings> {
  if (usingFixture) return fixtureSaveSettings(changes);
  return parseSettings(await sendJson("PATCH", "/api/reminders/settings", changes));
}
