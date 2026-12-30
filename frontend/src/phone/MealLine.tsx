import { formatMonthDay, formatWeekdayLong } from "../lib/format";
import { dinnerLine } from "../meals/format";
import type { MealsState } from "../meals/useMeals";
import "./phone-meals.css";

interface MealLineProps {
  date: string;
  dinners: MealsState;
  /** Opens the sheet for this day. Absent: the line is only for reading. */
  onEdit?: (date: string) => void;
}

/** The day's dinner under its heading in the agenda. */
export function MealLine({ date, dinners, onEdit }: MealLineProps) {
  const meal = dinners.meals.get(date);
  const text = meal === undefined ? null : dinnerLine(meal, dinners.meals);

  if (onEdit === undefined) return text === null ? null : <p className="ph-dinner">{text}</p>;
  if (text === null && !dinners.known(date)) return null;

  const day = `${formatWeekdayLong(date)}, ${formatMonthDay(date)}`;
  return (
    <button
      type="button"
      className={text === null ? "ph-dinner ph-dinner--edit ph-dinner--none" : "ph-dinner ph-dinner--edit"}
      data-dinner={date}
      aria-label={text === null ? `Plan dinner for ${day}` : `${text}. Change dinner for ${day}`}
      onClick={() => onEdit(date)}
    >
      <span>{text ?? "Plan dinner"}</span>
    </button>
  );
}
