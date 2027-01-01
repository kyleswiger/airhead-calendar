import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
  type Key,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";

import { ConfirmGate } from "../components/ConfirmGate";
import { RichText } from "../components/RichText";
import type { ChatEntry } from "../hooks/useAgentChat";
import { isApplied, isListChange, isMealChange, isNoteSent, startedImport } from "../lib/agent";
import { ChangeSummary, DinnerPlanUpdated, ListsUpdated, NoteSent } from "./ChangeSummary";
import { recordEvent } from "./chatRecords";
import type { PhoneChatProps } from "./contract";
import { AgentImportCard, ImportBanner, ImportCard } from "./ImportCard";
import { AttachButton, AttachmentTray, SentFiles } from "./ImportAttach";
import { IMPORT_NOTE_MAX, useImportFiles } from "./importFiles";
import { addAgain, findImport, lastApplied, removeAdded, sendFiles } from "./importJobs";
import { MicButton, MicStatus } from "./MicButton";
import { useSpeechInput } from "./useSpeechInput";
import "./phone-chat.css";
import "./phone-import.css";

/**
 * Starters for an empty conversation. Member-agnostic on purpose, and a tap
 * only fills the composer: a wrong title sent by accident costs more than the
 * one extra tap on Send.
 */
const SUGGESTIONS: readonly string[] = [
  "What's on today?",
  "What's on this weekend?",
  "Add dentist Thursday at 4",
  "Move dentist to Friday at 3",
];

/** Within this many px of the bottom counts as "reading the newest turn". */
const STICK_SLACK = 32;

/** An import in the conversation. It is not an agent turn, so `useAgentChat` never hears of it. */
interface ImportPost {
  importKey: string;
  /** How many agent entries came before it. */
  after: number;
  /** What the person sent. Null when they only opened one that was waiting for a review. */
  sent: { text: string; files: readonly string[] } | null;
}

/** Append dictated words to whatever is already typed, with one space between. */
function appendText(draft: string, text: string): string {
  const words = text.trim();
  if (words.length === 0) return draft;
  if (draft.length === 0 || /\s$/.test(draft)) return draft + words;
  return `${draft} ${words}`;
}

/**
 * The phone's home: the conversation, full width, with the composer on the
 * bottom edge where a thumb is. This is a page, not the kiosk's modal panel:
 * no focus trap, no Escape-to-close, and the composer is never focused for
 * the user (that would throw the keyboard over the today card).
 */
