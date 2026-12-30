/*
 * Shows routine reminders (docs/REMINDERS-CONTRACT.md) and opens the app when
 * one is tapped. It does nothing else: it never answers a request and stores
 * nothing, so it can never serve an old copy of the site.
 *
 * Registered only when someone turns reminders on. Served from the root, with
 * `no-cache`, so a change here reaches phones.
 */

const TITLE = "Airhead";
const BODY = "Open the calendar to see what is due.";

const text = (value, fallback) => (typeof value === "string" && value.trim() !== "" ? value : fallback);

/** A path on this site, or the front page. The URL parser settles what `/\host` and friends mean. */
function safeUrl(value) {
  if (typeof value !== "string" || !value.startsWith("/")) return "/";
  try {
    const url = new URL(value, self.location.origin);
    return url.origin === self.location.origin ? url.pathname + url.search + url.hash : "/";
  } catch {
    return "/";
  }
}

/** Never throws: iOS takes the subscription away after pushes that showed nothing. */
function readPayload(event) {
  let raw = null;
  try {
    raw = event.data ? event.data.json() : null;
  } catch {
    raw = null;
  }
  const payload = typeof raw === "object" && raw !== null ? raw : {};
  return {
    title: text(payload.title, TITLE),
    body: text(payload.body, BODY),
    tag: text(payload.tag, "airhead"),
    url: safeUrl(payload.url),
  };
}

async function openApp(url) {
  const target = new URL(url, self.location.origin).href;
  const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  const open = windows[0]; // The one used last.
  if (open === undefined) {
    await self.clients.openWindow(url);
    return;
  }
  // Focus first: the tap allows it only for a moment.
  await open.focus();
  try {
    // Already there: reloading would only lose what is on the screen.
    if (open.url !== target) await open.navigate(url);
  } catch {
    // A window this worker does not control can be focused but not steered.
  }
}

// So the page that has just turned reminders on can be steered without a reload first.
self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", (event) => {
  const { title, body, tag, url } = readPayload(event);
  event.waitUntil(self.registration.showNotification(title, { body, tag, data: { url } }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(openApp(safeUrl(event.notification.data?.url)));
});
