import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";

import { ApiError, usingFixture } from "../api";
import { formatMonthDay, formatWeekdayLong } from "../lib/format";
import { leftoverPortions, leftoverText } from "../meals/format";
import {
  EATERS_MAX,
  NOTE_MAX,
  SERVINGS_MAX,
  TITLE_MAX,
  type Meal,
  type MealKind,
  type MealPatch,
  type SetMealBody,
} from "../meals/types";
import type { MealsState } from "../meals/useMeals";
import "./phone-meals.css";

interface MealSheetProps {
  date: string;
  dinners: MealsState;
  onClose: () => void;
}

interface Form {
  title: string;
  kind: MealKind;
  servings: string;
  eaters: string;
  note: string;
}

/** The form as the API would store it. */
interface Values {
  title: string;
  kind: MealKind;
  servings: number | null;
  eaters: number | null;
  note: string | null;
}

const FOCUSABLE = "button:not([disabled]), input, textarea";

const KINDS: readonly { kind: MealKind; label: string }[] = [
  { kind: "fresh", label: "Fresh" },
  { kind: "leftover", label: "Leftovers" },
];

function toForm(meal: Meal | undefined): Form {
  return {
    title: meal?.title ?? "",
    kind: meal?.kind ?? "fresh",
    servings: meal?.servings?.toString() ?? "",
    eaters: meal?.eaters?.toString() ?? "",
    note: meal?.note ?? "",
  };
}

const toNumber = (text: string): number | null => (text === "" ? null : Number(text));
const inRange = (value: number | null, max: number) => value === null || (value >= 1 && value <= max);

function toValues(form: Form): Values {
  const note = form.note.trim();
  return {
    title: form.title.trim(),
    kind: form.kind,
    servings: toNumber(form.servings),
    eaters: toNumber(form.eaters),
    note: note.length === 0 ? null : note,
  };
}

function toBody(date: string, values: Values): SetMealBody {
  return {
    date,
    title: values.title,
    kind: values.kind,
    ...(values.servings !== null ? { servings: values.servings } : {}),
    ...(values.eaters !== null ? { eaters: values.eaters } : {}),
    ...(values.note !== null ? { note: values.note } : {}),
  };
}

/** Only what this person changed, so an edit made elsewhere meanwhile survives. */
function toPatch(meal: Meal, values: Values): MealPatch {
  const patch: MealPatch = {};
  if (values.title !== meal.title) patch.title = values.title;
  if (values.kind !== meal.kind) patch.kind = values.kind;
  if (values.servings !== meal.servings) patch.servings = values.servings;
  if (values.eaters !== meal.eaters) patch.eaters = values.eaters;
  if (values.note !== meal.note) patch.note = values.note;
  // The link to the day it came from is allowed on leftovers only, and while it
  // is there it names the line: a new title would not show.
  if (meal.leftoverFrom !== null && (values.kind === "fresh" || patch.title !== undefined)) {
    patch.leftoverFrom = null;
  }
  return patch;
}

function problemText(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Only the adults in the family can change dinner.";
    if (err.status === 404) return "Someone else removed this dinner. Save again to put it back.";
    if (err.status === 400 || err.status === 422) {
      return "The calendar didn’t accept that. Check what you typed and try again.";
    }
    return "Something went wrong, so the change may not be saved. Try again.";
  }
  return "Couldn’t reach the calendar. Check your connection and try again.";
}

/**
 * One day's dinner: plan it, change it, take it off. Covers the whole shell
 * like the feedback form; `PhoneApp` makes everything behind it inert.
 *
 * What it opened with is what a change is measured against, whatever a refresh
 * brings in behind it.
 */
