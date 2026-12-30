import { useCallback, useMemo, useRef, useState } from "react";

import { usingFixture, type Realm } from "./api";
import { ChatPanel } from "./components/ChatPanel";
import { DayView } from "./components/DayView";
import { DinnerLine } from "./components/DinnerLine";
import { DisplayHeader } from "./components/DisplayHeader";
import { NavBar, type ViewMode } from "./components/NavBar";
import { RoutinesPanel } from "./components/RoutinesPanel";
import { SessionControls } from "./components/SessionControls";
import { StatusNote } from "./components/StatusNote";
import { WeekView } from "./components/WeekView";
import { useAgenda } from "./hooks/useAgenda";
import { useAgentChat } from "./hooks/useAgentChat";
import { useNow } from "./hooks/useNow";
import { useRoutines } from "./hooks/useRoutines";
import { daySpan, findDay, indexMembers } from "./lib/agenda";
import { addDays, daysBetween, formatMonthDay, todayIsoDate } from "./lib/format";
import { useSurface } from "./lib/surface";
import { useMeals } from "./meals/useMeals";
import { mealsAllowed } from "./phone/mealsPolicy";
import { PhoneApp } from "./phone/PhoneApp";

const WEEK_DAYS = 7;

interface AppProps {
  realm: Realm;
  /** Who this screen acts as (`X-Airhead-Member`); `Root` owns the choice. */
  actorId: string;
  onActorChange: (memberId: string) => void;
  /** Sign out (family) or leave the demo. Absent in fixture mode. */
  onExit?: () => void;
}

