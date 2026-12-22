/**
 * Hand-written mirror of `docs/M1-CONTRACT.md`.
 *
 * Two rules from the contract shape everything here:
 *  1. Unknown fields are additive - the display ignores what it doesn't know,
 *     so these types are a *subset* of the wire, never an exhaustive one.
 *  2. `startLocal` / `endLocal` are floating household-local wall-clock strings
 *     ("2026-08-04T16:00:00"). They are NOT instants. Never hand one to `new
 *     Date()` for arithmetic - see `src/lib/format.ts`.
 */

export type Tier = "T1" | "T2" | "T3";
export type TierSource = "auto" | "human";
export type MemberRole = "adult" | "minor";
export type Visibility = "all" | "adults";
/** A `proposed` event is a minor's suggestion awaiting an adult's confirmation. */
export type EventStatus = "proposed" | "confirmed";

export interface Member {
  memberId: string;
  displayName: string;
  role: MemberRole;
  /** Hex. Identity is never carried by color alone - the name label rides along. */
  color: string;
}

export interface AgendaRangeInfo {
  /** YYYY-MM-DD, inclusive, household-local. */
  start: string;
  /** YYYY-MM-DD, inclusive. */
  end: string;
  /** Household IANA zone. Informational only; the browser does no math with it. */
  tz: string;
}

interface EventRowBase {
  kind: "event";
  eventId: string;
  title: string;
  tier: Tier;
  tierSource: TierSource;
  ownerMemberId: string;
  /**
   * Deduped set of owner + involves, already ordered to match the roster order
   * in `members`. Use it directly - re-sorting would only desynchronise the
   * label order from the color order.
   */
  memberIds: string[];
  location?: string;
  visibility: Visibility;
  /** memberIds.length > 1 && tier === "T1" - drives the FAMILY chip. */
  isFamily: boolean;
  /**
   * "proposed" until an adult confirms (issue #4). The display must never show
   * a proposal as settled - it renders with an explicit PROPOSED chip.
   */
  status: EventStatus;
  occurrenceId?: string;
  /** True instant. Present for ordering/debug; the display never positions with it. */
  startUtc?: string;
  /**
   * Set when this row is the due event a routine owns (`docs/ROUTINES-CONTRACT.md`).
   * Drives the DUE chip and tap-to-complete; the display never computes the date.
   */
  routineId?: string;
}

/** A timed row: floating household-local datetimes, "2026-08-04T16:00:00". */
export interface TimedEventRow extends EventRowBase {
  allDay: false;
  startLocal: string;
  endLocal?: string;
}

/**
 * An all-day row: `startLocal` / `endLocal` are **bare dates**, and `endLocal`
 * is **inclusive** - the last day the event covers. A one-day all-day event
 * therefore has `startLocal === endLocal`.
 *
 * The API deliberately does not send an exclusive next-midnight end, because
 * that is the classic all-day off-by-one. The display must not "correct" it
 * with arithmetic of its own.
 */
export interface AllDayEventRow extends EventRowBase {
  allDay: true;
  /** YYYY-MM-DD */
  startLocal: string;
  /** YYYY-MM-DD, inclusive. */
  endLocal: string;
}

/**
 * Discriminated on `allDay` so the two date formats can never be confused:
 * TypeScript forces the branch before either string is read.
 */
export type EventRow = TimedEventRow | AllDayEventRow;

/**
 * The T3 collapse. Structural, not cosmetic: a day with work meetings always
 * emits one of these carrying a truthful `count`. It is never omitted and the
 * display must never hide it (PRD R6 - trust collapse is the product-killing
 * failure). Absence of a band means absence of work, which is itself
 * information the household reads.
 */
export interface BusyRow {
  kind: "busy";
  memberId: string;
  startLocal: string;
  endLocal: string;
  count: number;
  /** For the tap-to-expand inline list. */
  eventIds: string[];
}

export type AgendaRow = EventRow | BusyRow;

export interface AgendaDay {
  /** YYYY-MM-DD */
  date: string;
  rows: AgendaRow[];
}

export interface AgendaResponse {
  range: AgendaRangeInfo;
  members: Member[];
  days: AgendaDay[];
}

export function isBusyRow(row: AgendaRow): row is BusyRow {
  return row.kind === "busy";
}

export function isEventRow(row: AgendaRow): row is EventRow {
  return row.kind === "event";
}

/* ------------------------------------------------------------------ M2 -- */

