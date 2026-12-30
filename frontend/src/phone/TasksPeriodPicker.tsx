import { useId } from "react";

import type { TaskPeriod } from "./tasksApi";

export const PERIOD_LABELS: Readonly<Record<TaskPeriod, string>> = {
  morning: "Morning",
  anytime: "Anytime",
  evening: "Evening",
};

const PERIODS: readonly TaskPeriod[] = ["morning", "anytime", "evening"];

export function TasksPeriodPicker({ value, onChange }: { value: TaskPeriod; onChange: (next: TaskPeriod) => void }) {
  const name = useId();
  return (
    <fieldset className="ph-tasks__periods">
      <legend className="ph-tasks__label">When</legend>
      {PERIODS.map((period) => (
        <label key={period} className="ph-tasks__period">
          <input type="radio" name={name} checked={value === period} onChange={() => onChange(period)} />
          <span>{PERIOD_LABELS[period]}</span>
        </label>
      ))}
    </fieldset>
  );
}