export function App({ realm, actorId, onActorChange, onExit }: AppProps) {
  const now = useNow();
  const today = todayIsoDate(now);
  // Kitchen display or phone: two shells over the same hooks (`lib/surface.ts`).
  const surface = useSurface();

  const [view, setView] = useState<ViewMode>("day");
  const [selected, setSelected] = useState(today);
  // At most one panel is up: chat or routines, never both over the calendar.
  const [panel, setPanel] = useState<"chat" | "routines" | null>(null);
  const chatOpen = panel === "chat";
  const routinesOpen = panel === "routines";
  const chatButton = useRef<HTMLButtonElement>(null);
  const routinesButton = useRef<HTMLButtonElement>(null);

  // One request covers every view: the day, tomorrow and the week are all
  // slices of the same window, so tapping between them is instant and the
  // kiosk makes one call every five minutes instead of one per tap.
  const windowStart = useMemo(() => {
    // The phone has no day stepping: its agenda is always the week from today.
    if (surface === "phone") return today;
    const offset = daysBetween(today, selected);
    return offset >= 0 && offset < WEEK_DAYS ? today : selected;
  }, [surface, today, selected]);

  const windowEnd = addDays(windowStart, WEEK_DAYS - 1);
  const agenda = useAgenda(windowStart, windowEnd, realm);
  const { data, status, error, fetchedAt, stale, reload } = agenda;

  const members = useMemo(() => indexMembers(data?.members ?? []), [data]);

  // Dinners are not part of the agenda payload; they load beside it, quietly.
  const dinners = useMeals(mealsAllowed(realm, usingFixture), windowStart, windowEnd);
  const reloadDinners = dinners.reload;
  const reloadAll = useCallback(() => {
    reload();
    reloadDinners();
  }, [reload, reloadDinners]);

  // The agent's writes land in DynamoDB, not in this component's state, so the
  // only honest way to show them is to ask the API again. The chat lives up
  // here rather than inside the panel so a turn survives the panel closing.
  const chat = useAgentChat({ tz: data?.range.tz ?? "", onWrite: reloadAll });

  // A completion moves the due event, so the agenda is re-fetched alongside
  // the routine list (the hook reloads its own list; `onWrite` is the agenda).
  const routines = useRoutines({ onWrite: reload });
  const completeRoutine = routines.complete;
  const completeFromAgenda = useCallback(
    (routineId: string) => void completeRoutine(routineId),
    [completeRoutine],
  );

  const closeChat = useCallback(() => {
    setPanel(null);
    // Focus goes back to the button that opened the panel, never to <body>.
    chatButton.current?.focus();
  }, []);
  const closeRoutines = useCallback(() => {
    setPanel(null);
    routinesButton.current?.focus();
  }, []);
  const weekDays = useMemo(
    () => (data === null ? [] : daySpan(data, windowStart, WEEK_DAYS)),
    [data, windowStart],
  );

  const headerDate = view === "week" ? windowStart : selected;
  const isToday = selected === today;
  const isTomorrow = selected === addDays(today, 1);

  const context =
    view === "week"
      ? `Week of ${formatMonthDay(windowStart)} – ${formatMonthDay(windowEnd)}`
      : isToday
        ? "Today"
        : isTomorrow
          ? "Tomorrow"
          : undefined;

  const step = (delta: number) => {
    if (view === "week") {
      setSelected((d) => addDays(d, delta * WEEK_DAYS));
      return;
    }
    setSelected((d) => addDays(d, delta));
  };

  if (surface === "phone") {
    return (
      <PhoneApp
        realm={realm}
        actorId={actorId}
        onActorChange={onActorChange}
        {...(onExit !== undefined ? { onExit } : {})}
        now={now}
        today={today}
        agenda={agenda}
        members={members}
        chat={chat}
        routines={routines}
        dinners={dinners}
        onCompleteRoutine={completeFromAgenda}
      />
    );
  }

  return (
    <main className="shell">
      <DisplayHeader date={headerDate} now={now} {...(context ? { context } : {})}>
        <SessionControls
          members={data?.members ?? []}
          actorId={actorId}
          onActorChange={onActorChange}
          {...(onExit !== undefined
            ? { onExit, exitLabel: realm === "family" ? "Sign out" : "Exit demo" }
            : {})}
        />
      </DisplayHeader>
      {/* A stable grid child even when there is nothing to say - otherwise the
          rows shift up and the nav bar claims the content row's 1fr. */}
      <div className="status-slot">
        <StatusNote
          fixture={usingFixture}
          demo={!usingFixture && realm === "demo"}
          stale={stale}
          fetchedAt={fetchedAt}
          now={now}
        />
      </div>

      <div className="content">
        {status === "loading" ? (
          <p className="content__note">Loading the day…</p>
        ) : status === "error" || data === null ? (
          <div className="content__error">
            <p className="content__note">Can’t reach the calendar.</p>
            {error !== null ? <p className="content__detail">{error}</p> : null}
            <button type="button" className="nav__btn" onClick={reload}>
              Try again
            </button>
          </div>
        ) : view === "week" ? (
          <WeekView days={weekDays} members={members} today={today} meals={dinners.meals} />
        ) : (
          <DayView
            day={findDay(data, selected) ?? { date: selected, rows: [] }}
            members={members}
            onCompleteRoutine={completeFromAgenda}
            dinner={<DinnerLine date={selected} meals={dinners.meals} />}
          />
        )}
      </div>

      <NavBar
        view={view}
        isToday={isToday}
        isTomorrow={isTomorrow}
        chatOpen={chatOpen}
        routinesOpen={routinesOpen}
        chatRef={chatButton}
        routinesRef={routinesButton}
        onChat={() => setPanel("chat")}
        onRoutines={() => setPanel("routines")}
        onPrev={() => step(-1)}
        onNext={() => step(1)}
        onToday={() => {
          setView("day");
          setSelected(today);
        }}
        onTomorrow={() => {
          setView("day");
          setSelected(addDays(today, 1));
        }}
        onWeek={() => setView("week")}
      />

      {chatOpen ? (
        <ChatPanel
          chat={chat}
          actor={members.get(actorId)}
          actorId={actorId}
          onClose={closeChat}
        />
      ) : null}

      {routinesOpen ? (
        <RoutinesPanel routines={routines} members={members} today={today} onClose={closeRoutines} />
      ) : null}
    </main>
  );
}
