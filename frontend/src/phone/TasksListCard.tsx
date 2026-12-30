import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import type { Member } from "../types";
import { ITEM_TITLE_MAX, LIST_NAME_MAX, type TaskList } from "./tasksApi";
import { PERIOD_LABELS, TasksPeriodPicker } from "./TasksPeriodPicker";
import type { TasksState } from "./useTasks";

interface TasksListCardProps {
  list: TaskList;
  /** The acting person's own list. */
  own: boolean;
  owner: Member | undefined;
  tasks: TasksState;
  /** Open ready for the first task. */
  adding: boolean;
  /** The card is gone, so focus needs somewhere to go. */
  onDeleted: () => void;
}

/** Who else can open it, said on the owner's own list, so nobody mistakes it for private. */
function sharingNote(list: TaskList, own: boolean, owner: Member | undefined): string | null {
  if (!own) return null;
  if (!list.adultsCanSee) return "Only you";
  return owner?.role === "adult" ? "Other adults can open it" : "Adults can open it";
}

/** One checklist: a tap ticks, a tap unticks. Everything else is behind Edit. */
export function TasksListCard({ list, own, owner, tasks, adding: startAdding, onDeleted }: TasksListCardProps) {
  const headingId = useId();
  const [editing, setEditing] = useState(false);
  const [adding, setAdding] = useState(false);
  // An effect: a new list is on screen before whoever made it hears that it worked.
  useEffect(() => {
    if (startAdding) setAdding(true);
  }, [startAdding]);
  const done = list.items.filter((i) => i.done).length;
  const note = sharingNote(list, own, owner);

  const finishEditing = () => {
    // iOS does not move focus to a tapped button, and a field saves when it loses focus.
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
    setEditing(false);
  };

  return (
    <article className="ph-tasks__card" aria-labelledby={headingId}>
      <header className="ph-tasks__card-head">
        <h4 className="ph-tasks__name" id={headingId}>
          {list.name}
        </h4>
        <button
          type="button"
          className="ph-btn ph-btn--small"
          aria-label={editing ? `Finish editing ${list.name}` : `Edit ${list.name}`}
          onClick={() => (editing ? finishEditing() : setEditing(true))}
        >
          {editing ? "Done" : "Edit"}
        </button>
        <p className="ph-tasks__meta">
          {[
            PERIOD_LABELS[list.period],
            ...(list.items.length > 0 ? [`${done} of ${list.items.length} done`] : []),
            ...(note !== null ? [note] : []),
          ].join(" · ")}
        </p>
      </header>

      {editing ? (
        <Editor list={list} owner={owner} own={own} tasks={tasks} onDeleted={onDeleted} />
      ) : list.items.length === 0 ? (
        <p className="ph-tasks__note">Nothing on this list yet.</p>
      ) : (
        <ul className="ph-tasks__items">
          {list.items.map((item) => (
            <li key={item.itemId}>
              <button
                type="button"
                role="checkbox"
                aria-checked={item.done}
                className="ph-tasks__item"
                onClick={() => void tasks.tick(list.listId, item.itemId, item.title, !item.done)}
              >
                <span className="ph-tasks__box" aria-hidden="true">
                  {item.done ? "✓" : ""}
                </span>
                <span className="ph-tasks__item-title">{item.title}</span>
              </button>
            </li>
          ))}
        </ul>
      )}

      {adding ? (
        <AddTask
          listName={list.name}
          onAdd={(title) => tasks.addItem(list.listId, title)}
          onClose={() => setAdding(false)}
        />
      ) : (
        <button
          type="button"
          className="ph-tasks__add-open"
          aria-label={`Add a task to ${list.name}`}
          onClick={() => setAdding(true)}
        >
          <span aria-hidden="true">＋ </span>Add a task
        </button>
      )}
    </article>
  );
}

/* ----------------------------------------------------------------- add -- */

/** Stays open with the field focused, so a list can be typed in one go. */
function AddTask({
  listName,
  onAdd,
  onClose,
}: {
  listName: string;
  onAdd: (title: string) => Promise<boolean>;
  onClose: () => void;
}) {
  const [title, setTitle] = useState("");
  const [saving, setSaving] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = title.trim();
    if (trimmed.length === 0 || saving) return;
    setSaving(true);
    // On a failure the words stay in the field.
    if (await onAdd(trimmed)) setTitle("");
    setSaving(false);
  };

  return (
    <form className="ph-tasks__add" onSubmit={(e) => void submit(e)}>
      <input
        className="ph-tasks__input"
        aria-label={`New task for ${listName}`}
        value={title}
        maxLength={ITEM_TITLE_MAX}
        placeholder="Brush teeth"
        autoFocus
        autoCapitalize="sentences"
        enterKeyHint="done"
        // Read-only, not disabled: disabling drops the focus and the keyboard with it.
        readOnly={saving}
        onChange={(e) => setTitle(e.target.value)}
      />
      <button
        type="submit"
        className="ph-btn ph-tasks__save"
        disabled={saving || title.trim().length === 0}
        onMouseDown={(e) => e.preventDefault()}
      >
        Add
      </button>
      <button type="button" className="ph-btn ph-tasks__icon-btn" aria-label="Stop adding" onClick={onClose}>
        <span aria-hidden="true">✕</span>
      </button>
    </form>
  );
}

