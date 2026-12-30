import { useEffect, useState, useSyncExternalStore } from "react";

import { ApiError } from "../api";
import {
  addTaskItem,
  createTaskList,
  deleteTaskItem,
  deleteTaskList,
  fetchTaskLists,
  patchTaskItem,
  patchTaskList,
  type CreateTaskListBody,
  type TaskItemPatch,
  type TaskList,
  type TaskListPatch,
} from "./tasksApi";

export interface TasksSnapshot {
  /** `loading` and `error` only until the first answer; after that the last good lists stay up. */
  status: "loading" | "ready" | "error";
  /** In the server's order, with ticks still on their way already shown. */
  lists: readonly TaskList[];
  /** One line about the last thing that failed, or null. */
  error: string | null;
}

/** The server's own words for a refusal it wrote for a person; ours for everything else. */
function describe(err: unknown, fallback: string): string {
  return err instanceof ApiError && (err.status === 403 || err.status === 409) ? err.message : fallback;
}

const LOAD_FAILED = "Couldn’t load the lists. Check the connection and try again.";

/** A tick on its way to the server, or saved but not yet in `saved`. */
interface Tick {
  done: boolean;
  sending: boolean;
}

/**
 * One person's view of the task lists, and the writes to it.
 *
 * Writes go out at once, never queued: `api.ts` stamps a request with whoever
 * is acting when it starts, and a queued tick could start after the phone was
 * handed to somebody else. So writes may overlap, and an answer that overlapped
 * another write may predate it. Only an answer that ran alone is taken as the
 * new truth; after an overlap the lists are read again once all is quiet.
 */
class TaskStore {
  private saved: readonly TaskList[] = [];
  private readonly ticks = new Map<string, Tick>();
  private current: TasksSnapshot = { status: "loading", lists: [], error: null };
  private readonly listeners = new Set<() => void>();
  private live = false;
  /** Writes started so far, and how many of them have no answer yet. */
  private started = 0;
  private open = 0;
  private loading = false;
  private stale = false;

  constructor(private readonly actorId: string) {}

  /* ---------------------------------------------------------- react -- */

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  readonly snapshot = (): TasksSnapshot => this.current;

  /** False once the phone is handed over: nothing may start under the next person's name. */
  setLive(live: boolean): void {
    this.live = live;
  }

  private publish(change: Partial<Omit<TasksSnapshot, "lists">> = {}): void {
    const lists =
      this.ticks.size === 0
        ? this.saved
        : this.saved.map((list) => ({
            ...list,
            items: list.items.map((item) => ({ ...item, done: this.ticks.get(item.itemId)?.done ?? item.done })),
          }));
    this.current = { ...this.current, ...change, lists };
    for (const listener of this.listeners) listener();
  }

  private accept(lists: readonly TaskList[]): void {
    this.saved = lists;
    // Nothing is in flight here, so every tick that was saved is in `lists`.
    this.ticks.clear();
    this.publish({ status: "ready", error: this.current.error === LOAD_FAILED ? null : this.current.error });
  }

  /* ---------------------------------------------------------- reads -- */

  readonly load = async (): Promise<void> => {
    this.stale = true;
    if (!this.live || this.loading || this.open > 0) return;
    this.loading = true;
    try {
      // Again when a write started meanwhile: the answer may be from before it.
      while (this.stale && this.live && this.open === 0) {
        this.stale = false;
        const before = this.started;
        const lists = await fetchTaskLists(this.actorId);
        if (this.started === before) this.accept(lists);
        else this.stale = true;
      }
    } catch {
      this.stale = false;
      this.publish({
        status: this.current.status === "ready" ? "ready" : "error",
        // What the person just did matters more than the refresh that followed it.
        error: this.current.error ?? LOAD_FAILED,
      });
    } finally {
      this.loading = false;
    }
  };

  /* --------------------------------------------------------- writes -- */

  /** Runs one write. `apply` turns its answer into the new lists, if it ran alone. Null when it failed. */
  private async write<T>(
    run: () => Promise<T>,
    apply: (lists: readonly TaskList[], answer: T) => readonly TaskList[],
    failed: string,
  ): Promise<{ answer: T } | null> {
    this.started += 1;
    this.open += 1;
    const mine = this.started;
    const alone = this.open === 1;
    this.publish({ error: null });
    try {
      const answer = await run();
      this.open -= 1;
      if (alone && this.started === mine) this.accept(apply(this.saved, answer));
      else this.stale = true;
      return { answer };
    } catch (err) {
      this.open -= 1;
      // It may have landed all the same, or failed because somebody changed the list.
      this.stale = true;
      this.publish({ error: describe(err, failed) });
      return null;
    } finally {
      if (this.stale && this.open === 0) void this.load();
    }
  }

