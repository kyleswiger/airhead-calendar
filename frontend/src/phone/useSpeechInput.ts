/*
 * Push-to-talk speech input for the phone composer (PRD §12).
 *
 * What this does:
 *  - Uses the browser's own speech recogniser (`SpeechRecognition` /
 *    `webkitSpeechRecognition`). The browser streams the audio to its vendor's
 *    speech service (Google for Chrome, Apple for Safari) and hands back text.
 *  - Opens the mic only from `start()`, which the mic button calls on a tap.
 *    One utterance per tap: `continuous = false`, no auto-restart, no wake word.
 *  - Reports `listening = true` from just before the recogniser starts until it
 *    ends, so the on-screen indicator is up whenever the mic may be open.
 *  - Returns text only, through `onFinal`, once per session. The caller puts it
 *    in the composer; nothing here sends anything to the agent.
 *  - Closes the mic on unmount, when the page is hidden, and from watchdogs if
 *    the engine stops responding, so the UI can never stay stuck "listening".
 *
 * What this does not do:
 *  - It never calls getUserMedia or MediaRecorder, never sees audio data, and
 *    stores nothing. (It may read the microphone *permission state* to size a
 *    timeout; that reads no audio.)
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import type { SpeechInput, SpeechInputOptions } from "./contract";

/** Nothing confirmed the mic opened (`start`/`audiostart`) within this long. */
const START_TIMEOUT_MS = 5_000;
/** Same, while the browser may be showing a first-use permission prompt. */
const START_TIMEOUT_PROMPT_MS = 20_000;
/** `stop()` was called but the engine never emitted `end`. */
const END_TIMEOUT_MS = 8_000;
/** Hard ceiling on one session. */
const SESSION_MAX_MS = 60_000;
/** How long the "not available in this browser" notice stays once the mic is withdrawn. */
const UNAVAILABLE_NOTICE_MS = 15_000;

const MSG_NOT_RESPONDING =
  "Voice input isn't responding here. Type instead, or use the mic key on your keyboard.";
const MSG_NOT_ALLOWED =
  "The microphone is blocked for this site. Allow it in your browser's site settings, or use the mic key on your keyboard instead.";
const MSG_SERVICE_NOT_ALLOWED =
  "Voice input isn't available in this browser. Type instead, or use the mic key on your keyboard.";
const MSG_AUDIO_CAPTURE =
  "No microphone was found, or another app is using it. Try again, or type instead.";
const MSG_NETWORK =
  "Voice input needs a connection to your browser's speech service. Check your connection and try again.";
const MSG_LANGUAGE =
  "Voice input doesn't support your phone's language here. Type instead, or use the mic key on your keyboard.";
const MSG_NO_SPEECH = "Didn't catch that. Tap the mic and try again.";
const MSG_FAILED = "Voice input stopped unexpectedly. Try again, or type instead.";

/** `service-not-allowed`: this engine will not start working on this page, so stop offering it. */
let serviceRefused = false;

function recognizerConstructor(): SpeechRecognizerConstructor | undefined {
  if (typeof window === "undefined") return undefined;
  return window.SpeechRecognition ?? window.webkitSpeechRecognition;
}

function detectSupport(): boolean {
  return !serviceRefused && recognizerConstructor() !== undefined;
}

/** null = say nothing (we closed the mic ourselves). */
function errorMessage(code: string): string | null {
  switch (code) {
    case "aborted":
      return null;
    case "not-allowed":
      return MSG_NOT_ALLOWED;
    case "service-not-allowed":
      return MSG_SERVICE_NOT_ALLOWED;
    case "audio-capture":
      return MSG_AUDIO_CAPTURE;
    case "network":
      return MSG_NETWORK;
    case "language-not-supported":
      return MSG_LANGUAGE;
    case "no-speech":
      return MSG_NO_SPEECH;
    default:
      return MSG_FAILED;
  }
}

