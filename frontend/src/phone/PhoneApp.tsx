import { useCallback, useLayoutEffect, useState } from "react";

import { RoutinesPanel } from "../components/RoutinesPanel";
import type { PhoneAppProps, PhoneTab } from "./contract";
import { PhoneAgenda } from "./PhoneAgenda";
import { PhoneChat } from "./PhoneChat";
import { PhoneHeader } from "./PhoneHeader";
import { PhoneTabs } from "./PhoneTabs";
import { TodayGlance } from "./TodayGlance";
import { useKeyboardViewport } from "./useKeyboardViewport";
import { voiceAllowed } from "./voicePolicy";
import "./phone.css";

function isTab(value: string | null): value is PhoneTab {
  return value === "ask" || value === "agenda" || value === "routines";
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
 * at a glance above the composer; Agenda and Routines are one tap away.
 *
 * Ask and Agenda stay mounted while hidden, so a half-typed message, the
 * conversation's scroll position and an expanded busy band all survive a tab
 * switch. Routines mounts on demand: it re-fetches on open, like the kiosk's.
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

  const [tab, setTabState] = useState<PhoneTab>(initialTab);
  const setTab = useCallback((next: PhoneTab) => {
    setTabState(next);
    rememberTab(next);
  }, []);
  const { keyboardOpen } = useKeyboardViewport();
  const toAsk = useCallback(() => setTab("ask"), [setTab]);
  const toAgenda = useCallback(() => setTab("agenda"), [setTab]);

  return (
    <div className="phone" data-keyboard={keyboardOpen ? "open" : undefined}>
      <PhoneHeader
        realm={realm}
        today={today}
        now={now}
        members={agenda.data?.members ?? []}
        actorId={actorId}
        onActorChange={onActorChange}
        {...(onExit !== undefined ? { onExit } : {})}
        stale={agenda.stale}
        fetchedAt={agenda.fetchedAt}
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
            active={tab === "ask"}
            keyboardOpen={keyboardOpen}
            voice={voiceAllowed(realm)}
          />
        </div>

        <div className="ph-panel ph-panel--agenda" hidden={tab !== "agenda"}>
          <PhoneAgenda agenda={agenda} members={members} today={today} onCompleteRoutine={onCompleteRoutine} />
        </div>

        {tab === "routines" ? (
          <div className="ph-panel ph-panel--routines">
            <RoutinesPanel routines={routines} members={members} today={today} onClose={toAsk} />
          </div>
        ) : null}
      </main>

      <PhoneTabs tab={tab} onSelect={setTab} askPending={chat.pending !== null} askBusy={chat.busy} />
    </div>
  );
}
