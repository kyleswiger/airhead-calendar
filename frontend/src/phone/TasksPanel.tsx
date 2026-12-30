import { useEffect, useRef, useState } from "react";

import { MemberTag } from "../components/MemberTag";
import type { MemberIndex } from "../lib/agenda";
import type { TaskList } from "./tasksApi";
import { TasksListCard } from "./TasksListCard";
import { TasksNewList } from "./TasksNewList";
import type { TasksState } from "./useTasks";
import "./phone-tasks.css";

interface TasksPanelProps {
  tasks: TasksState;
  actorId: string;
  members: MemberIndex;
}

/** Lists as they came, split where the owner changes: the server puts them in order. */
function byOwner(lists: readonly TaskList[]): { ownerId: string; lists: TaskList[] }[] {
  const groups: { ownerId: string; lists: TaskList[] }[] = [];
  for (const list of lists) {
    const last = groups[groups.length - 1];
    if (last !== undefined && last.ownerId === list.ownerMemberId) last.lists.push(list);
    else groups.push({ ownerId: list.ownerMemberId, lists: [list] });
  }
  return groups;
}

/**
 * Personal checklists that start fresh every day (`docs/TASKS-CONTRACT.md`).
 * It shows what the server hands the acting person and hides nothing itself.
 */
export function TasksPanel({ tasks, actorId, members }: TasksPanelProps) {
  const { status, lists, error } = tasks;
  const actor = members.get(actorId);
  const [creating, setCreating] = useState(false);
  /** The list just made opens ready for its first task. */
  const [justMade, setJustMade] = useState<string | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);

  // The keyboard shrinks the panel after the field took focus, in one step or in several, which
  // can leave the field under it. Every size it passes through counts, not just the first.
  useEffect(() => {
    const panel = panelRef.current;
    if (panel === null) return;
    const observer = new ResizeObserver(() => {
      const field = document.activeElement;
      if (field instanceof HTMLInputElement && panel.contains(field)) field.scrollIntoView({ block: "nearest" });
    });
    observer.observe(panel);
    return () => observer.disconnect();
  }, []);

  const toHeading = () => headingRef.current?.focus();
  const groups = byOwner(lists);

  return (
    <div className="ph-tasks" ref={panelRef}>
      <header className="ph-tasks__head">
        <h2 className="ph-tasks__title" ref={headingRef} tabIndex={-1}>
          Lists
        </h2>
        <p className="ph-tasks__sub">
          Ticks clear overnight, so every list starts fresh each day. Lists never show on the calendar or the kitchen
          screen.
        </p>
      </header>

      {error !== null ? (
        <p className="ph-tasks__error" role="alert">
          <span>{error}</span>
          {status === "error" ? (
            <button type="button" className="ph-btn ph-btn--small" onClick={() => void tasks.load()}>
              Try again
            </button>
          ) : (
            <button type="button" className="ph-btn ph-btn--small" onClick={tasks.clearError}>
              Dismiss
            </button>
          )}
        </p>
      ) : null}

      {status === "loading" ? <p className="ph-tasks__note">Loading…</p> : null}

      {status === "ready" ? (
        <>
          {groups[0]?.ownerId !== actorId ? (
            <p className="ph-tasks__note">
              You have no lists yet. A morning list and a bedtime list are good ones to start with.
            </p>
          ) : null}

          {groups.map(({ ownerId, lists: owned }) => {
            const own = ownerId === actorId;
            const name = members.get(ownerId)?.displayName ?? ownerId;
            return (
              <section key={ownerId} className="ph-tasks__group" aria-label={own ? "Your lists" : `${name}’s lists`}>
                {own ? null : (
                  <h3 className="ph-tasks__owner">
                    <MemberTag member={members.get(ownerId)} fallbackId={ownerId} size="small" />
                  </h3>
                )}
                {owned.map((list) => (
                  <TasksListCard
                    key={list.listId}
                    list={list}
                    own={own}
                    owner={members.get(ownerId)}
                    tasks={tasks}
                    adding={justMade === list.listId}
                    onDeleted={toHeading}
                  />
                ))}
              </section>
            );
          })}

          {creating ? (
            <TasksNewList
              actor={actor}
              actorId={actorId}
              members={members}
              onCreate={async (body) => {
                const made = await tasks.createList(body);
                if (made === null) return;
                setJustMade(made.listId);
                setCreating(false);
              }}
              onCancel={() => setCreating(false)}
            />
          ) : (
            <button type="button" className="ph-btn ph-tasks__new" onClick={() => setCreating(true)}>
              <span aria-hidden="true">＋ </span>New list
            </button>
          )}
        </>
      ) : null}
    </div>
  );
}
