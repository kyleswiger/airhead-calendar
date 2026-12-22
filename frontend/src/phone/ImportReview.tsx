import {
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";

import { MemberTag } from "../components/MemberTag";
import type { MemberIndex } from "../lib/agenda";
import type { ImportDraft, ImportSource } from "../types";
import { draftMonths, draftWhen, events } from "./importFormat";
import {
  addDrafts,
  discard,
  initialSelection,
  loadDrafts,
  rememberSelection,
  removeAdded,
  type ImportItem,
} from "./importJobs";
import "./phone-import.css";

interface ImportReviewProps {
  item: ImportItem;
  members: MemberIndex;
  actorId: string;
  onClose: () => void;
}

const FOCUSABLE = "button:not(:disabled), input:not(:disabled)";
const NO_DRAFTS: readonly ImportDraft[] = [];

/**
 * The proposed events, for a person to approve. Covers the whole shell;
 * `PhoneApp` makes everything behind it inert.
 *
 * Closing it stops nothing: a batch that is being added carries on, and the
 * card in the conversation shows how far it got.
 */
export function ImportReview({ item, members, actorId, onClose }: ImportReviewProps) {
  const { key, job, activity, problem, unsure } = item;
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const addRef = useRef<HTMLButtonElement>(null);
  const keepRef = useRef<HTMLButtonElement>(null);
  const [askDiscard, setAskDiscard] = useState(false);

  const drafts = job?.drafts;
  const loaded = drafts !== undefined;
  const months = useMemo(() => draftMonths(drafts ?? NO_DRAFTS), [drafts]);

  // Null until the first tick: the drafts, and with them the defaults, may arrive after the sheet.
  const [ticked, setTicked] = useState<ReadonlySet<string> | null>(null);
  const selection = ticked ?? initialSelection(item);
  const selectionRef = useRef(selection);
  useLayoutEffect(() => {
    selectionRef.current = selection;
  });
  const select = useCallback(
    (next: ReadonlySet<string>) => {
      rememberSelection(key, next);
      setTicked(next);
    },
    [key],
  );
  const onToggle = useCallback(
    (draftId: string, on: boolean) => {
      const next = new Set(selectionRef.current);
      if (on) next.add(draftId);
      else next.delete(draftId);
      select(next);
    },
    [select],
  );

  const open = months.flatMap((month) => month.drafts).filter((draft) => draft.eventId === undefined);
  const chosen = open.filter((draft) => selection.has(draft.draftId));

  const closeRef = useRef(onClose);
  useEffect(() => {
    closeRef.current = onClose;
  });

  // Discarded, or taken over by another phone: there is nothing left to review.
  const status = job?.status;
  const over = status !== undefined && status !== "ready" && status !== "applied";
  useEffect(() => {
    if (over) closeRef.current();
    else if (!loaded) void loadDrafts(key);
  }, [key, over, loaded]);

  // The pressed button disables itself or goes away, which would drop focus on <body>.
  const busy = activity !== null;
  useLayoutEffect(() => {
    if (busy) dialogRef.current?.focus();
    else if (problem !== null && addRef.current !== null && !addRef.current.disabled) addRef.current.focus();
    else if (!(dialogRef.current?.contains(document.activeElement) ?? false)) dialogRef.current?.focus();
  }, [busy, problem]);
  useLayoutEffect(() => {
    if (askDiscard) keepRef.current?.focus();
  }, [askDiscard]);

  useEffect(() => {
    const onEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape") return;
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

  const add = async () => {
    select(selection);
    const ok = await addDrafts(
      key,
      chosen.map((draft) => draft.draftId),
      actorId,
    );
    if (ok) closeRef.current();
  };

  const undo = () => {
    void removeAdded(key, actorId);
    onClose(); // The card shows how it goes.
  };

  const confirmDiscard = () => {
    setAskDiscard(false);
    void discard(key, actorId); // Closes through `over`; a failure is shown here.
  };

  const leave = () => {
    dialogRef.current?.focus();
    setAskDiscard(false);
  };

  return (
    <div
      className="ph-review"
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <div className="ph-review__bar">
        <button type="button" className="ph-btn ph-review__close" onClick={onClose}>
          Close
        </button>
        <h2 className="ph-review__heading" id={titleId}>
          Review events
        </h2>
        {/* Not while events may be out there: discarding would leave them, with no undo. */}
        {status === "ready" && loaded && unsure === null ? (
          <button
            type="button"
            className="ph-review__discard"
            disabled={busy || askDiscard}
            onClick={() => setAskDiscard(true)}
          >
            Discard
          </button>
        ) : null}
      </div>

      <div className="ph-review__body">
        {job?.summary !== undefined ? <p className="ph-review__summary">{job.summary}</p> : null}
        {job !== null && job.sources.length > 0 ? (
          <ul className="ph-review__sources" aria-label="What was read">
            {job.sources.map((source, index) => (
              <SourceLine key={index} source={source} />
            ))}
          </ul>
        ) : null}

        {!loaded ? (
          problem !== null ? (
            <button type="button" className="ph-btn" onClick={() => void loadDrafts(key)}>
              Try again
            </button>
          ) : (
            <p className="ph-review__loading">Loading the list…</p>
          )
        ) : (
          // One attribute stops 300 checkboxes without touching their rows.
          <fieldset className="ph-review__list" disabled={busy}>
            <legend className="sr-only">Events to add</legend>
            {open.length > 0 ? (
              <div className="ph-review__tools">
                <p>
                  {chosen.length} of {open.length} selected
                </p>
                <button
                  type="button"
                  className="ph-btn ph-btn--small"
                  aria-label="Select all"
                  disabled={chosen.length === open.length}
                  onClick={() => select(new Set(open.map((draft) => draft.draftId)))}
                >
                  All
                </button>
                <button
                  type="button"
                  className="ph-btn ph-btn--small"
                  aria-label="Select none"
                  disabled={chosen.length === 0}
                  onClick={() => select(new Set())}
                >
                  None
                </button>
              </div>
            ) : (
              <p className="ph-review__all">All of these are on your calendar.</p>
            )}
            {months.map((month) => (
              <section key={month.key} aria-label={month.label}>
                <h3 className="ph-review__month">{month.label}</h3>
                <ul className="ph-review__rows">
                  {month.drafts.map((draft) => (
                    <DraftRow
                      key={draft.draftId}
                      draft={draft}
                      members={members}
                      checked={draft.eventId === undefined && selection.has(draft.draftId)}
                      onToggle={onToggle}
                    />
                  ))}
                </ul>
              </section>
            ))}
          </fieldset>
        )}
      </div>

      <div className="ph-review__foot">
        {/* Always mounted, so progress and a failure are announced. */}
        <p className={`ph-review__status${problem !== null ? " ph-review__status--failed" : ""}`} role="status">
          {activity?.kind === "adding"
            ? `Adding ${activity.done} of ${activity.total}…`
            : activity?.kind === "discarding"
              ? "Discarding…"
              : (problem ?? "")}
        </p>
        {activity?.kind === "adding" ? (
          <progress className="ph-review__progress" max={activity.total} value={activity.done} aria-hidden="true" />
        ) : null}
        {askDiscard ? (
          <div className="ph-review__ask" role="group" aria-label="Discard this import?">
            <p>Discard this import? None of these events will be added.</p>
            <button type="button" ref={keepRef} className="ph-btn" onClick={leave}>
              Keep it
            </button>
            <button type="button" className="ph-btn ph-review__yes" onClick={confirmDiscard}>
              Discard it
            </button>
          </div>
        ) : open.length > 0 ? (
          <div className="ph-review__do">
            {unsure !== null ? (
              <button type="button" className="ph-btn ph-review__undo" disabled={busy} onClick={undo}>
                Undo
              </button>
            ) : null}
            <button
              type="button"
              ref={addRef}
              className="ph-review__add"
              disabled={busy || chosen.length === 0}
              onClick={() => void add()}
            >
              {chosen.length === 0
                ? "Nothing selected"
                : `${unsure !== null ? "Try again with" : "Add"} ${events(chosen.length)}`}
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

const SOURCE_WORDS: Readonly<Record<ImportSource["status"], string>> = {
  ok: "Read",
  pending: "Not read yet:",
  failed: "Couldn’t read",
  skipped: "Skipped",
};

function SourceLine({ source }: { source: ImportSource }) {
  return (
    <li className={`ph-review__source ph-review__source--${source.status}`}>
      {SOURCE_WORDS[source.status]} <span className="ph-review__label">{source.label}</span>
      {source.detail !== undefined ? `. ${source.detail}` : ""}
    </li>
  );
}

interface DraftRowProps {
  draft: ImportDraft;
  members: MemberIndex;
  checked: boolean;
  onToggle: (draftId: string, on: boolean) => void;
}

/** Memoised: ticking one of 300 rows re-renders that row. */
const DraftRow = memo(function DraftRow({ draft, members, checked, onToggle }: DraftRowProps) {
  const added = draft.eventId !== undefined;
  // Someone who has left the roster has no name to show.
  const who = draft.involves.flatMap((id) => members.get(id) ?? []);
  return (
    <li className="ph-draft">
      <label className="ph-draft__label">
        <input
          type="checkbox"
          className="ph-draft__box"
          checked={checked}
          disabled={added}
          onChange={(event) => onToggle(draft.draftId, event.target.checked)}
        />
        <span className="ph-draft__body">
          <span className="ph-draft__title">{draft.title}</span>
          <span className="ph-draft__when">{draftWhen(draft)}</span>
          {draft.location !== undefined ? <span className="ph-draft__quiet">{draft.location}</span> : null}
          {draft.note !== undefined ? <span className="ph-draft__quiet">{draft.note}</span> : null}
          <span className="ph-draft__tags">
            {who.map((member) => (
              <MemberTag key={member.memberId} member={member} size="small" />
            ))}
            {added ? <span className="ph-draft__badge ph-draft__badge--added">Added</span> : null}
            {!added && draft.duplicateOfEventId !== undefined ? (
              <span className="ph-draft__badge">Already on your calendar</span>
            ) : null}
            {draft.confidence === "low" ? (
              <span className="ph-draft__badge ph-draft__badge--unsure">Not sure about this one</span>
            ) : null}
          </span>
        </span>
      </label>
    </li>
  );
});
