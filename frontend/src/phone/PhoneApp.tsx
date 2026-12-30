import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { usingFixture } from "../api";
import { RoutinesPanel } from "../components/RoutinesPanel";
import type { PhoneAppProps, PhoneTab } from "./contract";
import { forgetFeedbackNotes } from "./feedbackNotes";
import { feedbackAllowed } from "./feedbackPolicy";
import { FeedbackSheet } from "./FeedbackSheet";
import { findImport, forgetImports, settle, useImports } from "./importJobs";
import { importAllowed, importOffered } from "./importPolicy";
import { ImportReview } from "./ImportReview";
import { MealSheet } from "./MealSheet";
import { PhoneAgenda } from "./PhoneAgenda";
import { PhoneChat } from "./PhoneChat";
import { PhoneHeader } from "./PhoneHeader";
import { PhoneTabs } from "./PhoneTabs";
import { RemindersCard } from "./RemindersCard";
import { SettingsSheet } from "./SettingsSheet";
import { TasksPanel } from "./TasksPanel";
import { tasksAllowed } from "./tasksPolicy";
import { TodayGlance } from "./TodayGlance";
import { useKeyboardViewport } from "./useKeyboardViewport";
import { useTasks } from "./useTasks";
import { voiceAllowed } from "./voicePolicy";
import "./phone.css";

function isTab(value: string | null): value is PhoneTab {
  return value === "ask" || value === "agenda" || value === "routines" || value === "tasks";
}

/** `?tab=` picks the first tab, so a home-screen shortcut can open straight into one. */
function initialTab(): PhoneTab {
  try {
    const param = new URLSearchParams(window.location.search).get("tab");
    return isTab(param) ? param : "ask";
  } catch {
    return "ask";
  }
}

/**
 * Keeps `?tab=` in step with the open tab, so a reload, or the remount that
 * follows handing the phone to someone else, comes back to the same place.
 */
function rememberTab(tab: PhoneTab): void {
  try {
    const url = new URL(window.location.href);
    if (tab === "ask") url.searchParams.delete("tab");
    else url.searchParams.set("tab", tab);
    window.history.replaceState(window.history.state, "", url);
  } catch {
    // Cosmetic: the tab simply won't survive a reload.
  }
}

/**
 * The phone shell: the agent is the product here. It opens on Ask, with today
 * at a glance above the composer; Agenda, Routines and Lists are one tap away.
 *
 * Ask and Agenda stay mounted while hidden, so a half-typed message, the
 * conversation's scroll position and an expanded busy band all survive a tab
 * switch. Routines and Lists mount on demand and re-fetch on open.
 */
