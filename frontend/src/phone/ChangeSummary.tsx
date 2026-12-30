import type { ReactNode } from "react";

import { MemberTag } from "../components/MemberTag";
import type { AnsweredGate } from "../hooks/useAgentChat";
import type { MemberIndex } from "../lib/agenda";
import { changeVerb, isDestructive } from "../lib/agent";
import {
  addDays,
  dateParts,
  formatMonthDay,
  formatTime,
  formatTimeRange,
  formatWeekdayLong,
  formatWeekdayShort,
  todayIsoDate,
} from "../lib/format";
import type { AgentAction, EventRow } from "../types";
import { useRecordedEvent } from "./chatRecords";

interface ChangeSummaryProps {
  action: AgentAction;
  /** Unique per action of one agent entry, e.g. `e7:0`. */
  recordKey: string;
  /** The gate this turn answered, if any: the only source for what a delete removed. */
  answered?: AnsweredGate;
  members: MemberIndex;
  /** "Change this": start a message about the event with this title. It must never send. */
  onChange: (title: string) => void;
  changeDisabled: boolean;
}

/** Actions that leave a single event behind which can be changed by asking. */
const CHANGEABLE_TOOLS: ReadonlySet<string> = new Set(["create_event", "update_event"]);

/** "Today" / "Tomorrow" / "Thursday, Aug 6". Pure string work on the floating date. */
function dayLabel(isoDate: string, today: string): string {
  if (isoDate === today) return "Today";
  if (isoDate === addDays(today, 1)) return "Tomorrow";
  return `${formatWeekdayLong(isoDate)}, ${formatMonthDay(isoDate)}`;
}

function dateOf(local: string): string {
  const parts = /^\d{4}-\d{2}-\d{2}/.exec(local);
  return parts === null ? local : parts[0];
}

function whenLabel(row: EventRow): string {
  if (row.allDay) {
    if (row.endLocal.length > 0 && row.endLocal !== row.startLocal) {
      // `endLocal` is inclusive for all-day rows: the last day covered, as sent.
      return `All day, through ${formatWeekdayShort(row.endLocal)} ${formatMonthDay(row.endLocal)}`;
    }
    return "All day";
  }
  if (row.endLocal === undefined || row.endLocal.length === 0) return formatTime(row.startLocal);
  const endDate = dateOf(row.endLocal);
  if (dateParts(endDate) !== null && endDate !== dateOf(row.startLocal)) {
    return `${formatTime(row.startLocal)} – ${formatWeekdayShort(endDate)} ${formatTime(row.endLocal)}`;
  }
  return formatTimeRange(row.startLocal, row.endLocal);
}

function Plain({ verb }: { verb?: string }) {
  return (
    <p className="ph-change ph-change--plain">
      <span aria-hidden="true">✓ </span>
      {verb === undefined ? "Calendar updated" : `${verb} · Calendar updated`}
    </p>
  );
}

/** A note the agent sent to the maintainer. Not a calendar change, so there is no event to look up. */
export function NoteSent() {
  return (
    <p className="ph-change ph-change--plain">
      <span aria-hidden="true">✓ </span>
      Note sent
    </p>
  );
}

/** Changes to the speaker's task lists: one line for the turn, however many there were. */
export function ListsUpdated() {
  return (
    <p className="ph-change ph-change--plain">
      <span aria-hidden="true">✓ </span>
      Lists updated
    </p>
  );
}

/** Changes to the dinner plan: one line for the turn too. The dinners themselves are in the agenda. */
export function DinnerPlanUpdated() {
  return (
    <p className="ph-change ph-change--plain">
      <span aria-hidden="true">✓ </span>
      Dinner plan updated
    </p>
  );
}

function Card({
  verb,
  row,
  members,
  removed,
  action,
}: {
  verb: string;
  row: EventRow;
  members: MemberIndex;
  removed: boolean;
  /** What can be done next, under the details. */
  action?: ReactNode;
}) {
  const today = todayIsoDate();
  return (
    <article className={`ph-change${removed ? " ph-change--removed" : ""}`}>
      <p className="ph-change__verb">
        <span aria-hidden="true">{removed ? "✕ " : "✓ "}</span>
        {verb}
      </p>
      <p className="ph-change__title">
        {row.title}
        {row.status === "proposed" ? (
          <>
            {" "}
            <span className="chip chip--proposed ph-change__chip">Proposed</span>
          </>
        ) : null}
      </p>
      <p className="ph-change__when">
        <span>{dayLabel(dateOf(row.startLocal), today)}</span>
        <span aria-hidden="true"> · </span>
        <span>{whenLabel(row)}</span>
      </p>
      {row.memberIds.length > 0 ? (
        <p className="ph-change__who">
          {row.memberIds.map((id) => (
            <MemberTag key={id} member={members.get(id)} fallbackId={id} size="small" />
          ))}
        </p>
      ) : null}
      {row.location !== undefined && row.location.length > 0 ? (
        <p className="ph-change__where">{row.location}</p>
      ) : null}
      {action}
    </article>
  );
}

/**
 * What one applied action actually changed, as the API reports it.
 *
 * It starts as the kiosk's plain "✓ Calendar updated" and is enriched only by
 * the event row the API returns; when there is none, the plain line stays.
 * A delete cannot be looked up afterwards, so it shows the snapshot taken when
 * the gate opened, or failing that quotes the gate's own words.
 */
export function ChangeSummary({
  action,
  recordKey,
  answered,
  members,
  onChange,
  changeDisabled,
}: ChangeSummaryProps) {
  const verb = changeVerb(action.tool);
  const removed = isDestructive(action.tool);

  // The gate snapshot belongs to this action only when it is the same event.
  const gateMatches =
    answered !== undefined &&
    answered.approved &&
    (action.eventId === undefined ||
      answered.eventId === undefined ||
      answered.eventId === action.eventId);

  const key = removed
    ? gateMatches && answered.eventId !== undefined
      ? `gate:${answered.callId}`
      : null
    : action.eventId !== undefined
      ? recordKey
      : null;
  // Never look up a deleted event afterwards; only read the snapshot.
  const recorded = useRecordedEvent(key, action.eventId, !removed);

  if (recorded.state === "done" && recorded.row !== null) {
    const { title } = recorded.row;
    const next = CHANGEABLE_TOOLS.has(action.tool) ? (
      <button
        type="button"
        className="ph-change__edit"
        aria-label={`Change this: ${title}`}
        disabled={changeDisabled}
        // An open keyboard stays up: the composer keeps the focus it is about to get.
        onMouseDown={(event) => event.preventDefault()}
        onClick={() => onChange(title)}
      >
        Change this
      </button>
    ) : null;
    return <Card verb={verb} row={recorded.row} members={members} removed={removed} action={next} />;
  }
  if (removed && gateMatches && recorded.state !== "loading") {
    return (
      <article className="ph-change ph-change--removed">
        <p className="ph-change__verb">
          <span aria-hidden="true">✕ </span>
          {verb}
        </p>
        <p className="ph-change__quote">{answered.summary}</p>
      </article>
    );
  }
  return <Plain verb={removed ? verb : undefined} />;
}
