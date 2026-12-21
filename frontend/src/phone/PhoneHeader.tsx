import { usingFixture, type Realm } from "../api";
import { SessionControls } from "../components/SessionControls";
import { StatusNote } from "../components/StatusNote";
import { formatMonthDay, formatWeekdayShort } from "../lib/format";
import type { Member } from "../types";

interface PhoneHeaderProps {
  realm: Realm;
  today: string;
  now: Date;
  members: readonly Member[];
  actorId: string;
  onActorChange: (memberId: string) => void;
  onExit?: () => void;
  stale: boolean;
  fetchedAt: number | null;
}

/**
 * The date, who the phone is acting as, and the way out, on every tab.
 *
 * The actor stays visible everywhere because it decides what the agent may do
 * (a minor's request becomes a proposal). Tapping it hands the phone to the
 * next person, the same control as on the kitchen display.
 */
export function PhoneHeader({
  realm,
  today,
  now,
  members,
  actorId,
  onActorChange,
  onExit,
  stale,
  fetchedAt,
}: PhoneHeaderProps) {
  return (
    <header className="ph-head">
      <div className="ph-head__bar">
        <p className="ph-head__date">
          <span className="ph-head__weekday">{formatWeekdayShort(today)}</span>{" "}
          <span className="ph-head__monthday">{formatMonthDay(today)}</span>
        </p>
        <SessionControls
          members={members}
          actorId={actorId}
          onActorChange={onActorChange}
          {...(onExit !== undefined
            ? { onExit, exitLabel: realm === "family" ? "Sign out" : "Exit demo" }
            : {})}
        />
      </div>
      <div className="ph-head__status">
        <StatusNote
          fixture={usingFixture}
          demo={!usingFixture && realm === "demo"}
          stale={stale}
          fetchedAt={fetchedAt}
          now={now}
        />
      </div>
    </header>
  );
}
