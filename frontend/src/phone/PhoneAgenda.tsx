import { useMemo } from "react";

import { DayView } from "../components/DayView";
import type { AgendaState } from "../hooks/useAgenda";
import { daySpan, type MemberIndex } from "../lib/agenda";
import { addDays, formatMonthDay, formatWeekdayLong, formatWeekdayShort } from "../lib/format";
import type { MealsState } from "../meals/useMeals";
import { MealLine } from "./MealLine";

const DAYS = 7;

interface PhoneAgendaProps {
  agenda: AgendaState;
  members: MemberIndex;
  today: string;
  onCompleteRoutine: (routineId: string) => void;
  dinners: MealsState;
  /** Opens the dinner sheet for a day. Absent when this person may only read the plan. */
  onEditDinner?: (date: string) => void;
}

function heading(date: string, today: string): string {
  if (date === today) return `Today · ${formatWeekdayShort(date)}, ${formatMonthDay(date)}`;
  if (date === addDays(today, 1)) return `Tomorrow · ${formatWeekdayShort(date)}, ${formatMonthDay(date)}`;
  return `${formatWeekdayLong(date)}, ${formatMonthDay(date)}`;
}

/**
 * The week as one scrolling list: today, tomorrow, then five more days, each
 * under a heading that sticks while its rows scroll by.
 *
 * The rows are the kitchen display's own components, so the relevance tiers
 * behave identically: T1 full strength, T2 dimmed, T3 a busy band with its
 * count that expands on tap, routine due rows tap-to-complete. Only the CSS
 * re-flows them (`.phone .ph-agenda .row` in phone.css).
 */
export function PhoneAgenda({ agenda, members, today, onCompleteRoutine, dinners, onEditDinner }: PhoneAgendaProps) {
  const { data, status, error, stale, reload } = agenda;
  const days = useMemo(() => (data === null ? [] : daySpan(data, today, DAYS)), [data, today]);

  if (data === null) {
    return (
      <div className="ph-agenda">
        {status === "loading" ? (
          <p className="ph-agenda__note" role="status">
            Loading the week…
          </p>
        ) : (
          <div className="ph-agenda__error" role="alert">
            <p className="ph-agenda__note">Can’t reach the calendar.</p>
            {error !== null ? <p className="ph-agenda__detail">{error}</p> : null}
            <button type="button" className="ph-btn" onClick={reload}>
              Try again
            </button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="ph-agenda">
      {stale ? (
        <div className="ph-agenda__stale">
          <p>Couldn’t refresh. Showing the last update.</p>
          <button type="button" className="ph-btn ph-btn--small" onClick={reload}>
            Try again
          </button>
        </div>
      ) : null}
      {days.map((day) => (
        <DayView
          key={day.date}
          day={day}
          members={members}
          heading={heading(day.date, today)}
          onCompleteRoutine={onCompleteRoutine}
          dinner={
            <MealLine
              date={day.date}
              dinners={dinners}
              {...(onEditDinner !== undefined ? { onEdit: onEditDinner } : {})}
            />
          }
        />
      ))}
    </div>
  );
}