export function MealSheet({ date, dinners, onClose }: MealSheetProps) {
  const [saved, setSaved] = useState(() => dinners.meals.get(date));
  const [form, setForm] = useState(() => toForm(saved));
  const [phase, setPhase] = useState<"editing" | "sending" | "failed">("editing");
  const [problem, setProblem] = useState<string | null>(null);
  const id = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const titleRef = useRef<HTMLInputElement>(null);
  const saveRef = useRef<HTMLButtonElement>(null);
  const opening = useRef(true);
  // Closing does not stop a write; the agenda shows what became of it.
  const open = useRef(true);

  const sending = phase === "sending";
  const values = toValues(form);
  const valid = values.title.length > 0 && inRange(values.servings, SERVINGS_MAX) && inRange(values.eaters, EATERS_MAX);
  const portions = !valid
    ? null
    : saved !== undefined && values.servings === saved.servings && values.eaters === saved.eaters
      ? saved.leftoverPortions
      : leftoverPortions(values.servings, values.eaters);

  // Focus never falls out of the sheet: Save and Remove disable themselves when
  // pressed. A layout effect, so the first focus is still inside the opening
  // tap (iOS brings the keyboard up only then). An existing dinner opens
  // without the keyboard: the change may well be a tap on Leftovers.
  useLayoutEffect(() => {
    if (opening.current && titleRef.current?.value === "") titleRef.current.focus();
    else if (phase === "failed") saveRef.current?.focus();
    else dialogRef.current?.focus();
    opening.current = false;
  }, [phase]);

  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);

  const closeRef = useRef(onClose);
  useEffect(() => {
    closeRef.current = onClose;
  });

  // On the document and in the capture phase, for the reasons in FeedbackSheet.
  useEffect(() => {
    const onEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing) return;
      event.preventDefault();
      event.stopPropagation();
      closeRef.current();
    };
    document.addEventListener("keydown", onEscape, true);
    return () => document.removeEventListener("keydown", onEscape, true);
  }, []);

  const onKeyDown = (event: ReactKeyboardEvent<HTMLElement>) => {
    if (event.key !== "Tab") return;
    const dialog = dialogRef.current;
    if (dialog === null) return;
    const items = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE));
    const first = items[0];
    const last = items[items.length - 1];
    if (first === undefined || last === undefined) return;
    const active = document.activeElement;
    if (event.shiftKey && (active === first || active === dialog)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  const edit = (change: Partial<Form>) => {
    if (sending) return;
    setForm((prev) => ({ ...prev, ...change }));
  };

  const run = async (write: () => Promise<void>) => {
    setPhase("sending");
    setProblem(null);
    try {
      await write();
      if (open.current) closeRef.current();
    } catch (err) {
      if (!open.current) return;
      // Nothing left to change: the next Save creates it again.
      if (err instanceof ApiError && err.status === 404) setSaved(undefined);
      setProblem(problemText(err));
      setPhase("failed");
    }
  };

  const save = (event: FormEvent) => {
    event.preventDefault();
    if (sending || !valid) return;
    if (saved === undefined) {
      void run(() => dinners.set(toBody(date, values)));
      return;
    }
    const patch = toPatch(saved, values);
    if (Object.keys(patch).length === 0) onClose();
    else void run(() => dinners.patch(date, patch));
  };

  const remove = () =>
    run(async () => {
      try {
        await dinners.remove(date);
      } catch (err) {
        // Already gone is what was asked for.
        if (!(err instanceof ApiError && err.status === 404)) throw err;
      }
    });

  const count = (key: "servings" | "eaters", label: string, max: number) => {
    const bad = !inRange(values[key], max);
    return (
      <div className="ph-meal__count">
        <label className="ph-meal__label" htmlFor={`${id}-${key}`}>
          {label}
        </label>
        <input
          id={`${id}-${key}`}
          className="ph-meal__field"
          type="text"
          inputMode="numeric"
          autoComplete="off"
          maxLength={2}
          value={form[key]}
          readOnly={sending}
          aria-invalid={bad}
          aria-describedby={bad ? `${id}-${key}-hint` : undefined}
          onChange={(event) => edit({ [key]: event.target.value.replace(/\D/g, "") })}
        />
        {bad ? (
          <p className="ph-meal__hint ph-meal__hint--bad" id={`${id}-${key}-hint`}>
            From 1 to {max}
          </p>
        ) : null}
      </div>
    );
  };

  return (
    <div
      className="ph-meal"
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby={`${id}-heading`}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <form className="ph-meal__form" onSubmit={save} autoComplete="off">
        <div className="ph-meal__bar">
          <button type="button" className="ph-btn ph-meal__cancel" onClick={onClose}>
            {sending ? "Close" : "Cancel"}
          </button>
          <h2 className="ph-meal__title" id={`${id}-heading`}>
            Dinner
          </h2>
          <button type="submit" ref={saveRef} className="ph-meal__save" disabled={sending || !valid}>
            Save
          </button>
        </div>

        <div className="ph-meal__body">
          {/* Always mounted, so a change of text is announced. */}
          <p className={`ph-meal__status ph-meal__status--${phase}`} role="status">
            {sending ? "Saving…" : (problem ?? "")}
          </p>
          <p className="ph-meal__day">
            {formatWeekdayLong(date)}, {formatMonthDay(date)}
            {usingFixture ? " (Sample data: kept until you reload.)" : ""}
          </p>

          <label className="ph-meal__label" htmlFor={`${id}-title`}>
            What’s for dinner?
          </label>
          <input
            id={`${id}-title`}
            ref={titleRef}
            className="ph-meal__field"
            type="text"
            value={form.title}
            maxLength={TITLE_MAX}
            readOnly={sending}
            autoCapitalize="sentences"
            onChange={(event) => edit({ title: event.target.value })}
          />

          <div className="ph-meal__kinds" role="radiogroup" aria-label="Fresh or leftovers">
            {KINDS.map(({ kind, label }) => (
              <label key={kind} className="ph-meal__kind">
                <input
                  type="radio"
                  name={`${id}-kind`}
                  checked={form.kind === kind}
                  onChange={() => edit({ kind })}
                />
                <span>{label}</span>
              </label>
            ))}
          </div>

          <div className="ph-meal__counts">
            {count("servings", "Servings", SERVINGS_MAX)}
            {count("eaters", "People eating", EATERS_MAX)}
          </div>
          <p className="ph-meal__left" aria-live="polite">
            {portions === null ? "" : leftoverText(portions)}
          </p>

          <label className="ph-meal__label" htmlFor={`${id}-note`}>
            Note
          </label>
          <textarea
            id={`${id}-note`}
            className="ph-meal__field ph-meal__note"
            value={form.note}
            maxLength={NOTE_MAX}
            readOnly={sending}
            rows={2}
            onChange={(event) => edit({ note: event.target.value })}
          />

          {saved !== undefined ? (
            <button type="button" className="ph-btn ph-meal__remove" disabled={sending} onClick={() => void remove()}>
              Remove
            </button>
          ) : null}
        </div>
      </form>
    </div>
  );
}
