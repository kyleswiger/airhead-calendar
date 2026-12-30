/**
 * Shared types for the phone surface.
 *
 * The phone surface is a second shell over the same hooks and API as the
 * kitchen display. Everything under `src/phone/` renders only when
 * `useSurface()` says "phone"; the kiosk tree in `App.tsx` never imports its
 * components' output and none of its CSS can reach it (every phone selector is
 * scoped under `.phone` or `html[data-surface="phone"]`).
 */

import type { ReactNode } from "react";

import type { Realm } from "../api";
import type { AgendaState } from "../hooks/useAgenda";
import type { AgentChat } from "../hooks/useAgentChat";
import type { RoutinesState } from "../hooks/useRoutines";
import type { MemberIndex } from "../lib/agenda";
import type { MealsState } from "../meals/useMeals";
import type { ImportConfig, Member } from "../types";
import type { ImportItem } from "./importJobs";

export type Surface = "phone" | "kiosk";

/** The phone's destinations. `ask` is home. */
export type PhoneTab = "ask" | "agenda" | "routines" | "tasks";

/** Everything `App` hands the phone shell. `App` keeps the hooks so a surface flip loses nothing. */
export interface PhoneAppProps {
  realm: Realm;
  actorId: string;
  onActorChange: (memberId: string) => void;
  /** Sign out (family) or leave the demo. Absent in fixture mode. */
  onExit?: () => void;
  now: Date;
  /** Household-local today, `YYYY-MM-DD`. */
  today: string;
  /** Seven days starting today. */
  agenda: AgendaState;
  members: MemberIndex;
  chat: AgentChat;
  routines: RoutinesState;
  /** Holds nothing, and asks for nothing, where `mealsPolicy.ts` says no. */
  dinners: MealsState;
  onCompleteRoutine: (routineId: string) => void;
}

/** Calendar import as the conversation sees it (`importJobs.ts` does the work). */
export interface PhoneImports {
  /** Imports may be shown at all (`importPolicy.ts`). */
  allowed: boolean;
  /** Set when a new one may be started from here; its limits. Null hides every way in. */
  offered: ImportConfig | null;
  items: ReadonlyMap<string, ImportItem>;
  /** Opens the review sheet for `ImportItem.key`. */
  onReview: (key: string) => void;
}

export interface PhoneChatProps {
  chat: AgentChat;
  actor: Member | undefined;
  actorId: string;
  members: MemberIndex;
  /**
   * Rendered at the top of the scrolling conversation, above the first
   * message. The shell passes the today-at-a-glance strip here, so it scrolls
   * away as the conversation grows.
   */
  intro?: ReactNode;
  /**
   * The Ask tab is the one on screen, with nothing over it. The chat stays
   * mounted while hidden or covered, so it has to be told: a mic left open
   * behind another tab or the feedback form would be open with its indicator
   * out of sight.
   */
  active: boolean;
  /** The on-screen keyboard is up (the shell works this out from the visual viewport). */
  keyboardOpen: boolean;
  /** Whether the push-to-talk mic may be offered at all (`voicePolicy.ts`). */
  voice: boolean;
  imports: PhoneImports;
}

/**
 * Push-to-talk speech input (PRD §12). The mic is open only between a tap on
 * the mic button and the recogniser's `end`; nothing here records or stores
 * audio, and nothing is ever sent to the agent without the person pressing Send.
 */
export interface SpeechInput {
  /** False: render no mic UI at all. */
  supported: boolean;
  /** The mic is open. True from `start()` until the recogniser's `end`. */
  listening: boolean;
  /** Words heard so far in this session that are not final yet. "" when none. */
  interim: string;
  /** A plain-language problem to show, or null. Cleared by the next `start()`. */
  error: string | null;
  /** Must be called synchronously from a tap. No-op while listening. */
  start: () => void;
  /** Close the mic. Idempotent. Any final text heard so far is still delivered. */
  stop: () => void;
  /**
   * Close the mic NOW, without waiting for the engine to wind down, and drop
   * the indicator with it. For when the indicator is about to leave the screen.
   * Idempotent. Text heard so far is still delivered.
   */
  cancel: () => void;
}

export interface SpeechInputOptions {
  /** Final transcript of one session. The caller puts it in the composer; it is never auto-sent. */
  onFinal: (text: string) => void;
  /** BCP 47 tag. Defaults to `navigator.language`. */
  lang?: string;
}
