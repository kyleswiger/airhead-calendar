import { type ReactNode, useId, useRef, useState } from "react";

import { addDays, formatMonthDay, formatTime, formatWeekdayLong, formatWeekdayShort, todayIsoDate } from "../lib/format";
import { MAX_NO_SCHOOL_DATES, type ReminderSettings } from "./remindersApi";

interface RemindersSettingsProps {
  settings: ReminderSettings;
  /** Something on the card is in flight. */
  busy: boolean;
  saving: boolean;
  /** Resolves to whether it was saved. */
  onSave: (changes: Partial<ReminderSettings>) => Promise<boolean>;
  /** How the last save went. */
  children: ReactNode;
}

const MONDAY = "2024-01-01";
const WEEKDAYS = [1, 2, 3, 4, 5, 6, 7].map((iso) => {
  const date = addDays(MONDAY, iso - 1);
  return { iso, short: formatWeekdayShort(date), long: formatWeekdayLong(date) };
});

/** 06:00 to 20:45, every 15 minutes: what the server accepts. */
const TIMES = Array.from({ length: 60 }, (_, i) => {
  const minutes = 6 * 60 + i * 15;
  const value = `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
  return { value, label: formatTime(`${MONDAY}T${value}`) };
});

function dateLabel(date: string): string {
  const year = date.slice(0, 4);
  const label = `${formatWeekdayShort(date)}, ${formatMonthDay(date)}`;
  return year === todayIsoDate().slice(0, 4) ? label : `${label}, ${year}`;
}

/**
 * When reminders go out, for the whole household. Nothing is sent until Save,
 * and then only what changed, so two adults don't undo each other.
 *
 * Buttons with nothing to do are `aria-disabled`, not `disabled`: each goes
 * idle right after it is pressed, and focus would fall off the page.
 */
export function RemindersSettings({ settings, busy, saving, onSave, children }: RemindersSettingsProps) {
  const [changes, setChanges] = useState<Partial<ReminderSettings>>({});
  const [newDate, setNewDate] = useState("");
  const addRef = useRef<HTMLButtonElement>(null);
  const id = useId();
  const shown: ReminderSettings = { ...settings, ...changes };
  const dirty = Object.keys(changes).length > 0;

  const change = <K extends keyof ReminderSettings>(name: K, value: ReminderSettings[K]) => {
    setChanges((was) => {
      const next = { ...was, [name]: value };
      // Changed back: nothing to send.
      if (JSON.stringify(value) === JSON.stringify(settings[name])) delete next[name];
      return next;
    });
  };

  const toggleDay = (iso: number) => {
    const days = shown.schoolDays;
    change("schoolDays", days.includes(iso) ? days.filter((d) => d !== iso) : [...days, iso].sort((a, b) => a - b));
  };

  const full = shown.noSchoolDates.length >= MAX_NO_SCHOOL_DATES;
  const canAdd = newDate !== "" && !full;
  const addDate = () => {
    if (!canAdd) return;
    if (!shown.noSchoolDates.includes(newDate)) change("noSchoolDates", [...shown.noSchoolDates, newDate].sort());
    setNewDate("");
  };

  const save = async () => {
    if (!dirty || busy) return;
    if (await onSave(changes)) setChanges({});
  };

  return (
    <div className="ph-rem__settings" role="group" aria-labelledby={`${id}-title`}>
      <h3 className="ph-rem__title" id={`${id}-title`}>
        For the whole family
      </h3>

      <fieldset className="ph-rem__fields" disabled={saving}>
        <button
          type="button"
          role="switch"
          className="ph-rem__switch"
          aria-checked={shown.enabled}
          onClick={() => change("enabled", !shown.enabled)}
        >
          <span>Send reminders</span>
          <span className="ph-rem__switch-state" aria-hidden="true">
            {shown.enabled ? "On" : "Off"}
          </span>
        </button>

        <div className="ph-rem__field" role="group" aria-labelledby={`${id}-days`}>
          <span className="ph-rem__label" id={`${id}-days`}>
            School days
          </span>
          <div className="ph-rem__days">
            {WEEKDAYS.map(({ iso, short, long }) => (
              <button
                key={iso}
                type="button"
                className="ph-rem__day"
                aria-label={long}
                aria-pressed={shown.schoolDays.includes(iso)}
                onClick={() => toggleDay(iso)}
              >
                {short}
              </button>
            ))}
          </div>
        </div>

        <TimeField
          id={`${id}-school`}
          label="Time on school days"
          value={shown.schoolDayTime}
          onChange={(value) => change("schoolDayTime", value)}
        />
        <TimeField
          id={`${id}-other`}
          label="Time on other days"
          value={shown.otherDayTime}
          onChange={(value) => change("otherDayTime", value)}
        />

        <div className="ph-rem__field">
          <label className="ph-rem__label" htmlFor={`${id}-date`}>
            No-school dates
          </label>
          {shown.noSchoolDates.length > 0 ? (
            <ul className="ph-rem__dates" aria-label="No-school dates">
              {shown.noSchoolDates.map((date) => (
                <li key={date} className="ph-rem__date">
                  <span>{dateLabel(date)}</span>
                  <button
                    type="button"
                    className="ph-rem__remove"
                    aria-label={`Remove ${dateLabel(date)}`}
                    onClick={() => {
                      change(
                        "noSchoolDates",
                        shown.noSchoolDates.filter((d) => d !== date),
                      );
                      addRef.current?.focus(); // This button is about to go.
                    }}
                  >
                    <span aria-hidden="true">✕</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
          <div className="ph-rem__add">
            <input
              id={`${id}-date`}
              className="ph-rem__input"
              type="date"
              min={todayIsoDate()}
              value={newDate}
              onChange={(event) => setNewDate(event.target.value)}
            />
            <button
              type="button"
              className={canAdd ? "ph-btn" : "ph-btn ph-rem__idle"}
              ref={addRef}
              aria-disabled={!canAdd}
              onClick={addDate}
            >
              Add date
            </button>
          </div>
          {full ? <p className="ph-rem__text">That’s as many dates as it can keep. Remove one to add another.</p> : null}
        </div>
      </fieldset>

      {children}
      <button
        type="button"
        className={dirty && !busy ? "ph-btn ph-rem__primary" : "ph-btn ph-rem__idle"}
        aria-disabled={!dirty || busy}
        onClick={() => void save()}
      >
        {saving ? "Saving…" : "Save settings"}
      </button>
    </div>
  );
}

interface TimeFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
}

function TimeField({ id, label, value, onChange }: TimeFieldProps) {
  return (
    <div className="ph-rem__field ph-rem__field--row">
      <label className="ph-rem__label" htmlFor={id}>
        {label}
      </label>
      <select id={id} className="ph-rem__input" value={value} onChange={(event) => onChange(event.target.value)}>
        {TIMES.map((time) => (
          <option key={time.value} value={time.value}>
            {time.label}
          </option>
        ))}
      </select>
    </div>
  );
}