/**
 * Hand-written mirror of `docs/M2-CONTRACT.md`, `POST /api/agent/turn`.
 *
 * Same two rules as above: unknown fields are ignored, and every one of these
 * is a subset of the wire. Tool names are plain strings rather than a union -
 * the tool surface grows, and a display that throws on a tool it has never
 * heard of is a display that goes dark the week a tool is added.
 */

/** The answer to a pending gate, sent back as a *new* turn. */
export interface AgentConfirmAnswer {
  callId: string;
  approved: boolean;
}

export interface AgentTurnRequest {
  message: string;
  /** Omitted to start a new conversation. */
  conversationId?: string;
  /**
   * The client's clock as an ISO *instant*. The server echoes it into the user
   * turn (never the system prompt - that would break prompt caching silently).
   */
  now: string;
  /** Household IANA zone. The browser sends it; it never computes with it. */
  tz: string;
  /** Present only when answering a pending gate. */
  confirm?: AgentConfirmAnswer;
}

/**
 * A write that was actually applied. Gated calls that were never approved do
 * not appear, so the presence of one of these is the display's cue to re-fetch.
 */
export interface AgentAction {
  tool: string;
  status: string;
  eventId?: string;
  /**
   * Free-form extra the server attaches: routine tools put the routine id
   * here, and a declined gate is `status: "error", detail: "declined"`.
   */
  detail?: string;
}

/**
 * The agent stopped and is waiting. This is the *server's* gate, not the UI's:
 * the tool refused to run and returned this instead. The only way past it is a
 * new turn carrying `confirm`.
 */
export interface PendingConfirmation {
  callId: string;
  tool: string;
  summary: string;
  eventId?: string;
}

export interface AgentUsage {
  inputTokens: number;
  outputTokens: number;
  cacheReadInputTokens: number;
}

export interface AgentTurnResponse {
  conversationId: string;
  turnId: string;
  /**
   * Populated when the turn completed. A turn either completes or stops on a
   * gate, never both - so this is "" on a gated turn and the UI renders only
   * what is actually there.
   */
  reply: string;
  actions: AgentAction[];
  /** Present iff the agent stopped on a gate. */
  pendingConfirmation?: PendingConfirmation;
  usage?: AgentUsage;
}

/* ------------------------------------------------------------ routines -- */

/**
 * Hand-written mirror of `docs/ROUTINES-CONTRACT.md`.
 *
 * Same subset-of-the-wire rule. Every date is a bare household-local
 * `YYYY-MM-DD`; the display never adds an interval to one - the server is the
 * only clock, and it sends `status` / `daysUntilDue` already worked out.
 */

export type RoutineStatus = "paused" | "unscheduled" | "overdue" | "due_soon" | "ok";
export type IntervalSource = "human" | "observed" | "catalog" | "estimated";
export type RoutineAnchor = "elapsed" | "calendar";

export interface Routine {
  routineId: string;
  /** The household's own words: "Cabin air filter — EV6". */
  name: string;
  category: string;
  ownerMemberId: string;
  /** Owner + involves, roster order - same rule as event rows. */
  memberIds: string[];
  tier: Tier;
  visibility: Visibility;
  /** Null while the routine is `unscheduled`. */
  intervalDays: number | null;
  /** Null when `intervalDays` is null; "estimated" is what earns the `est.` chip. */
  intervalSource: IntervalSource | null;
  /** One line of "why": a catalog note or the model's rationale. */
  intervalNote: string | null;
  /** 0..1, estimated only. */
  intervalConfidence: number | null;
  anchor: RoutineAnchor;
  catalogKey: string | null;
  lastDoneOn: string | null;
  dueOn: string | null;
  dueEventId: string | null;
  status: RoutineStatus;
  /** Negative when overdue, null when there is no `dueOn`. */
  daysUntilDue: number | null;
  completionCount: number;
  paused: boolean;
}

export interface Completion {
  completionId: string;
  doneOn: string;
  byMemberId: string;
  note?: string;
}

/** `POST /api/routines/estimate`. Writes nothing; catalog hit ⇒ no model call. */
export interface EstimateResponse {
  intervalDays: number | null;
  rangeDays: [number, number] | null;
  confidence: number | null;
  source: "catalog" | "estimated";
  rationale: string;
  usageDependent: boolean;
  /** Set when the model needs one more fact to do better. */
  followUpQuestion: string | null;
  catalogKey: string | null;
  category: string | null;
  anchor: RoutineAnchor;
}

