import type { ReactNode } from "react";

import type { PhoneTab } from "./contract";

interface PhoneTabsProps {
  tab: PhoneTab;
  /** Whether personal task lists may be shown at all (`tasksPolicy.ts`). */
  tasks: boolean;
  onSelect: (tab: PhoneTab) => void;
  /** The agent is waiting on a yes/no from the person. */
  askPending: boolean;
  /** A turn is in flight. */
  askBusy: boolean;
}

const ICON_PROPS = {
  width: 24,
  height: 24,
  viewBox: "0 0 24 24",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 2,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
  "aria-hidden": true,
  focusable: false,
};

const ICONS: Record<PhoneTab, ReactNode> = {
  ask: (
    <svg {...ICON_PROPS}>
      <path d="M4 5h16v11H9l-5 4z" />
    </svg>
  ),
  agenda: (
    <svg {...ICON_PROPS}>
      <rect x="3.5" y="5" width="17" height="15" rx="2" />
      <path d="M3.5 10h17M8 3v4M16 3v4" />
    </svg>
  ),
  routines: (
    <svg {...ICON_PROPS}>
      <path d="M20 12a8 8 0 1 1-2.34-5.66M20 4v4h-4" />
    </svg>
  ),
  tasks: (
    <svg {...ICON_PROPS}>
      <path d="M3.5 6.5l1.8 1.8 3-3.3M3.5 16.5l1.8 1.8 3-3.3M12 7h8.5M12 17h8.5" />
    </svg>
  ),
};

const TABS: readonly { id: PhoneTab; label: string }[] = [
  { id: "ask", label: "Ask" },
  { id: "agenda", label: "Agenda" },
  { id: "routines", label: "Routines" },
  { id: "tasks", label: "Lists" },
];

/** The destinations at the bottom, where a thumb reaches. Ask is home. */
export function PhoneTabs({ tab, tasks, onSelect, askPending, askBusy }: PhoneTabsProps) {
  // The badge matters only when the conversation is out of sight.
  const badge = tab !== "ask" ? (askPending ? "pending" : askBusy ? "busy" : null) : null;

  return (
    <nav className="ph-tabs" aria-label="Sections">
      {TABS.filter(({ id }) => id !== "tasks" || tasks).map(({ id, label }) => (
        <button
          key={id}
          type="button"
          className="ph-tab"
          aria-current={tab === id ? "page" : undefined}
          onClick={() => onSelect(id)}
        >
          <span className="ph-tab__icon">
            {ICONS[id]}
            {id === "ask" && badge !== null ? (
              <span className={`ph-tab__badge ph-tab__badge--${badge}`} aria-hidden="true">
                {badge === "pending" ? "!" : ""}
              </span>
            ) : null}
          </span>
          <span className="ph-tab__label">{label}</span>
          {id === "ask" && badge !== null ? (
            <span className="sr-only">
              {badge === "pending" ? ", the calendar is waiting for your answer" : ", working on your request"}
            </span>
          ) : null}
        </button>
      ))}
    </nav>
  );
}
