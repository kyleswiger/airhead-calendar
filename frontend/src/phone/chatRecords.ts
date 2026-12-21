import { useEffect, useState } from "react";

import { fetchEvents } from "../api";
import type { EventRow } from "../types";

/**
 * What the calendar held at one moment, fetched once and then kept.
 *
 * A change card is a record of what was done, so it must not re-fetch and
 * quietly change when the event is edited later, nor when the phone's Ask tab
 * unmounts and mounts again. Results therefore live here, for the life of the
 * page, keyed by something that names one moment: an agent entry's action
 * (`entryId:index`) or the gate a delete was asked under (`gate:callId`).
 *
 * `null` means the API returned nothing for that id (gone, not visible to this
 * member, or the request failed). Nothing is ever filled in from elsewhere.
 */
const settled = new Map<string, EventRow | null>();
const inFlight = new Map<string, Promise<EventRow | null>>();

export function recordEvent(key: string, eventId: string): Promise<EventRow | null> {
  if (settled.has(key)) return Promise.resolve(settled.get(key) ?? null);
  const running = inFlight.get(key);
  if (running !== undefined) return running;
  const promise = fetchEvents([eventId])
    // One id asked for, so at most one row back, and it is the answer for that id.
    .then((rows) => rows[0] ?? null)
    .catch(() => null)
    .then((row) => {
      settled.set(key, row);
      inFlight.delete(key);
      return row;
    });
  inFlight.set(key, promise);
  return promise;
}

export type Recorded =
  | { state: "loading" }
  | { state: "done"; row: EventRow | null }
  | { state: "none" };

function current(key: string | null): Recorded {
  if (key === null) return { state: "none" };
  return settled.has(key) ? { state: "done", row: settled.get(key) ?? null } : { state: "loading" };
}

/**
 * The recorded row for `key`, fetching it the first time anything asks.
 * With `fetchIfMissing` false it only reads (a gate snapshot is taken when the
 * gate opens, never afterwards: by then the event may already be deleted).
 */
export function useRecordedEvent(
  key: string | null,
  eventId: string | undefined,
  fetchIfMissing = true,
): Recorded {
  const [value, setValue] = useState<Recorded>(() => current(key));

  useEffect(() => {
    if (key === null) {
      setValue({ state: "none" });
      return;
    }
    const now = current(key);
    setValue(now);
    if (now.state !== "loading") return;
    let live = true;
    const pending =
      inFlight.get(key) ??
      (fetchIfMissing && eventId !== undefined ? recordEvent(key, eventId) : undefined);
    if (pending === undefined) {
      setValue({ state: "done", row: null });
      return;
    }
    void pending.then((row) => {
      if (live) setValue({ state: "done", row });
    });
    return () => {
      live = false;
    };
  }, [key, eventId, fetchIfMissing]);

  return value;
}
