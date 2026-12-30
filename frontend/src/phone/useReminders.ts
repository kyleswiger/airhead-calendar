import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, SignedOutError } from "../api";
import {
  fetchReminderConfig,
  type ReminderConfig,
  type ReminderSettings,
  saveReminderSettings,
  sendTestReminder,
  subscribeDevice,
  unsubscribeDevice,
} from "./remindersApi";
import { deviceLabel, pushDevice, usePush } from "./usePush";

/** This device, for the acting member. */
export type DeviceState = "checking" | "off" | "on" | "blocked" | "unsupported";
export type ReminderAction = "on" | "off" | "test" | "save";

/** How the last thing asked for went. */
export interface ReminderNote {
  about: "device" | "settings";
  failed: boolean;
  text: string;
}

export interface Reminders {
  config: ReminderConfig | null;
  device: DeviceState;
  busy: ReminderAction | null;
  note: ReminderNote | null;
  /** Call straight from a tap: it asks for permission. */
  turnOn: () => Promise<void>;
  turnOff: () => Promise<void>;
  sendTest: () => Promise<void>;
  /** Resolves to whether it was saved. */
  save: (changes: Partial<ReminderSettings>) => Promise<boolean>;
}

/** Why a request failed, for a sentence that already said what did not happen. */
function reason(err: unknown): string {
  if (!(err instanceof ApiError)) return "Check your connection and try again.";
  // API Gateway's own throttle: a 429 with no error envelope.
  if (err.status === 429 && err.code === "http_error") return "Too busy right now. Try again in a minute.";
  if (err.status >= 500 || err.code === "http_error" || err.code === "bad_response") return "Something went wrong. Try again later.";
  return err.message;
}

/** The acting member's reminders. With `allowed` false it asks the server nothing. */
export function useReminders(allowed: boolean, member: string): Reminders {
  const [config, setConfig] = useState<ReminderConfig | null>(null);
  const [busy, setBusy] = useState<ReminderAction | null>(null);
  const [note, setNote] = useState<ReminderNote | null>(null);
  const { snapshot, look } = usePush(config?.enabled === true ? config.vapidPublicKey : null);

  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    fetchReminderConfig(member, controller.signal)
      .then((next) => {
        if (!controller.signal.aborted) setConfig(next);
      })
      .catch(() => {
        // Not offered. The routines below matter more than an error about this.
      });
    return () => controller.abort();
  }, [allowed, member]);

  // Handing the phone to someone else, or leaving the tab, unmounts this.
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  let device: DeviceState = "checking";
  if (snapshot !== null) {
    const { permission, subscriptionId } = snapshot;
    if (permission === "unsupported") device = "unsupported";
    else if (permission === "denied") device = "blocked";
    else if (permission === "granted" && config?.subscriptions.some((s) => s.subscriptionId === subscriptionId)) device = "on";
    else device = "off";
  }

  /** One thing at a time, and a failure becomes a line on the card. */
  const run = useCallback(
    async (action: ReminderAction, failure: string, work: () => Promise<string | null>): Promise<boolean> => {
      const about = action === "save" ? "settings" : "device";
      setBusy(action);
      setNote(null);
      try {
        const text = await work();
        if (text !== null) setNote({ about, failed: false, text });
        return true;
      } catch (err) {
        // Signed out: the launch screen is already up and says so.
        if (!(err instanceof SignedOutError)) setNote({ about, failed: true, text: `${failure} ${reason(err)}` });
        return false;
      } finally {
        setBusy(null);
      }
    },
    [],
  );

  const forget = useCallback((id: string) => {
    setConfig((c) => c && { ...c, subscriptions: c.subscriptions.filter((s) => s.subscriptionId !== id) });
  }, []);

  const key = config?.vapidPublicKey ?? null;
  const turnOn = useCallback(async () => {
    if (key === null) return;
    await run("on", "Reminders weren’t turned on.", async () => {
      const permission = await pushDevice.askPermission();
      if (permission !== "granted") {
        await look();
        return permission === "denied" ? null : "Reminders stay off until this device is allowed to show notifications.";
      }
      let subscription;
      try {
        subscription = await pushDevice.subscribe(key);
      } catch {
        throw new ApiError("This browser couldn’t sign up for notifications. Try again later.", "push_failed", 0);
      }
      const { endpoint, keys, created } = subscription;
      try {
        // Whoever holds the phone now did not ask for this, and it would be filed under their name.
        if (!mounted.current) throw new SignedOutError();
        const label = deviceLabel(navigator.userAgent, navigator.maxTouchPoints);
        const subscriptionId = await subscribeDevice({ endpoint, keys, label }, member);
        setConfig(
          (c) =>
            c && {
              ...c,
              subscriptions: [
                ...c.subscriptions.filter((s) => s.subscriptionId !== subscriptionId),
                { subscriptionId, label, createdAt: new Date().toISOString() },
              ],
            },
        );
      } catch (err) {
        // The two sides agree again: off. One that was already here may be another member's.
        if (created) await pushDevice.unsubscribe().catch(() => {});
        throw err;
      }
      await look();
      return null;
    });
  }, [key, look, member, run]);

  const id = snapshot?.subscriptionId ?? null;
  const turnOff = useCallback(async () => {
    if (id === null) return;
    await run("off", "Reminders are still on.", async () => {
      try {
        await unsubscribeDevice(id, member);
      } catch (err) {
        if (!(err instanceof ApiError && err.status === 404)) throw err; // 404: already gone.
      }
      // With the server's row gone nothing is sent, whatever the browser says to this.
      await pushDevice.unsubscribe().catch(() => {});
      forget(id);
      await look();
      return null;
    });
  }, [forget, id, look, member, run]);

  const sendTest = useCallback(async () => {
    if (id === null) return;
    await run("test", "The test wasn’t sent.", async () => {
      try {
        await sendTestReminder(id);
      } catch (err) {
        if (!(err instanceof ApiError)) throw err;
        if (err.status === 429 && err.code !== "http_error") {
          throw new ApiError("That’s all the tests for today. Try again tomorrow.", err.code, err.status);
        }
        if (err.status === 404) {
          // The push service gave up on this address, so turning it on again has to get a new one.
          await pushDevice.unsubscribe().catch(() => {});
          forget(id);
          await look();
          throw new ApiError("This device was no longer signed up. Turn reminders on again.", err.code, err.status);
        }
        throw err;
      }
      return "A test is on its way. It can take a minute.";
    });
  }, [forget, id, look, run]);

  const save = useCallback(
    (changes: Partial<ReminderSettings>) =>
      run("save", "The settings weren’t saved.", async () => {
        const settings = await saveReminderSettings(changes);
        setConfig((c) => c && { ...c, settings });
        return "Saved.";
      }),
    [run],
  );

  return { config, device, busy, note, turnOn, turnOff, sendTest, save };
}
