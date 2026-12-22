/**
 * The fixture-mode stand-in for the calendar import API
 * (`docs/IMPORT-CONTRACT.md`): one invented school calendar for Riley, whatever
 * is attached. No file is read and nothing persists; a reload forgets it all.
 *
 * It keeps the server's shapes and order of events, including drafts that are
 * already on the sample calendar and one the "reader" was unsure about.
 */

import { addDays, daysBetween, todayIsoDate } from "../lib/format";
import type {
  ApplyImportResult,
  CalendarImport,
  CreatedImport,
  CreateImportBody,
  EventRow,
  ImportConfig,
  ImportDraft,
  UndoImportResult,
} from "../types";

export const FIXTURE_IMPORT_CONFIG: ImportConfig = {
  enabled: true,
  maxUrls: 5,
  maxFiles: 5,
  maxPdfBytes: 8 * 1024 * 1024,
  maxImageBytes: 3_500_000,
  accept: ["application/pdf", "image/jpeg", "image/png", "image/webp", "image/gif"],
  dailyCap: 10,
};

const UPLOAD_MS = 300;
const READING_MS = 1_500;
const WRITE_MS = 300;

const RILEY = "mem_riley";
const SAM = "mem_sam";

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

type Sample = Partial<ImportDraft> & { title: string; startDate: string };

function sampleDrafts(today: string, sourceLabel: string): ImportDraft[] {
  // Weekdays matter in a school calendar, so dates count from this week's Monday.
  const monday = addDays(today, -(daysBetween("2024-01-01", today) % 7));
  const day = (week: number, weekday: number) => addDays(monday, week * 7 + weekday);
  const samples: Sample[] = [
    { title: "School picture day", startDate: addDays(today, 1), duplicateOfEventId: "evt_picture_day" },
    { title: "Chess club trip forms due", startDate: addDays(today, 2) },
    { title: "Chess club tournament", startDate: day(1, 3), startTime: "18:30", endTime: "19:45", location: "Auditorium", involves: [RILEY, SAM], tier: "T1" },
    { title: "No school: teacher work day", startDate: day(2, 0) },
    { title: "Orchestra sectionals", startDate: day(2, 2), startTime: "15:15", endTime: "16:30", location: "Orchestra room" },
    { title: "End of the quarter", startDate: day(4, 4) },
    { title: "Parent-teacher conferences", startDate: day(5, 3), startTime: "16:00", endTime: "19:00", involves: [SAM], tier: "T1" },
    { title: "School closed: long weekend", startDate: day(8, 2), endDate: day(8, 4), tier: "T1" },
    { title: "Orchestra concert", startDate: day(10, 1), startTime: "19:00", location: "Main gym", involves: [RILEY, SAM], tier: "T1" },
    { title: "School break", startDate: day(12, 0), endDate: day(13, 4), tier: "T1" },
    { title: "Solo and ensemble festival", startDate: day(17, 5), confidence: "low", note: "The photo cuts off this row, so the date may be a week out." },
    { title: "Spirit week", startDate: day(26, 0), endDate: day(26, 4) },
    { title: "Last day of school", startDate: day(35, 3), note: "Early dismissal", tier: "T1" },
  ];
  return samples.map((sample, i) => ({
    draftId: `d_fixture${i}`,
    allDay: sample.startTime === undefined,
    involves: [RILEY],
    tier: "T2",
    confidence: "high",
    sourceLabel,
    selectedByDefault: sample.duplicateOfEventId === undefined && sample.confidence !== "low",
    ...sample,
  }));
}

const STORE = new Map<string, CalendarImport>();
let seq = 0;

/** A copy with the counts worked out, as every answer from the server has them. */
function out(job: CalendarImport): CalendarImport {
  const drafts = job.drafts ?? [];
  return {
    ...job,
    sources: job.sources.map((source) => ({ ...source })),
    ...(job.drafts !== undefined ? { drafts: drafts.map((draft) => ({ ...draft })) } : {}),
    counts: { drafts: drafts.length, applied: drafts.filter((d) => d.eventId !== undefined).length },
  };
}

