import { dinnerLine, type MealIndex } from "../meals/format";
import "./dinner-line.css";

interface DinnerLineProps {
  date: string;
  meals: MealIndex;
}

/** The day's dinner on the kitchen screen: to be read, not tapped. Nothing when none is planned. */
export function DinnerLine({ date, meals }: DinnerLineProps) {
  const meal = meals.get(date);
  return meal === undefined ? null : <p className="dinner-line">{dinnerLine(meal, meals)}</p>;
}
