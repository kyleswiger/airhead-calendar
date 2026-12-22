import { useCallback, useSyncExternalStore } from "react";

import { ApiError, sendFeedback } from "../api";

/**
 * The unsent feedback note, one per acting member, for the life of the page.
 *
 * It lives outside React because handing the phone to someone else remounts
 * the whole app: a draft must still be there when its writer comes back, a
 * send in flight must still land in the right place, and one person's words
 * must never show up under (or be sent under) another person's name.
 */
export const FEEDBACK_MAX_LENGTH = 2000;

/** The API answers within 30 s or not at all; a dead connection may never say so. */
const SEND_TIMEOUT_MS = 35_000;

export type FeedbackPhase = "editing" | "sending" | "sent" | "failed";

export interface FeedbackNote {
  readonly text: string;
  readonly phase: FeedbackPhase;
  /** Why the last attempt failed, in plain words. Null unless `phase` is "failed". */
  readonly problem: string | null;
}

const EMPTY: FeedbackNote = { text: "", phase: "editing", problem: null };

const notes = new Map<string, FeedbackNote>();
const listeners = new Set<() => void>();

function put(memberId: string, note: FeedbackNote): void {
  notes.set(memberId, note);
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Signing out: nobody's unsent words stay behind for the next person. */
export function forgetFeedbackNotes(): void {
  notes.clear();
  for (const listener of listeners) listener();
}

function problemText(err: unknown, timedOut: boolean): string {
  if (timedOut) return "No answer came back, so your note may not have arrived. It’s still here: try again.";
  if (err instanceof ApiError) {
    if (err.status === 429) {
      // API Gateway's own throttle is also a 429, but with no error envelope.
      return err.code === "http_error"
        ? "Too busy right now. Your note is still here: try again in a minute."
        : "Your family has reached today’s limit for notes. Your note is still here: try again tomorrow.";
    }
    return "Something went wrong, so your note wasn’t sent. It’s still here: try again.";
  }
  return "Couldn’t reach the server, so your note wasn’t sent. Check your connection and try again.";
}

async function deliver(memberId: string, text: string): Promise<void> {
  const sending: FeedbackNote = { text, phase: "sending", problem: null };
  put(memberId, sending);
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), SEND_TIMEOUT_MS);
  let outcome: FeedbackNote;
  try {
    await sendFeedback({ text: text.trim(), surface: "phone" }, controller.signal);
    outcome = { text: "", phase: "sent", problem: null };
  } catch (err) {
    outcome = { text, phase: "failed", problem: problemText(err, controller.signal.aborted) };
  } finally {
    window.clearTimeout(timer);
  }
  // Signed out meanwhile: there is nobody left to tell.
  if (notes.get(memberId) === sending) put(memberId, outcome);
}

export interface FeedbackNoteControls {
  note: FeedbackNote;
  edit: (text: string) => void;
  /** Sends as the acting member, who must be `memberId`. No-op while empty or already sending. */
  send: () => void;
  /** Back to a plain form: a delivered note is done with, a failed one keeps its text. */
  settle: () => void;
}

export function useFeedbackNote(memberId: string): FeedbackNoteControls {
  const note = useSyncExternalStore(subscribe, () => notes.get(memberId) ?? EMPTY);

  const edit = useCallback(
    (text: string) => {
      if (notes.get(memberId)?.phase === "sending") return;
      put(memberId, { text, phase: "editing", problem: null });
    },
    [memberId],
  );
  const send = useCallback(() => {
    const current = notes.get(memberId) ?? EMPTY;
    if (current.phase === "sending" || current.text.trim().length === 0) return;
    void deliver(memberId, current.text);
  }, [memberId]);
  const settle = useCallback(() => {
    const current = notes.get(memberId) ?? EMPTY;
    if (current.phase === "sent" || current.phase === "failed") {
      put(memberId, { text: current.text, phase: "editing", problem: null });
    }
  }, [memberId]);

  return { note, edit, send, settle };
}