function read(job: CalendarImport): void {
  job.status = "reading";
  setTimeout(() => {
    if (job.status !== "reading") return;
    job.sources = job.sources.map((source) => ({ ...source, status: "ok" }));
    job.drafts = sampleDrafts(todayIsoDate(), job.sources[0]?.label ?? "Sample calendar");
    job.summary =
      "Sample data: Riley’s 4th-grade dates plus orchestra and chess club. Other grades and sports were left out.";
    job.status = "ready";
  }, READING_MS);
}

export function fixtureCreateImport(body: CreateImportBody, createdBy: string): CreatedImport {
  seq += 1;
  const files = body.files ?? [];
  const now = new Date().toISOString();
  const job: CalendarImport = {
    importId: `imp_fixture${seq}`,
    status: "awaiting_upload",
    createdAt: now,
    updatedAt: now,
    createdBy,
    note: body.note ?? "",
    sources: [
      ...(body.urls ?? []).map((url) => ({ kind: "url" as const, label: url, status: "pending" as const })),
      ...files.map((file) => ({ kind: "file" as const, label: file.name, status: "pending" as const })),
    ],
    counts: { drafts: 0, applied: 0 },
  };
  STORE.set(job.importId, job);
  if (files.length === 0) read(job);
  return { import: out(job), uploads: files.map((_, fileId) => ({ fileId, url: "", fields: {} })) };
}

export function fixtureUploadFile(): Promise<void> {
  return wait(UPLOAD_MS);
}

export function fixtureStartImport(id: string): CalendarImport | null {
  const job = STORE.get(id);
  if (job === undefined) return null;
  read(job);
  return out(job);
}

export function fixtureGetImport(id: string): CalendarImport | null {
  const job = STORE.get(id);
  return job === undefined ? null : out(job);
}

export function fixtureListImports(limit: number): CalendarImport[] {
  return [...STORE.values()]
    .reverse()
    .slice(0, limit)
    .map((job) => {
      const { drafts: _drafts, ...rest } = out(job);
      return rest;
    });
}

export async function fixtureApplyImport(id: string, draftIds: readonly string[]): Promise<ApplyImportResult | null> {
  await wait(WRITE_MS);
  const job = STORE.get(id);
  if (job === undefined) return null;
  const eventIds: string[] = [];
  for (const draft of job.drafts ?? []) {
    if (!draftIds.includes(draft.draftId) || draft.eventId !== undefined) continue;
    draft.eventId = `evt_${id}_${draft.draftId}`;
    eventIds.push(draft.eventId);
  }
  job.status = "applied";
  return { import: out(job), created: eventIds.length, skipped: draftIds.length - eventIds.length, eventIds };
}

export async function fixtureUndoImport(id: string): Promise<UndoImportResult | null> {
  await wait(WRITE_MS);
  const job = STORE.get(id);
  if (job === undefined) return null;
  let removed = 0;
  for (const draft of job.drafts ?? []) {
    if (draft.eventId === undefined) continue;
    delete draft.eventId;
    removed += 1;
  }
  job.status = "ready";
  return { import: out(job), removed, remaining: 0 };
}

export function fixtureDiscardImport(id: string): CalendarImport | null {
  const job = STORE.get(id);
  if (job === undefined) return null;
  job.status = "discarded";
  return out(job);
}

/** Applied drafts as agenda rows for the week from `today`, on the day they start. */
export function fixtureImportedEvents(today: string): EventRow[] {
  const rows: EventRow[] = [];
  for (const job of STORE.values()) {
    for (const draft of job.drafts ?? []) {
      const ahead = daysBetween(today, draft.startDate);
      if (draft.eventId === undefined || ahead < 0 || ahead > 6) continue;
      const base = {
        kind: "event" as const,
        eventId: draft.eventId,
        title: draft.title,
        tier: draft.tier,
        tierSource: "auto" as const,
        ownerMemberId: job.createdBy,
        memberIds: draft.involves,
        visibility: "all" as const,
        isFamily: false,
        status: "confirmed" as const,
        ...(draft.location !== undefined ? { location: draft.location } : {}),
      };
      if (draft.startTime === undefined) {
        rows.push({ ...base, allDay: true, startLocal: draft.startDate, endLocal: draft.endDate ?? draft.startDate });
      } else {
        rows.push({
          ...base,
          allDay: false,
          startLocal: `${draft.startDate}T${draft.startTime}:00`,
          ...(draft.endTime !== undefined ? { endLocal: `${draft.startDate}T${draft.endTime}:00` } : {}),
        });
      }
    }
  }
  return rows;
}
