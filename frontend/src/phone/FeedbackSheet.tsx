import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";

import { usingFixture } from "../api";
import { MemberTag } from "../components/MemberTag";
import type { Member } from "../types";
import { FEEDBACK_MAX_LENGTH, useFeedbackNote } from "./feedbackNotes";
import "./phone-feedback.css";

interface FeedbackSheetProps {
  actor: Member | undefined;
  actorId: string;
  onClose: () => void;
}

const FOCUSABLE = "button:not([disabled]), textarea";
/** Start counting down once this few characters are left. */
const HINT_BELOW = 200;

/**
 * A note to the person who looks after this deployment. Covers the whole
 * shell; `PhoneApp` makes everything behind it inert.
 *
 * Send sits in the top bar with Cancel, not under the field: whatever the
 * keyboard leaves of the screen, the top of it is always visible.
 *
 * Closing mid-send does not recall the note. The result waits in
 * `feedbackNotes.ts` and is shown the next time the form opens.
 */
export function FeedbackSheet({ actor, actorId, onClose }: FeedbackSheetProps) {
  const { note, edit, send, settle } = useFeedbackNote(actorId);
  const { text, phase, problem } = note;
  const titleId = useId();
  const statusId = useId();
  const hintId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const fieldRef = useRef<HTMLTextAreaElement>(null);
  const sendRef = useRef<HTMLButtonElement>(null);
  const doneRef = useRef<HTMLButtonElement>(null);
  const opening = useRef(true);

  // Focus never falls out of the sheet: Send disables itself when pressed and
  // the field goes away on success, and either would drop focus on <body>.
  // A layout effect, so the first focus is still inside the opening tap (iOS
  // brings the keyboard up only then).
  useLayoutEffect(() => {
    const field = fieldRef.current;
    if (phase === "sent") {
      doneRef.current?.focus();
    } else if (opening.current && field !== null) {
      field.focus();
      field.setSelectionRange(field.value.length, field.value.length);
    } else if (document.activeElement !== field) {
      (phase === "sending" ? dialogRef : sendRef).current?.focus();
    }
    opening.current = false;
  }, [phase]);

  const close = () => {
    settle();
    onClose();
  };
  const closeRef = useRef(close);
  useEffect(() => {
    closeRef.current = close;
  });

  // On the document and in the capture phase: focus may be on <body>, and the
  // routines panel behind this has an Escape handler of its own.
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

  const submit = (event: FormEvent) => {
    event.preventDefault();
    send();
  };

  const sent = phase === "sent";
  const sending = phase === "sending";
  const left = FEEDBACK_MAX_LENGTH - text.length;
  const status = sent ? "Sent. Thank you." : sending ? "Sending…" : (problem ?? "");

  return (
    <div
      className="ph-fb"
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <form className="ph-fb__form" onSubmit={submit}>
        <div className="ph-fb__bar">
          {sent ? null : (
            <button type="button" className="ph-btn ph-fb__cancel" onClick={close}>
              {sending ? "Close" : "Cancel"}
            </button>
          )}
          <h2 className="ph-fb__title" id={titleId}>
            Feedback
          </h2>
          {sent ? null : (
            <button
              type="submit"
              ref={sendRef}
              className="ph-fb__send"
              disabled={sending || text.trim().length === 0}
              // Keep the keyboard up: on a failure the person carries on typing.
              onMouseDown={(event) => event.preventDefault()}
            >
              Send
            </button>
          )}
        </div>

        <div className="ph-fb__body">
          {/* Always mounted, so a change of text is announced. */}
          <p
            className={`ph-fb__status ph-fb__status--${phase}`}
            id={statusId}
            role="status"
          >
            {status}
          </p>

          {sent ? null : (
            <>
              <p className="ph-fb__about">
                This goes to the person who looks after Airhead for your family.
                {usingFixture ? " (Sample data: nothing is really sent.)" : ""}
              </p>
              <p className="ph-fb__from">
                <span>Sending as</span> <MemberTag member={actor} fallbackId="the person using this phone" size="small" />
              </p>
              <label className="ph-fb__label" htmlFor="ph-feedback-text">
                Your note
              </label>
              <textarea
                id="ph-feedback-text"
                ref={fieldRef}
                className="ph-fb__field"
                value={text}
                maxLength={FEEDBACK_MAX_LENGTH}
                readOnly={sending}
                placeholder="An idea, a problem, or a question"
                autoCapitalize="sentences"
                aria-describedby={hintId}
                onChange={(event) => edit(event.target.value)}
              />
              <p className="ph-fb__hint" id={hintId}>
                {left <= HINT_BELOW ? `${left} ${left === 1 ? "character" : "characters"} left` : ""}
              </p>
            </>
          )}

          {sent ? (
            <button type="button" ref={doneRef} className="ph-btn" aria-describedby={statusId} onClick={close}>
              Close
            </button>
          ) : null}
        </div>
      </form>
    </div>
  );
}