  private static replace(lists: readonly TaskList[], next: TaskList): readonly TaskList[] {
    return lists.map((l) => (l.listId === next.listId ? next : l));
  }

  /** Shows at once. A second tap while the first is on its way only changes what is wanted. */
  readonly tick = async (listId: string, itemId: string, title: string, done: boolean): Promise<void> => {
    const already = this.ticks.get(itemId);
    const tick: Tick = already ?? { done, sending: false };
    tick.done = done;
    this.ticks.set(itemId, tick);
    this.publish();
    if (tick.sending) return;
    tick.sending = true;
    let sent: boolean;
    do {
      sent = tick.done;
      const saved = await this.write(
        () => patchTaskItem(this.actorId, listId, itemId, { done: sent }),
        TaskStore.replace,
        `Couldn’t save “${title}”. Check the connection and try again.`,
      );
      if (saved === null) {
        this.ticks.delete(itemId);
        this.publish();
        return;
      }
      if (tick.done !== sent) {
        // Tapped again meanwhile, and the answer just taken in cleared the overlay.
        this.ticks.set(itemId, tick);
        this.publish();
      }
    } while (tick.done !== sent && this.live);
    tick.sending = false;
  };

  readonly addItem = async (listId: string, title: string): Promise<boolean> =>
    (await this.write(
      () => addTaskItem(this.actorId, listId, title),
      TaskStore.replace,
      `Couldn’t add “${title}”. Check the connection and try again.`,
    )) !== null;

  readonly patchItem = async (listId: string, itemId: string, patch: TaskItemPatch): Promise<boolean> =>
    (await this.write(
      () => patchTaskItem(this.actorId, listId, itemId, patch),
      TaskStore.replace,
      "Couldn’t save that change. Check the connection and try again.",
    )) !== null;

  readonly removeItem = async (listId: string, itemId: string): Promise<boolean> =>
    (await this.write(
      () => deleteTaskItem(this.actorId, listId, itemId),
      (lists) =>
        lists.map((l) =>
          l.listId === listId ? { ...l, items: l.items.filter((i) => i.itemId !== itemId) } : l,
        ),
      "Couldn’t remove that. Check the connection and try again.",
    )) !== null;

  /** A change that can move the list, or take it out of view, is read back rather than worked out here. */
  readonly patchList = async (listId: string, patch: TaskListPatch): Promise<boolean> => {
    const done = await this.write(
      () => patchTaskList(this.actorId, listId, patch),
      TaskStore.replace,
      "Couldn’t save that change. Check the connection and try again.",
    );
    if (done !== null && patch.name === undefined) await this.load();
    return done !== null;
  };

  readonly createList = async (body: CreateTaskListBody): Promise<TaskList | null> => {
    const made = await this.write(
      () => createTaskList(this.actorId, body),
      (lists, list) => [...lists, list],
      `Couldn’t create “${body.name}”. Check the connection and try again.`,
    );
    if (made === null) return null;
    await this.load(); // The server's order, not ours.
    return made.answer;
  };

  readonly deleteList = async (listId: string): Promise<boolean> =>
    (await this.write(
      () => deleteTaskList(this.actorId, listId),
      (lists) => lists.filter((l) => l.listId !== listId),
      "Couldn’t delete that list. Check the connection and try again.",
    )) !== null;

  readonly clearError = (): void => this.publish({ error: null });
}

export type TasksState = TasksSnapshot &
  Pick<
    TaskStore,
    "load" | "tick" | "addItem" | "patchItem" | "removeItem" | "patchList" | "createList" | "deleteList" | "clearError"
  >;

/**
 * Lives in the shell, not the tab, so a tick on its way survives a tab switch.
 * It asks the server only while `active`: on opening the tab, when the day
 * turns (`today`), when an agent turn asked for on Ask ends while Lists is up
 * (`agentBusy`: it may have changed a list), and when the phone wakes up.
 */
export function useTasks(actorId: string, active: boolean, today: string, agentBusy: boolean): TasksState {
  const [store] = useState(() => new TaskStore(actorId));
  const snapshot = useSyncExternalStore(store.subscribe, store.snapshot);

  useEffect(() => {
    store.setLive(true);
    return () => store.setLive(false);
  }, [store]);

  useEffect(() => {
    if (!active) return;
    void store.load();
    const onVisible = () => {
      if (document.visibilityState === "visible") void store.load();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [store, active, today, agentBusy]);

  const { load, tick, addItem, patchItem, removeItem, patchList, createList, deleteList, clearError } = store;
  return { ...snapshot, load, tick, addItem, patchItem, removeItem, patchList, createList, deleteList, clearError };
}