export function PhoneChat({ chat, actor, actorId, members, intro, active, keyboardOpen, voice, imports }: PhoneChatProps) {
  const { entries, silentImports, pending, busy, send, answer } = chat;
  const [draft, setDraft] = useState("");
  const [posts, setPosts] = useState<readonly ImportPost[]>([]);
  const files = useImportFiles(imports.offered);
  const attached = files.attachments.length > 0;
  const logRef = useRef<HTMLDivElement>(null);
  const streamRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const stick = useRef(true);
  const composing = useRef(false);
  const heldText = useRef("");
  /** The last "Change <title> to " put in the composer, to tell it from typed text. */
  const starter = useRef("");

  // Dictation never sends. If the keyboard is mid-composition the text waits
  // for compositionend, so the IME's own buffer is never rewritten under it.
  const onFinal = useCallback((text: string) => {
    if (composing.current) {
      heldText.current = appendText(heldText.current, text);
      return;
    }
    setDraft((prev) => appendText(prev, text));
  }, []);
  const speech = useSpeechInput({ onFinal });
  const stopSpeech = useRef(speech.stop);
  const cancelSpeech = useRef(speech.cancel);
  useEffect(() => {
    stopSpeech.current = speech.stop;
    cancelSpeech.current = speech.cancel;
  });

  // This panel stays mounted behind the other tabs. The mic may only be open
  // while its indicator is on screen (PRD §12), so leaving Ask closes it at once.
  useEffect(() => {
    if (!active) cancelSpeech.current();
  }, [active]);

  // A gate is the next thing to deal with; a live mic is not.
  const gateId = pending?.callId ?? null;
  useEffect(() => {
    if (gateId !== null) stopSpeech.current();
  }, [gateId]);

  // A delete cannot be looked up once it has happened, so what it would remove
  // is recorded the moment the gate opens (and only shown after a "yes").
  const gateEventId = pending?.eventId;
  useEffect(() => {
    if (gateId !== null && gateEventId !== undefined) void recordEvent(`gate:${gateId}`, gateEventId);
  }, [gateId, gateEventId]);

  // ConfirmGate focuses its safe answer when a gate opens, but a focus call on
  // a hidden panel does nothing. Coming back to Ask with a gate still open puts
  // focus where the gate would have: on the safe answer, never the affirmative.
  const sectionRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!active || gateId === null) return;
    const section = sectionRef.current;
    if (section === null || section.contains(document.activeElement)) return;
    section.querySelector<HTMLButtonElement>(".gate__btn--safe")?.focus();
  }, [active, gateId]);

  const pin = useCallback(() => {
    const log = logRef.current;
    if (log !== null) log.scrollTop = log.scrollHeight;
  }, []);

  // Newest turn stays in view. `auto`, never smooth: no animation to fight
  // prefers-reduced-motion, and no half-scrolled frame under a thumb.
  useLayoutEffect(() => {
    stick.current = true;
    pin();
  }, [entries, posts, busy, pending, pin]);

  // The keyboard coming up shrinks the log from below; re-pin so the last
  // message is what stays visible, not the today card.
  useLayoutEffect(() => {
    if (keyboardOpen) {
      stick.current = true;
      pin();
    }
  }, [keyboardOpen, pin]);

  // Change cards grow when their row arrives and the log shrinks when a gate
  // opens; keep following the bottom unless the person has scrolled up to read.
  useEffect(() => {
    const log = logRef.current;
    const stream = streamRef.current;
    if (log === null || stream === null || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (stick.current) pin();
    });
    observer.observe(log);
    observer.observe(stream);
    return () => observer.disconnect();
  }, [pin]);

  const onScroll = () => {
    const log = logRef.current;
    if (log === null) return;
    stick.current = log.scrollHeight - log.scrollTop - log.clientHeight <= STICK_SLACK;
  };

  // Grow from one line to about four (CSS caps it), then scroll inside the box.
  // Empty means no inline height at all: `rows={1}` decides, and that tracks the
  // root font scale, which the shell sets after this component's first layout.
  const fitInput = useCallback(() => {
    const input = inputRef.current;
    if (input === null) return;
    input.style.height = "";
    if (input.value.length === 0) return;
    input.style.height = `${input.scrollHeight + (input.offsetHeight - input.clientHeight)}px`;
  }, []);
  useLayoutEffect(fitInput, [draft, fitInput]);

  // A rotation re-wraps the text, so the height is re-fitted when the width changes.
  const composerRef = useRef<HTMLFormElement>(null);
  useEffect(() => {
    const form = composerRef.current;
    if (form === null || typeof ResizeObserver === "undefined") return;
    let width = form.clientWidth;
    const observer = new ResizeObserver(() => {
      if (form.clientWidth === width) return;
      width = form.clientWidth;
      fitInput();
    });
    observer.observe(form);
    return () => observer.disconnect();
  }, [fitInput]);

  const gateOpen = pending !== null;

  const noteTooLong = attached && draft.trim().length > IMPORT_NOTE_MAX;
  const canSendFiles = files.ready && !noteTooLong && !gateOpen;

  const dispatchFiles = () => {
    if (!canSendFiles) return;
    speech.stop();
    const prepared = files.attachments.flatMap(({ file }) => (file !== null ? [file] : []));
    const text = draft.trim();
    const importKey = sendFiles(prepared, text, actorId);
    const names = files.attachments.map(({ name }) => name);
    setPosts((prev) => [...prev, { importKey, after: entries.length, sent: { text, files: names } }]);
    setDraft("");
    files.clear();
  };

  const dispatch = () => {
    if (pending !== null) return; // The gate has to be answered first.
    if (attached) {
      dispatchFiles();
      return;
    }
    if (busy) return; // Keep the draft: a second turn cannot start yet.
    if (draft.trim().length === 0) return;
    speech.stop();
    send(draft);
    setDraft("");
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    dispatch();
  };

  const onInputKey = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Enter" || event.shiftKey) return;
    // Mid-composition (IME, voice typing) Enter belongs to the keyboard.
    // Android keyboards report that Enter as keyCode 229.
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    dispatch();
  };

  const onCompositionEnd = () => {
    composing.current = false;
    const held = heldText.current;
    if (held.length > 0) {
      heldText.current = "";
      setDraft((prev) => appendText(prev, held));
    }
  };

  const fillComposer = (text: string) => {
    setDraft(text);
    const input = inputRef.current;
    if (input === null) return;
    input.focus();
    // Caret at the end, after React has put the text in.
    requestAnimationFrame(() => input.setSelectionRange(input.value.length, input.value.length));
  };

  /**
   * "Change this" on a change card. Like the chips it only fills. Something may
   * already be typed here, and that is kept: the starter goes on a line below it
   * (and replaces an earlier starter nobody finished).
   */
  const startChange = (title: string) => {
    const unfinished = draft.endsWith(starter.current) ? starter.current.length : 0;
    const typed = draft.slice(0, draft.length - unfinished).trimEnd();
    const text = `Change ${title} to `;
    starter.current = text;
    fillComposer(typed.length > 0 ? `${typed}\n${text}` : text);
  };

  // Tapping Send must not pull focus off the textarea: the keyboard would
  // drop and the next message would need another tap to bring it back.
  const keepFocus = (event: { preventDefault: () => void }) => event.preventDefault();

  const showSuggestions = entries.length === 0 && posts.length === 0 && !attached && !gateOpen && !busy;
  const canSend = attached ? canSendFiles : !busy && !gateOpen && draft.trim().length > 0;

  // An import from an earlier visit that nobody has looked at. One already in
  // the conversation has its own card.
  const shown = new Set(
    [
      ...posts.map((post) => post.importKey),
      ...entries.flatMap((entry) => (entry.role === "agent" ? entry.actions.map(startedImport) : [])),
      ...silentImports.map(({ importId }) => importId),
    ].flatMap((ref) => (ref !== null ? [findImport(imports.items, ref)?.key] : [])),
  );
  const waiting =
    imports.offered !== null
      ? [...imports.items.values()].find((item) => item.job?.status === "ready" && !shown.has(item.key))
      : undefined;

  const latest = imports.offered !== null ? lastApplied(imports.items) : undefined;
  const earlier = latest !== undefined && !shown.has(latest.key) ? latest : undefined;

  /** From here on it has a card in the conversation, which shows how it goes. */
  const bringIn = (importKey: string) => {
    setPosts((prev) => [...prev, { importKey, after: entries.length, sent: null }]);
  };
  const reviewEarlier = (importKey: string) => {
    bringIn(importKey);
    imports.onReview(importKey);
  };
  const undo = (importKey: string) => void removeAdded(importKey, actorId);
  const again = (importKey: string) => addAgain(importKey, actorId);
  const undoEarlier = (importKey: string) => {
    bringIn(importKey);
    undo(importKey);
  };
  const agentCard = (importId: string, key: Key) => (
    <AgentImportCard
      key={key}
      importId={importId}
      item={findImport(imports.items, importId)}
      onReview={imports.onReview}
      onUndo={undo}
      onAddAgain={again}
    />
  );

  const renderPost = ({ importKey, sent }: ImportPost) => {
    const item = findImport(imports.items, importKey);
    return (
      <div key={importKey} className="ph-chat__turn">
        {sent !== null ? (
          <div className="ph-bubble ph-bubble--you">
            {sent.text.length > 0 ? <p className="ph-bubble__text">{sent.text}</p> : null}
            <SentFiles names={sent.files} />
          </div>
        ) : null}
        {item !== undefined ? <ImportCard item={item} onReview={imports.onReview} onUndo={undo} onAddAgain={again} /> : null}
      </div>
    );
  };

  const renderEntry = (entry: ChatEntry) => {
    if (entry.role === "you") {
      return (
        <div key={entry.id} className="ph-bubble ph-bubble--you">
          <p className="ph-bubble__text">{entry.text}</p>
        </div>
      );
    }
    if (entry.role === "error") {
      return (
        <div key={entry.id} className="ph-bubble ph-bubble--error">
          <p className="ph-bubble__label">Couldn’t finish that</p>
          <p className="ph-bubble__text">{entry.text}</p>
        </div>
      );
    }
    const firstListChange = entry.actions.findIndex(isListChange);
    const firstMealChange = entry.actions.findIndex(isMealChange);
    const done = entry.actions
      .map((action, index) => ({ action, index }))
      .filter(
        ({ action, index }) =>
          isApplied(action) || isNoteSent(action) || index === firstListChange || index === firstMealChange,
      );
    return (
      <div key={entry.id} className="ph-chat__turn">
        <div className="ph-bubble ph-bubble--agent">
          <p className="ph-bubble__text">
            <RichText text={entry.text} />
          </p>
        </div>
        {done.length > 0 ? (
          <div className="ph-change-list">
            {done.map(({ action, index }) =>
              isNoteSent(action) ? (
                <NoteSent key={index} />
              ) : isListChange(action) ? (
                <ListsUpdated key={index} />
              ) : isMealChange(action) ? (
                <DinnerPlanUpdated key={index} />
              ) : (
                <ChangeSummary
                  key={index}
                  action={action}
                  recordKey={`${entry.id}:${index}`}
                  members={members}
                  onChange={startChange}
                  // The composer is locked by a gate, and is a note for the files while some are attached.
                  changeDisabled={gateOpen || attached}
                  {...(entry.answered !== undefined ? { answered: entry.answered } : {})}
                />
              ),
            )}
          </div>
        ) : null}
        {imports.allowed
          ? entry.actions.map((action, index) => {
              const importId = startedImport(action);
              return importId !== null ? agentCard(importId, index) : null;
            })
          : null}
      </div>
    );
  };

  // One flat keyed list, so a card keeps its place (and its focus) as the conversation grows.
  const thread: ReactNode[] = [];
  entries.forEach((entry, index) => {
    for (const post of posts) if (post.after === index) thread.push(renderPost(post));
    thread.push(renderEntry(entry));
    if (!imports.allowed) return;
    for (const { importId, after } of silentImports) if (after === entry.id) thread.push(agentCard(importId, importId));
  });
  for (const post of posts) if (post.after >= entries.length) thread.push(renderPost(post));

  return (
    <section className="ph-chat" aria-label="Ask the calendar" ref={sectionRef}>
      {waiting !== undefined ? <ImportBanner onOpen={() => reviewEarlier(waiting.key)} /> : null}

      <div
        className="ph-chat__log"
        ref={logRef}
        role="log"
        aria-label="Conversation"
        aria-live="polite"
        onScroll={onScroll}
      >
        <div className="ph-chat__stream" ref={streamRef}>
          {intro !== undefined && intro !== null ? <div className="ph-chat__intro">{intro}</div> : null}

          {earlier !== undefined ? (
            <ImportCard
              item={earlier}
              earlier
              onReview={reviewEarlier}
              onUndo={undoEarlier}
              onAddAgain={(importKey) => {
                bringIn(importKey);
                again(importKey);
              }}
            />
          ) : null}

          {thread}

          {busy ? (
            <p className="ph-chat__working" role="status">
              <span className="ph-chat__dots" aria-hidden="true">
                <i />
                <i />
                <i />
              </span>
              Working on it…
            </p>
          ) : null}
        </div>
      </div>

      {pending !== null ? (
        <ConfirmGate pending={pending} actor={actor} actorId={actorId} busy={busy} onAnswer={answer} />
      ) : null}

      {showSuggestions ? (
        <>
          {/* With the keyboard up a small phone has no line to spare: the composer comes first. */}
          {!keyboardOpen ? <p className="ph-chat__help">Ask to add, move or remove anything.</p> : null}
          <div className="ph-chips" role="group" aria-label="Suggestions">
            {SUGGESTIONS.map((text) => (
              <button
                key={text}
                type="button"
                className="ph-chips__chip"
                onMouseDown={keepFocus}
                onClick={() => fillComposer(text)}
              >
                {text}
              </button>
            ))}
          </div>
        </>
      ) : null}

      {voice ? <MicStatus speech={speech} /> : null}

      {imports.offered !== null ? <AttachmentTray files={files} noteTooLong={noteTooLong} /> : null}

      <form className="ph-chat__composer" ref={composerRef} onSubmit={submit}>
        {imports.offered !== null ? <AttachButton disabled={gateOpen} onPick={files.add} /> : null}
        <label className="sr-only" htmlFor="ph-chat-input">
          Message the calendar
        </label>
        <textarea
          id="ph-chat-input"
          ref={inputRef}
          className="ph-chat__input"
          rows={1}
          value={draft}
          placeholder={gateOpen ? "Answer above first" : attached ? "Who is it for?" : "Ask or add…"}
          disabled={gateOpen}
          autoCapitalize="sentences"
          enterKeyHint="send"
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onInputKey}
          onCompositionStart={() => {
            composing.current = true;
          }}
          onCompositionEnd={onCompositionEnd}
        />
        {voice ? <MicButton speech={speech} disabled={gateOpen} /> : null}
        <button type="submit" className="ph-chat__send" disabled={!canSend} onMouseDown={keepFocus}>
          Send
        </button>
      </form>
    </section>
  );
}
