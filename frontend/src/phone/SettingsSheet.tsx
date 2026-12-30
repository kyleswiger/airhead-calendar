import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";

import { chooseTheme, currentTheme } from "../theme/theme";
import { THEMES, type ThemeId } from "../theme/themes";
import "./phone-settings.css";

interface SettingsSheetProps {
  onClose: () => void;
  /** More sections, shown after Theme. Give each the `ph-set__section` class. */
  children?: ReactNode;
}

const FOCUSABLE = ["a[href]", "button", "input", "select", "textarea"].map((tag) => `${tag}:not([disabled])`).join(", ");

/**
 * This device's settings. Covers the whole shell; `PhoneApp` makes everything
 * behind it inert.
 */
export function SettingsSheet({ onClose, children }: SettingsSheetProps) {
  const titleId = useId();
  const themeId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const [theme, setTheme] = useState<ThemeId>(currentTheme);

  // On the sheet, not a control in it: nothing here is the obvious next tap.
  useLayoutEffect(() => dialogRef.current?.focus(), []);

  // On the document and in the capture phase: focus may be on <body>, and the
  // routines panel behind this has an Escape handler of its own.
  useEffect(() => {
    const onEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing) return;
      event.preventDefault();
      event.stopPropagation();
      onClose();
    };
    document.addEventListener("keydown", onEscape, true);
    return () => document.removeEventListener("keydown", onEscape, true);
  }, [onClose]);

  const onKeyDown = (event: ReactKeyboardEvent<HTMLElement>) => {
    if (event.key !== "Tab") return;
    const dialog = dialogRef.current;
    if (dialog === null) return;
    const items = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
      (el) => el.getClientRects().length > 0,
    );
    const first = items[0];
    const last = items[items.length - 1];
    if (first === undefined || last === undefined) return;
    const active = document.activeElement;
    if (event.shiftKey && (active === first || active === dialog)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  return (
    <div
      className="ph-set"
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <div className="ph-set__bar">
        <h2 className="ph-set__title" id={titleId}>
          Settings
        </h2>
        <button type="button" className="ph-btn ph-set__done" onClick={onClose}>
          Done
        </button>
      </div>

      <div className="ph-set__body">
        <section className="ph-set__section" aria-labelledby={themeId}>
          <h3 className="ph-set__heading" id={themeId}>
            Theme
          </h3>
          <p className="ph-set__about">Colors on this phone only.</p>
          <div className="ph-set__themes" role="group" aria-labelledby={themeId}>
            {THEMES.map(({ id, label }) => (
              <button
                key={id}
                type="button"
                className="ph-set__theme"
                aria-pressed={theme === id}
                onClick={() => {
                  chooseTheme(id);
                  setTheme(id);
                }}
              >
                {/* Drawn in the theme's own colors, whichever one is on. */}
                <span className="ph-set__swatch" data-theme-swatch={id} aria-hidden="true">
                  <span className="ph-set__sample">Aa</span>
                  <span className="ph-set__sample-line" />
                </span>
                <span className="ph-set__label">{label}</span>
              </button>
            ))}
          </div>
        </section>
        {children}
      </div>
    </div>
  );
}
