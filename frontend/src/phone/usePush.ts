import { useCallback, useEffect, useRef, useState } from "react";

import { usingFixture } from "../api";
import { fixturePush } from "./remindersFixture";

/** What this browser will do about notifications. */
export type PushPermission = NotificationPermission | "unsupported";

export interface DeviceSubscription {
  endpoint: string;
  keys: { p256dh: string; auth: string };
  /** False when the browser already had one, for example from another member on this phone. */
  created: boolean;
}

/** The browser half of push. Fixture mode has a pretend one. */
export interface PushDevice {
  permission: () => PushPermission;
  /** Must be the first thing a tap does: browsers answer only during one. */
  askPermission: () => Promise<NotificationPermission>;
  /** Where this browser is reached, if it is subscribed with `key`. Registers nothing. */
  endpoint: (key: string) => Promise<string | null>;
  subscribe: (key: string) => Promise<DeviceSubscription>;
  unsubscribe: () => Promise<void>;
}

const WORKER = "/sw.js";

/** The contract's id for a subscription, so this phone can find itself in the server's list. */
export async function subscriptionIdOf(endpoint: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(endpoint));
  const hex = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
  return `ps_${hex.slice(0, 16)}`;
}

function keyBytes(base64url: string): Uint8Array<ArrayBuffer> {
  const binary = atob(base64url.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

/** A subscription made with an older server key gets no reminders, and blocks making a new one. */
function madeWith(subscription: PushSubscription, key: string): boolean {
  const used = subscription.options?.applicationServerKey;
  if (used === null || used === undefined) return true; // The browser does not say.
  const [a, b] = [new Uint8Array(used), keyBytes(key)];
  return a.length === b.length && a.every((byte, i) => byte === b[i]);
}

async function browserSubscription(): Promise<PushSubscription | null> {
  const registration = await navigator.serviceWorker.getRegistration("/");
  return (await registration?.pushManager.getSubscription()) ?? null;
}

const browserPush: PushDevice = {
  permission: () =>
    "serviceWorker" in navigator && "PushManager" in window && "Notification" in window
      ? Notification.permission
      : "unsupported",

  askPermission: () => Notification.requestPermission(),

  async endpoint(key) {
    const current = await browserSubscription();
    return current !== null && madeWith(current, key) ? current.endpoint : null;
  },

  async subscribe(key) {
    await navigator.serviceWorker.register(WORKER, { updateViaCache: "none" });
    // Subscribing needs a worker that is running, not one still installing.
    const { pushManager } = await navigator.serviceWorker.ready;
    let current = await pushManager.getSubscription();
    if (current !== null && !madeWith(current, key)) {
      await current.unsubscribe();
      current = null;
    }
    const subscription =
      current ?? (await pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) }));
    const { endpoint, keys } = subscription.toJSON();
    const p256dh = keys?.["p256dh"];
    const auth = keys?.["auth"];
    if (endpoint === undefined || p256dh === undefined || auth === undefined) {
      throw new Error("The browser’s subscription has no keys");
    }
    return { endpoint, keys: { p256dh, auth }, created: current === null };
  },

  async unsubscribe() {
    await (await browserSubscription())?.unsubscribe();
  },
};

export const pushDevice: PushDevice = usingFixture ? fixturePush : browserPush;

/** A few plain words for the device list. Never the user agent itself. */
export function deviceLabel(userAgent: string, touchPoints: number): string {
  if (/iPhone|iPod/.test(userAgent)) return "iPhone";
  // An iPad calls itself a Mac; no Mac has a touch screen.
  if (/iPad/.test(userAgent) || (/Macintosh/.test(userAgent) && touchPoints > 1)) return "iPad";
  if (/Android/.test(userAgent)) return /Mobile/.test(userAgent) ? "Android phone" : "Android tablet";
  return "Computer";
}

export interface PushSnapshot {
  permission: PushPermission;
  /** The id of this browser's subscription, whoever turned it on. */
  subscriptionId: string | null;
}

/**
 * What this browser has now, looked up again whenever the app comes back to
 * the front: notifications are blocked and allowed in the phone's own
 * settings. Looking never asks for permission and never registers the worker.
 */
export function usePush(key: string | null): { snapshot: PushSnapshot | null; look: () => Promise<void> } {
  const [snapshot, setSnapshot] = useState<PushSnapshot | null>(null);
  const latest = useRef(0);

  const look = useCallback(async () => {
    if (key === null) return;
    latest.current += 1;
    const turn = latest.current;
    const permission = pushDevice.permission();
    let subscriptionId: string | null = null;
    if (permission !== "unsupported") {
      try {
        const endpoint = await pushDevice.endpoint(key);
        subscriptionId = endpoint === null ? null : await subscriptionIdOf(endpoint);
      } catch {
        // Reads as off; turning it on will say what is wrong.
      }
    }
    if (turn === latest.current) setSnapshot({ permission, subscriptionId });
  }, [key]);

  useEffect(() => {
    void look();
    const onVisible = () => {
      if (document.visibilityState === "visible") void look();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      latest.current += 1; // Whatever is still looking is out of date.
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [look]);

  return { snapshot, look };
}