export function PhoneApp({
  realm,
  actorId,
  onActorChange,
  onExit,
  now,
  today,
  agenda,
  members,
  chat,
  routines,
  dinners,
  onCompleteRoutine,
}: PhoneAppProps) {
  // The root font scale is what makes reused kiosk components phone-sized; it
  // exists only while this shell is mounted.
  useLayoutEffect(() => {
    document.documentElement.dataset["surface"] = "phone";
    return () => {
      delete document.documentElement.dataset["surface"];
    };
  }, []);

  const [openTab, setTabState] = useState<PhoneTab>(initialTab);
  // `?tab=tasks` where there are no lists (the public demo) opens on Ask.
  const listsAllowed = tasksAllowed(realm, usingFixture);
  const tab = openTab === "tasks" && !listsAllowed ? "ask" : openTab;
  const tasks = useTasks(actorId, tab === "tasks", today, chat.busy);
  const setTab = useCallback((next: PhoneTab) => {
    setTabState(next);
    rememberTab(next);
  }, []);
  const { keyboardOpen } = useKeyboardViewport();
  const toAsk = useCallback(() => setTab("ask"), [setTab]);
  const toAgenda = useCallback(() => setTab("agenda"), [setTab]);

  // The feedback form covers everything, so everything behind it is inert: a
  // gate that is open, or that arrives meanwhile, can be neither answered nor
  // given focus until the form is closed, and then it is exactly as it was.
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const feedbackButton = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const openFeedback = useCallback(() => setFeedbackOpen(true), []);
  const closeFeedback = useCallback(() => {
    // Drops the keyboard; the Feedback button is hidden while it is up.
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
    returnFocus.current = true;
    setFeedbackOpen(false);
  }, []);
  useEffect(() => {
    if (feedbackOpen || keyboardOpen || !returnFocus.current) return;
    returnFocus.current = false;
    // Already claimed: PhoneChat puts focus on an open gate's safe answer.
    if (document.activeElement !== document.body) return;
    feedbackButton.current?.focus();
  }, [feedbackOpen, keyboardOpen]);

  // So do the settings, on the same terms.
  const [settingsOpen, setSettingsOpen] = useState(false);
  const settingsButton = useRef<HTMLButtonElement>(null);
  const returnToSettings = useRef(false);
  const openSettings = useCallback(() => setSettingsOpen(true), []);
  const closeSettings = useCallback(() => {
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
    returnToSettings.current = true;
    setSettingsOpen(false);
  }, []);
  useEffect(() => {
    if (settingsOpen || keyboardOpen || !returnToSettings.current) return;
    returnToSettings.current = false;
    if (document.activeElement !== document.body) return;
    settingsButton.current?.focus();
  }, [settingsOpen, keyboardOpen]);

  // The import review covers everything too, on the same terms.
  const allowed = importAllowed(realm, usingFixture);
  const { config, items } = useImports(allowed, agenda.reload);
  const [reviewKey, setReviewKey] = useState<string | null>(null);
  const review = reviewKey !== null ? findImport(items, reviewKey) : undefined;
  const shellRef = useRef<HTMLDivElement>(null);
  const reviewed = useRef<string | null>(null);
  const openReview = useCallback((key: string) => {
    reviewed.current = key;
    settle(key);
    setReviewKey(key);
  }, []);
  const closeReview = useCallback(() => setReviewKey(null), []);
  useEffect(() => {
    if (reviewKey !== null || reviewed.current === null) return;
    // To the card, not a button on it: after adding, its first button is Undo.
    shellRef.current?.querySelector<HTMLElement>(`[data-import="${CSS.escape(reviewed.current)}"]`)?.focus();
    reviewed.current = null;
  }, [reviewKey]);

  // So does the dinner sheet. Everybody sees the plan; adults change it, and
  // the server holds that line too.
  const [dinnerDate, setDinnerDate] = useState<string | null>(null);
  const dinnerEdited = useRef<string | null>(null);
  const openDinner = useCallback((date: string) => {
    dinnerEdited.current = date;
    setDinnerDate(date);
  }, []);
  const closeDinner = useCallback(() => setDinnerDate(null), []);
  const mayPlanDinner = members.get(actorId)?.role === "adult";
  useEffect(() => {
    if (dinnerDate !== null || dinnerEdited.current === null) return;
    shellRef.current?.querySelector<HTMLElement>(`[data-dinner="${CSS.escape(dinnerEdited.current)}"]`)?.focus();
    dinnerEdited.current = null;
  }, [dinnerDate]);
  const covered = feedbackOpen || settingsOpen || review !== undefined || dinnerDate !== null;

  const exit = useCallback(() => {
    forgetFeedbackNotes();
    forgetImports();
    onExit?.();
  }, [onExit]);

  return (
    <div className="phone" data-keyboard={keyboardOpen ? "open" : undefined}>
      <div className="ph-shell" ref={shellRef} inert={covered}>
        <PhoneHeader
          realm={realm}
          today={today}
          now={now}
          members={agenda.data?.members ?? []}
          actorId={actorId}
          onActorChange={onActorChange}
          {...(onExit !== undefined ? { onExit: exit } : {})}
          stale={agenda.stale}
          fetchedAt={agenda.fetchedAt}
          {...(feedbackAllowed(realm, usingFixture)
            ? { onFeedback: openFeedback, feedbackRef: feedbackButton }
            : {})}
          onSettings={openSettings}
          settingsRef={settingsButton}
        />

        <main className="ph-main">
          <div className="ph-panel ph-panel--ask" hidden={tab !== "ask"}>
            <PhoneChat
              chat={chat}
              actor={members.get(actorId)}
              actorId={actorId}
              members={members}
              intro={
                <TodayGlance agenda={agenda} members={members} today={today} now={now} onOpenAgenda={toAgenda} />
              }
              active={tab === "ask" && !covered}
              keyboardOpen={keyboardOpen}
              voice={voiceAllowed(realm)}
              imports={{
                allowed,
                offered: importOffered(realm, usingFixture, config) ? config : null,
                items,
                onReview: openReview,
              }}
            />
          </div>

          <div className="ph-panel ph-panel--agenda" hidden={tab !== "agenda"}>
            <PhoneAgenda
              agenda={agenda}
              members={members}
              today={today}
              onCompleteRoutine={onCompleteRoutine}
              dinners={dinners}
              {...(mayPlanDinner ? { onEditDinner: openDinner } : {})}
            />
          </div>

          {tab === "routines" ? (
            <div className="ph-panel ph-panel--routines">
              <RoutinesPanel
                routines={routines}
                members={members}
                today={today}
                onClose={toAsk}
                lead={<RemindersCard realm={realm} actorId={actorId} actor={members.get(actorId)} />}
              />
            </div>
          ) : null}

          {tab === "tasks" ? (
            <div className="ph-panel ph-panel--tasks">
              <TasksPanel tasks={tasks} actorId={actorId} members={members} />
            </div>
          ) : null}
        </main>

        <PhoneTabs tab={tab} tasks={listsAllowed} onSelect={setTab} askPending={chat.pending !== null} askBusy={chat.busy} />
      </div>

      {feedbackOpen ? (
        <FeedbackSheet actor={members.get(actorId)} actorId={actorId} onClose={closeFeedback} />
      ) : null}
      {settingsOpen ? <SettingsSheet onClose={closeSettings} /> : null}
      {review !== undefined ? (
        <ImportReview key={review.key} item={review} members={members} actorId={actorId} onClose={closeReview} />
      ) : null}
      {dinnerDate !== null ? <MealSheet date={dinnerDate} dinners={dinners} onClose={closeDinner} /> : null}
    </div>
  );
}