function tidy(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/**
 * Join result segments in order. Some engines (Chrome on Android) report the
 * same utterance as a run of cumulative results ("add", "add soccer", ...);
 * a segment that merely extends the previous one replaces it, and one that is
 * already contained at the end of the previous one is dropped.
 */
function joinSegments(segments: readonly string[]): string {
  const out: string[] = [];
  for (const raw of segments) {
    const seg = tidy(raw);
    if (!seg) continue;
    const prev = out[out.length - 1];
    if (prev !== undefined) {
      const p = prev.toLowerCase();
      const s = seg.toLowerCase();
      if (s.startsWith(p)) {
        out[out.length - 1] = seg;
        continue;
      }
      if (p.endsWith(s)) continue;
    }
    out.push(seg);
  }
  return out.join(" ");
}

interface Session {
  rec: SpeechRecognizer | null;
  /** The engine confirmed the mic opened. */
  started: boolean;
  stopping: boolean;
  done: boolean;
  /** Transcript of each result in `event.results`, rebuilt on every event. */
  segments: { text: string; final: boolean }[];
  /** The error to show when the session ends, or null. */
  error: string | null;
  errorCode: string | null;
  timers: number[];
}

function newSession(): Session {
  return {
    rec: null,
    started: false,
    stopping: false,
    done: false,
    segments: [],
    error: null,
    errorCode: null,
    timers: [],
  };
}

export function useSpeechInput({ onFinal, lang }: SpeechInputOptions): SpeechInput {
  const [supported, setSupported] = useState(detectSupport);
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [error, setError] = useState<string | null>(null);

  const onFinalRef = useRef(onFinal);
  const langRef = useRef(lang);
  useEffect(() => {
    onFinalRef.current = onFinal;
    langRef.current = lang;
  });

  const sessionRef = useRef<Session | null>(null);
  const mountedRef = useRef(false);
  /** Microphone permission as last reported by the Permissions API; "unknown" when it can't say. */
  const micPermissionRef = useRef<PermissionState | "unknown">("unknown");
  const noticeTimerRef = useRef<number | undefined>(undefined);

  /** End a session exactly once: timers off, handlers off, state reset, text delivered. */
  const finish = useCallback(
    (session: Session, how: { abort: boolean; deliver: boolean; error?: string | null }) => {
      if (session.done) return;
      session.done = true;
      for (const t of session.timers) window.clearTimeout(t);
      session.timers = [];
      const rec = session.rec;
      session.rec = null;
      if (rec) {
        rec.onstart = rec.onaudiostart = rec.onend = null;
        rec.onresult = rec.onnomatch = null;
        rec.onerror = null;
        if (how.abort) {
          try {
            rec.abort();
          } catch {
            // Already closed: nothing to do.
          }
        }
      }
      if (sessionRef.current === session) sessionRef.current = null;
      if (!mountedRef.current) return;

      setListening(false);
      setInterim("");
      const text = how.deliver ? joinSegments(session.segments.map((s) => s.text)) : "";
      const shown = how.error !== undefined ? how.error : session.error;
      // Words heard beat a "didn't catch that".
      setError(text && session.errorCode === "no-speech" ? null : shown);
      if (session.errorCode === "service-not-allowed") {
        serviceRefused = true;
        setSupported(false);
        window.clearTimeout(noticeTimerRef.current);
        noticeTimerRef.current = window.setTimeout(() => setError(null), UNAVAILABLE_NOTICE_MS);
      }
      if (text) onFinalRef.current(text);
    },
    [],
  );

  /** The engine stopped responding: close the mic and say so. Keeps any words already heard. */
  const giveUp = useCallback(
    (session: Session) =>
      finish(session, { abort: true, deliver: true, error: session.error ?? MSG_NOT_RESPONDING }),
    [finish],
  );

  /** An error or `stop()` means `end` is due; don't wait for it forever. */
  const expectEnd = useCallback(
    (session: Session) => {
      if (session.done) return;
      session.timers.push(window.setTimeout(() => giveUp(session), END_TIMEOUT_MS));
    },
    [giveUp],
  );

  const start = useCallback(() => {
    if (sessionRef.current || !detectSupport()) return;
    const Ctor = recognizerConstructor();
    if (!Ctor) return;

    const session = newSession();
    sessionRef.current = session;
    // Indicator up before the mic can open.
    setError(null);
    setInterim("");
    setListening(true);

    const confirmStarted = () => {
      session.started = true;
    };

    try {
      const rec = new Ctor();
      session.rec = rec;
      rec.continuous = false;
      rec.interimResults = true;
      rec.maxAlternatives = 1;
      rec.lang = langRef.current ?? navigator.language;

      rec.onstart = confirmStarted;
      rec.onaudiostart = confirmStarted;
      rec.onresult = (event) => {
        if (session.done) return;
        confirmStarted();
        // Rebuild from the whole list every time; never append per event.
        const segments: Session["segments"] = [];
        for (let i = 0; i < event.results.length; i++) {
          const result = event.results[i];
          const text = result?.[0]?.transcript ?? "";
          if (result && text) segments.push({ text, final: result.isFinal });
        }
        session.segments = segments;
        setInterim(joinSegments(segments.filter((s) => !s.final).map((s) => s.text)));
      };
      rec.onnomatch = () => {
        if (session.done) return;
        if (!session.error) {
          session.error = MSG_NO_SPEECH;
          session.errorCode = "no-speech";
        }
      };
      rec.onerror = (event) => {
        if (session.done) return;
        session.errorCode = event.error;
        session.error = errorMessage(event.error);
        expectEnd(session);
      };
      rec.onend = () => finish(session, { abort: false, deliver: true });

      rec.start();
    } catch {
      finish(session, { abort: true, deliver: false, error: MSG_FAILED });
      return;
    }

    if (session.done) return; // The engine ended synchronously inside start().
    const startWindow =
      micPermissionRef.current === "granted" ? START_TIMEOUT_MS : START_TIMEOUT_PROMPT_MS;
    session.timers.push(
      window.setTimeout(() => {
        if (!session.started) giveUp(session);
      }, startWindow),
      window.setTimeout(() => giveUp(session), SESSION_MAX_MS),
    );
  }, [finish, giveUp, expectEnd]);

  const stop = useCallback(() => {
    const session = sessionRef.current;
    if (!session || session.done || session.stopping) return;
    session.stopping = true;
    try {
      // `stop()`, not `abort()`: the engine still returns what it heard.
      session.rec?.stop();
    } catch {
      finish(session, { abort: true, deliver: true });
      return;
    }
    expectEnd(session);
  }, [finish, expectEnd]);

  /** Immediate close: abort the engine, keep the words, say nothing. */
  const cancel = useCallback(() => {
    const session = sessionRef.current;
    if (session) finish(session, { abort: true, deliver: true, error: null });
  }, [finish]);

  // Close the mic when the page goes away or this component unmounts.
  useEffect(() => {
    mountedRef.current = true;
    const closeNow = cancel;
    const onVisibility = () => {
      if (document.visibilityState === "hidden") closeNow();
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", closeNow);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", closeNow);
      window.clearTimeout(noticeTimerRef.current);
      mountedRef.current = false;
      const session = sessionRef.current;
      if (session) finish(session, { abort: true, deliver: false });
    };
  }, [finish, cancel]);

  // Microphone permission state, so a first-use prompt isn't mistaken for a dead engine.
  useEffect(() => {
    if (!supported || !navigator.permissions?.query) return;
    let cancelled = false;
    let status: PermissionStatus | null = null;
    const update = () => {
      if (status) micPermissionRef.current = status.state;
    };
    navigator.permissions
      .query({ name: "microphone" })
      .then((s) => {
        if (cancelled) return;
        status = s;
        update();
        s.addEventListener("change", update);
      })
      .catch(() => {
        // Not queryable here (Firefox, some WebViews): keep the long start window.
      });
    return () => {
      cancelled = true;
      status?.removeEventListener("change", update);
    };
  }, [supported]);

  return useMemo(
    () => ({ supported, listening, interim, error, start, stop, cancel }),
    [supported, listening, interim, error, start, stop, cancel],
  );
}
