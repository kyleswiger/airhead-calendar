/**
 * The fixture-mode stand-in for the reminders API and for the browser's push
 * support (`docs/REMINDERS-CONTRACT.md`). Nothing is subscribed, no permission
 * is asked for and no reminder ever arrives; a reload forgets it all.
 */

import { addDays, todayIsoDate } from "../lib/format";
import type { ReminderConfig, ReminderSettings, ReminderSubscription, SubscribeBody } from "./remindersApi";
import type { PushDevice } from "./usePush";

const WAIT_MS = 300;
const MINOR = "mem_riley";

const wait = () => new Promise<void>((resolve) => setTimeout(resolve, WAIT_MS));

let settings: ReminderSettings = {
  enabled: true,
  schoolDays: [1, 2, 3, 4, 5],
  schoolDayTime: "17:00",
  otherDayTime: "10:00",
  noSchoolDates: [addDays(todayIsoDate(), 12)],
};
const devices = new Map<string, ReminderSubscription[]>();

export function fixtureReminderConfig(member: string): ReminderConfig {
  return {
    enabled: true,
    vapidPublicKey: "sample",
    settings,
    canEditSettings: member !== MINOR,
    subscriptions: devices.get(member) ?? [],
  };
}

export async function fixtureSubscribe(subscriptionId: string, body: SubscribeBody, member: string): Promise<string> {
  await wait();
  devices.set(member, [{ subscriptionId, label: body.label ?? null, createdAt: new Date().toISOString() }]);
  return subscriptionId;
}

export async function fixtureUnsubscribe(id: string, member: string): Promise<void> {
  await wait();
  devices.set(member, (devices.get(member) ?? []).filter((d) => d.subscriptionId !== id));
}

export async function fixtureTestReminder(): Promise<void> {
  await wait();
}

export async function fixtureSaveSettings(changes: Partial<ReminderSettings>): Promise<ReminderSettings> {
  await wait();
  settings = { ...settings, ...changes };
  return settings;
}

const SAMPLE = {
  endpoint: "https://updates.push.services.mozilla.com/wpush/v2/sample",
  keys: { p256dh: "sample", auth: "sample" },
};
let subscribed = false;

export const fixturePush: PushDevice = {
  permission: () => "granted",
  askPermission: () => Promise.resolve("granted"),
  endpoint: () => Promise.resolve(subscribed ? SAMPLE.endpoint : null),
  subscribe: () => {
    const created = !subscribed;
    subscribed = true;
    return Promise.resolve({ ...SAMPLE, created });
  },
  unsubscribe: () => {
    subscribed = false;
    return Promise.resolve();
  },
};