/** `POST /api/routines`. `intervalDays` present ⇒ `human` unless a source is passed through. */
export interface CreateRoutineBody {
  name: string;
  category?: string;
  intervalDays?: number;
  anchor?: RoutineAnchor;
  ownerMemberId?: string;
  involves?: string[];
  tier?: Tier;
  visibility?: Visibility;
  /** Present ⇒ a first completion is recorded. */
  lastDoneOn?: string;
  dueOn?: string;
  intervalNote?: string;
  intervalConfidence?: number;
  intervalSource?: IntervalSource;
}

/** `PATCH /api/routines/{id}`. `intervalDays` here stamps `human`; `dueOn` is a snooze. */
export interface RoutinePatch {
  name?: string;
  category?: string;
  intervalDays?: number;
  anchor?: RoutineAnchor;
  involves?: string[];
  tier?: Tier;
  visibility?: Visibility;
  dueOn?: string;
  paused?: boolean;
  intervalNote?: string;
}

export interface CompleteRoutineBody {
  /** Defaults to today on the server; may not be in the future. */
  doneOn?: string;
  note?: string;
}

/* ------------------------------------------------------------ feedback -- */

/** `POST /api/feedback` (`docs/FEEDBACK-CONTRACT.md`). Family realm only. */
export interface FeedbackBody {
  /** 1 to 2000 characters after trimming. */
  text: string;
  surface?: "phone" | "kiosk";
}

export interface FeedbackReceipt {
  feedbackId: string;
  /** An instant (UTC), never a household-local date. */
  createdAt: string;
}

/* ------------------------------------------------------------- imports -- */

/**
 * Hand-written mirror of `docs/IMPORT-CONTRACT.md`. Family realm only.
 *
 * Same subset-of-the-wire rule. Draft dates and times are household-local wall
 * clock and `endDate` is inclusive: the phone formats them, never converts them.
 */

export type ImportStatus =
  | "awaiting_upload"
  | "queued"
  | "reading"
  | "ready"
  | "failed"
  | "applied"
  | "discarded";

export interface ImportConfig {
  enabled: boolean;
  maxUrls: number;
  maxFiles: number;
  maxPdfBytes: number;
  maxImageBytes: number;
  /** MIME types the upload form accepts. */
  accept: string[];
  dailyCap: number;
}

export interface ImportFileInfo {
  name: string;
  contentType: string;
  size: number;
}

/** `POST /api/imports`: at least one url or file. */
export interface CreateImportBody {
  note?: string;
  urls?: string[];
  files?: ImportFileInfo[];
  forMemberId?: string;
}

/** A presigned S3 POST for one file, in the order the files were declared. */
export interface ImportUpload {
  fileId: number;
  url: string;
  fields: Record<string, string>;
}

export interface ImportSource {
  kind: "url" | "file";
  /** The file name, or the link's host and path. */
  label: string;
  status: "pending" | "ok" | "failed" | "skipped";
  detail?: string;
}

export interface ImportDraft {
  draftId: string;
  title: string;
  allDay: boolean;
  /** YYYY-MM-DD */
  startDate: string;
  /** YYYY-MM-DD, inclusive. */
  endDate?: string;
  /** HH:MM */
  startTime?: string;
  endTime?: string;
  location?: string;
  involves: string[];
  tier: Tier;
  sourceLabel?: string;
  confidence: "high" | "medium" | "low";
  note?: string;
  /** Advisory: an event that looks the same is already on the calendar. */
  duplicateOfEventId?: string;
  /** Set once this draft is on the calendar. */
  eventId?: string;
  selectedByDefault: boolean;
}

export interface CalendarImport {
  importId: string;
  status: ImportStatus;
  createdAt: string;
  updatedAt: string;
  createdBy: string;
  forMemberId?: string;
  note: string;
  sources: ImportSource[];
  summary?: string;
  error?: { code: string; message: string };
  counts: { drafts: number; applied: number };
  /** Absent from the list route. */
  drafts?: ImportDraft[];
}

export interface CreatedImport {
  import: CalendarImport;
  /** Empty when nothing has to be uploaded; the job has then already started. */
  uploads: ImportUpload[];
}

export interface ApplyImportResult {
  import: CalendarImport;
  created: number;
  /** Drafts in the batch that were already on the calendar. */
  skipped: number;
  eventIds: string[];
}

export interface UndoImportResult {
  import: CalendarImport;
  removed: number;
  /** Events of this import still on the calendar; call again until 0. */
  remaining: number;
}
