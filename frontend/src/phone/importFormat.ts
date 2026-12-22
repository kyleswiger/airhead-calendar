/**
 * Words and dates for calendar import. Pure: no React, no fetch.
 *
 * Draft dates are household-local wall clock, so everything goes through
 * `lib/format.ts` and the browser's zone never gets a say.
 */

import { ApiError } from "../api";
import {
  dateParts,
  formatMonthDay,
  formatTime,
  formatTimeRange,
  formatWeekdayShort,
  pluralize,
} from "../lib/format";
import type { CalendarImport, ImportDraft } from "../types";

const MONTH_FMT = new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric", timeZone: "UTC" });

/** "October 2026". An import can span two school years, so the year is always there. */
function monthLabel(isoDate: string): string {
  const parts = dateParts(isoDate);
  return parts === null ? isoDate : MONTH_FMT.format(Date.UTC(parts.year, parts.month - 1, 1));
}

const day = (isoDate: string) => `${formatWeekdayShort(isoDate)}, ${formatMonthDay(isoDate)}`;

/** "Thu, Oct 8 · 6:30 PM – 7:45 PM", "Mon, Dec 21 – Fri, Jan 1 · All day". */
export function draftWhen(draft: ImportDraft): string {
  const { startDate, startTime, endTime } = draft;
  const endDate = draft.endDate !== undefined && draft.endDate > startDate ? draft.endDate : startDate;
  const start = startTime !== undefined ? `${startDate}T${startTime}` : null;
  if (draft.allDay || start === null) {
    return endDate === startDate ? `${day(startDate)} · All day` : `${day(startDate)} – ${day(endDate)} · All day`;
  }
  if (endDate !== startDate) {
    const end = endTime !== undefined ? ` ${formatTime(`${endDate}T${endTime}`)}` : "";
    return `${day(startDate)} ${formatTime(start)} – ${day(endDate)}${end}`;
  }
  const time = endTime !== undefined ? formatTimeRange(start, `${endDate}T${endTime}`) : formatTime(start);
  return `${day(startDate)} · ${time}`;
}

export interface DraftMonth {
  /** YYYY-MM */
  key: string;
  label: string;
  drafts: ImportDraft[];
}

function byDate(a: ImportDraft, b: ImportDraft): number {
  if (a.startDate !== b.startDate) return a.startDate < b.startDate ? -1 : 1;
  // All-day first, as everywhere else on the calendar.
  return (a.allDay ? "" : (a.startTime ?? "")).localeCompare(b.allDay ? "" : (b.startTime ?? ""));
}

/** Drafts in date order, split by the month they start in. */
export function draftMonths(drafts: readonly ImportDraft[]): DraftMonth[] {
  const months: DraftMonth[] = [];
  for (const draft of [...drafts].sort(byDate)) {
    const key = draft.startDate.slice(0, 7);
    const last = months[months.length - 1];
    if (last !== undefined && last.key === key) last.drafts.push(draft);
    else months.push({ key, label: monthLabel(draft.startDate), drafts: [draft] });
  }
  return months;
}

export const events = (count: number) => pluralize(count, "event");

const UNREADABLE = "Something went wrong while reading it. Nothing was added. Try sending it again.";

const JOB_ERRORS: Readonly<Record<string, string>> = {
  fetch_blocked:
    "That site blocks automated readers. Send the document’s own link, a PDF, or a screenshot of the calendar instead.",
  fetch_failed:
    "That link didn’t open. Check that anyone with the link can view it, or send a PDF or a screenshot instead.",
  unsupported_type: "That kind of file can’t be read. Send a PDF, a photo, or a screenshot instead.",
  too_large: "That document is too big to read. Send just the pages you need, or a screenshot.",
  no_events_found:
    "No matching events were found. Try a clearer photo, or say more about who it’s for and which dates you want.",
  model_error: UNREADABLE,
  timeout: "Reading it took too long, so it stopped. Nothing was added. Try fewer pages at a time.",
};

/** Why a job failed and what to do instead. */
export function jobErrorText(error: CalendarImport["error"]): string {
  if (error === undefined) return UNREADABLE;
  // The one the server explains itself: the reader could not be started.
  if (error.code === "not_configured") return error.message;
  return JOB_ERRORS[error.code] ?? UNREADABLE;
}

/** Why a request failed, in plain words, for a sentence that already said what did not happen. */
export function requestErrorText(err: unknown): string {
  if (!(err instanceof ApiError)) return "The server couldn’t be reached. Check your connection.";
  if (err.code === "no_answer") return "No answer came back. Check your connection.";
  if (err.code === "upload_rejected") return "Something went wrong on the way.";
  if (err.code === "upload_missing") return "Not all of them arrived.";
  if (err.status === 403) return "Only adults can import a calendar. Ask a grown-up to do this part.";
  if (err.status === 404) return "That import is no longer there.";
  if (err.status === 409) return "This import has changed since you opened it.";
  if (err.status === 422) return "The server didn’t accept it. Try a different file or a shorter note.";
  if (err.status === 429) {
    // API Gateway's own throttle is also a 429, but with no error envelope.
    return err.code === "http_error"
      ? "Too busy right now. Try again in a minute."
      : "Your family has reached today’s limit for calendar imports. Try again tomorrow.";
  }
  if (err.code === "not_configured") return err.message; // Written for this screen, like the daily budget's.
  return "Something went wrong.";
}

/** "3.5 MB". Binary megabytes, to match the limits the server sends. */
export function megabytes(bytes: number): string {
  return `${Number((bytes / (1024 * 1024)).toFixed(1))} MB`;
}
