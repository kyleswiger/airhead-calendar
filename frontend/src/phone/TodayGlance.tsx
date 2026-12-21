import { MemberTag } from "../components/MemberTag";
import type { AgendaState } from "../hooks/useAgenda";
import { findDay, orderedRows, type MemberIndex } from "../lib/agenda";
import { addDays, formatMonthDay, formatTime, formatTimeRange, formatWeekdayShort, pluralize } from "../lib/format";
import type { AgendaRow } from "../types";
import { isBusyRow } from "../types";

interface TodayGlanceProps {
  agenda: AgendaState;
  members: MemberIndex;
  today: string;
  now: Date;
  /** Opens the Agenda tab. */
  onOpenAgenda: () => void;
}

/** Rows shown before "+N more": enough to answer "what's on", short enough to leave room to ask. */
const MAX_ROWS = 3;

function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n);
}

/** A row whose end (or, with no end, whose start) is before `nowLocal`. All-day rows never end early. */
function isOver(row: AgendaRow, nowLocal: string): boolean {
  if (isBusyRow(row)) return row.endLocal < nowLocal;
  if (row.allDay) return false;
  return (row.endLocal ?? row.startLocal) < nowLocal;
}

function rowTime(row: AgendaRow, today: string): string {
  if (isBusyRow(row)) return formatTime(row.startLocal);
  if (row.allDay) return "All day";
  // Day two of something that started yesterday: what matters is when it ends.
  if (row.startLocal.slice(0, 10) < today && row.endLocal !== undefined) return `until ${formatTime(row.endLocal)}`;
  return formatTime(row.startLocal);
}

function GlanceRow({ row, members, today }: { row: AgendaRow; members: MemberIndex; today: string }) {
  if (isBusyRow(row)) {
    return (
      <li className="ph-glance__row ph-glance__row--busy">
        <span className="ph-glance__time">{rowTime(row, today)}</span>
        <span className="ph-glance__what">
          <span className="ph-glance__title">
            busy until {formatTime(row.endLocal)} · {pluralize(row.count, "meeting")}
          </span>
          <MemberTag member={members.get(row.memberId)} fallbackId={row.memberId} size="small" />
        </span>
      </li>
    );
  }
  return (
    <li className={`ph-glance__row ph-glance__row--${row.tier.toLowerCase()}`}>
      <span className="ph-glance__time">{rowTime(row, today)}</span>
      <span className="ph-glance__what">
        <span className="ph-glance__title">
          {row.status === "proposed" ? <span className="ph-glance__flag">Proposed · </span> : null}
          {row.routineId !== undefined ? <span className="ph-glance__flag">Due · </span> : null}
          {row.title}
        </span>
        <MemberTag member={members.get(row.ownerMemberId)} fallbackId={row.ownerMemberId} size="small" />
      </span>
    </li>
  );
}

function tomorrowLine(rows: readonly AgendaRow[]): string {
  if (rows.length === 0) return "Nothing scheduled";
  const first = rows.find((r) => !isBusyRow(r)) ?? rows[0];
  if (first === undefined) return "Nothing scheduled";
  const lead = isBusyRow(first)
    ? `busy ${formatTimeRange(first.startLocal, first.endLocal)}`
    : `${first.allDay ? "All day" : formatTime(first.startLocal)} ${first.title}`;
  const rest = rows.length - 1;
  return rest > 0 ? `${lead} · +${rest} more` : lead;
}

/**
 * "What's on today" without the grid, at the top of the conversation.
 *
 * Rows that are already over drop off, so at 8pm it shows the evening, not
 * the dentist at 9am; the count of what's done keeps it honest. Identity is
 * always the swatch *and* the name. The whole card opens the Agenda tab.
 */
export function TodayGlance({ agenda, members, today, now, onOpenAgenda }: TodayGlanceProps) {
  const { data, status } = agenda;
  const nowLocal = `${today}T${pad2(now.getHours())}:${pad2(now.getMinutes())}`;
  const tomorrow = addDays(today, 1);

  let body;
  if (data === null) {
    body = (
      <p className="ph-glance__note">
        {status === "loading" ? "Loading today…" : "Can’t reach the calendar right now."}
      </p>
    );
  } else {
    const rows = orderedRows(findDay(data, today) ?? { date: today, rows: [] }, members);
    const upcoming = rows.filter((r) => !isOver(r, nowLocal));
    const done = rows.length - upcoming.length;
    const shown = upcoming.slice(0, MAX_ROWS);
    const more = upcoming.length - shown.length;
    const nextRows = orderedRows(findDay(data, tomorrow) ?? { date: tomorrow, rows: [] }, members);
    body = (
      <>
        {rows.length === 0 ? (
          <p className="ph-glance__note">Nothing scheduled today</p>
        ) : upcoming.length === 0 ? (
          <p className="ph-glance__note">Nothing else today · {pluralize(done, "thing")} earlier</p>
        ) : (
          <ul className="ph-glance__rows">
            {shown.map((row) => (
              <GlanceRow
                key={isBusyRow(row) ? `busy-${row.memberId}-${row.startLocal}` : (row.occurrenceId ?? row.eventId)}
                row={row}
                members={members}
                today={today}
              />
            ))}
          </ul>
        )}
        {more > 0 || (done > 0 && upcoming.length > 0) ? (
          <p className="ph-glance__more">
            {more > 0 ? `+${more} more` : ""}
            {more > 0 && done > 0 ? " · " : ""}
            {done > 0 && upcoming.length > 0 ? `${done} earlier` : ""}
          </p>
        ) : null}
        <p className="ph-glance__tomorrow">
          <span className="ph-glance__tomorrow-label">Tomorrow</span> {tomorrowLine(nextRows)}
        </p>
      </>
    );
  }

  return (
    <section className="ph-glance" aria-labelledby="ph-glance-title">
      <div className="ph-glance__head">
        <h2 className="ph-glance__heading" id="ph-glance-title">
          Today <span className="ph-glance__date">{formatWeekdayShort(today)}, {formatMonthDay(today)}</span>
        </h2>
        {/* The stretched control: its ::after covers the card, so a tap anywhere opens the agenda. */}
        <button type="button" className="ph-glance__open" onClick={onOpenAgenda}>
          Agenda <span aria-hidden="true">›</span>
          <span className="sr-only">: open the agenda</span>
        </button>
      </div>
      {body}
    </section>
  );
}