/* ---------------------------------------------------------------- edit -- */

function Editor({
  list,
  owner,
  own,
  tasks,
  onDeleted,
}: Pick<TasksListCardProps, "list" | "owner" | "own" | "tasks" | "onDeleted">) {
  const { listId } = list;
  const ownerName = owner?.displayName ?? "The owner";
  const childs = owner?.role === "minor";

  return (
    <div className="ph-tasks__editor">
      <SavedField
        key={`name:${list.name}`}
        label="List name"
        value={list.name}
        max={LIST_NAME_MAX}
        onSave={(name) => tasks.patchList(listId, { name })}
      />
      <TasksPeriodPicker value={list.period} onChange={(period) => void tasks.patchList(listId, { period })} />

      {list.items.length > 0 ? (
        <ul className="ph-tasks__items">
          {list.items.map((item, index) => (
            <li key={item.itemId} className="ph-tasks__edit-row">
              <SavedField
                key={item.title}
                label={`Task: ${item.title}`}
                value={item.title}
                max={ITEM_TITLE_MAX}
                onSave={(title) => tasks.patchItem(listId, item.itemId, { title })}
              />
              <button
                type="button"
                className="ph-btn ph-tasks__icon-btn"
                aria-label={`Move ${item.title} up`}
                disabled={index === 0}
                onClick={() => void tasks.patchItem(listId, item.itemId, { position: index - 1 })}
              >
                <span aria-hidden="true">↑</span>
              </button>
              <button
                type="button"
                className="ph-btn ph-tasks__icon-btn"
                aria-label={`Remove ${item.title}`}
                onClick={() => void tasks.removeItem(listId, item.itemId)}
              >
                <span aria-hidden="true">✕</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}

      {list.canChangeSharing && !childs ? (
        <label className="ph-tasks__check">
          <input
            type="checkbox"
            checked={list.adultsCanSee}
            onChange={(e) => void tasks.patchList(listId, { adultsCanSee: e.target.checked })}
          />
          <span>Let the other adults open it too</span>
        </label>
      ) : null}
      {/* Hidden by an adult. Until it is shared again no adult can open it, so this is the child's alone. */}
      {list.canChangeSharing && childs && own && !list.adultsCanSee ? (
        <div className="ph-tasks__share">
          <p className="ph-tasks__hint">Only you can open this list.</p>
          <button type="button" className="ph-btn" onClick={() => void tasks.patchList(listId, { adultsCanSee: true })}>
            Share with adults again
          </button>
        </div>
      ) : null}
      {list.canChangeSharing && childs && !own ? (
        <TwoStep
          label="Hide from adults"
          question={`Adults will stop seeing “${list.name}”. ${ownerName} can share it again.`}
          yes="Hide it"
          no="Keep it shared"
          onYes={async () => {
            if (await tasks.patchList(listId, { adultsCanSee: false })) onDeleted();
          }}
        />
      ) : null}

      <TwoStep
        label="Delete list"
        question={`Delete “${list.name}” and everything on it?`}
        yes="Delete it"
        no="Keep it"
        onYes={async () => {
          if (await tasks.deleteList(listId)) onDeleted();
        }}
      />
    </div>
  );
}

/** A text field that saves when it is left or Enter is pressed. Emptied, it goes back to what it was. */
function SavedField({
  label,
  value,
  max,
  onSave,
}: {
  label: string;
  value: string;
  max: number;
  onSave: (value: string) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState(value);

  const save = async () => {
    const next = draft.trim();
    if (next === value) return;
    if (next.length === 0 || !(await onSave(next))) setDraft(value);
  };

  return (
    <input
      className="ph-tasks__input"
      aria-label={label}
      value={draft}
      maxLength={max}
      enterKeyHint="done"
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => void save()}
      onKeyDown={(e) => {
        if (e.key === "Enter" && !e.nativeEvent.isComposing) e.currentTarget.blur();
      }}
    />
  );
}

/** A button that asks once more, in place, with the safe answer focused. */
function TwoStep({
  label,
  question,
  yes,
  no,
  onYes,
}: {
  label: string;
  question: string;
  yes: string;
  no: string;
  onYes: () => Promise<void>;
}) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const askRef = useRef<HTMLButtonElement>(null);
  const noRef = useRef<HTMLButtonElement>(null);
  const wasAsking = useRef(false);

  useEffect(() => {
    if (asking) {
      noRef.current?.focus();
      noRef.current?.scrollIntoView({ block: "nearest" });
    } else if (wasAsking.current) {
      askRef.current?.focus();
    }
    wasAsking.current = asking;
  }, [asking]);

  if (!asking) {
    return (
      <button type="button" ref={askRef} className="ph-btn ph-tasks__danger" onClick={() => setAsking(true)}>
        {label}
      </button>
    );
  }
  return (
    <div className="ph-tasks__ask" role="group" aria-label={question}>
      <p>{question}</p>
      <div className="ph-tasks__actions">
        <button type="button" ref={noRef} className="ph-btn" onClick={() => setAsking(false)}>
          {no}
        </button>
        <button
          type="button"
          className="ph-btn ph-tasks__danger"
          disabled={busy}
          onClick={() => {
            setBusy(true);
            void onYes().finally(() => {
              setBusy(false);
              setAsking(false);
            });
          }}
        >
          {yes}
        </button>
      </div>
    </div>
  );
}
