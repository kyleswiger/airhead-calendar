import { useId, useState, type FormEvent } from "react";

import type { MemberIndex } from "../lib/agenda";
import type { Member } from "../types";
import { LIST_NAME_MAX, type CreateTaskListBody, type TaskPeriod } from "./tasksApi";
import { TasksPeriodPicker } from "./TasksPeriodPicker";

interface TasksNewListProps {
  actor: Member | undefined;
  actorId: string;
  members: MemberIndex;
  onCreate: (body: CreateTaskListBody) => Promise<void>;
  onCancel: () => void;
}

/** A name and a time of day. An adult may also make one for a child, or share their own. */
export function TasksNewList({ actor, actorId, members, onCreate, onCancel }: TasksNewListProps) {
  const id = useId();
  const [name, setName] = useState("");
  const [period, setPeriod] = useState<TaskPeriod>("anytime");
  const [ownerId, setOwnerId] = useState(actorId);
  const [shared, setShared] = useState(false);
  const [saving, setSaving] = useState(false);

  const adult = actor?.role === "adult";
  const children = adult ? [...members.values()].filter((m) => m.role === "minor") : [];
  const forSelf = ownerId === actorId;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = name.trim();
    if (trimmed.length === 0 || saving) return;
    setSaving(true);
    await onCreate({
      name: trimmed,
      period,
      ...(forSelf ? {} : { ownerMemberId: ownerId }),
      ...(forSelf && adult ? { adultsCanSee: shared } : {}),
    });
    setSaving(false);
  };

  return (
    <form className="ph-tasks__card ph-tasks__form" aria-label="New list" onSubmit={(e) => void submit(e)}>
      <label className="ph-tasks__label" htmlFor={`${id}-name`}>
        Name
      </label>
      <input
        id={`${id}-name`}
        className="ph-tasks__input"
        value={name}
        maxLength={LIST_NAME_MAX}
        placeholder="Morning"
        autoFocus
        autoCapitalize="sentences"
        enterKeyHint="done"
        onChange={(e) => setName(e.target.value)}
      />

      <TasksPeriodPicker value={period} onChange={setPeriod} />

      {children.length > 0 ? (
        <>
          <label className="ph-tasks__label" htmlFor={`${id}-owner`}>
            Whose list
          </label>
          <select
            id={`${id}-owner`}
            className="ph-tasks__input"
            value={ownerId}
            onChange={(e) => setOwnerId(e.target.value)}
          >
            <option value={actorId}>Mine</option>
            {children.map((m) => (
              <option key={m.memberId} value={m.memberId}>
                {m.displayName}
              </option>
            ))}
          </select>
        </>
      ) : null}

      {adult && forSelf ? (
        <label className="ph-tasks__check">
          <input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} />
          <span>Let the other adults open it too</span>
        </label>
      ) : (
        <p className="ph-tasks__hint">The adults in the family can open this list too.</p>
      )}

      <div className="ph-tasks__actions">
        <button type="submit" className="ph-btn ph-tasks__save" disabled={saving || name.trim().length === 0}>
          Create
        </button>
        <button type="button" className="ph-btn" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
