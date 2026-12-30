import { useId, useState } from "react";

import { type Realm, usingFixture } from "../api";
import type { Member } from "../types";
import { RemindersSettings } from "./RemindersSettings";
import { remindersAllowed, remindersOffered } from "./remindersPolicy";
import { type DeviceState, type ReminderNote, useReminders } from "./useReminders";
import "./phone-reminders.css";

interface RemindersCardProps {
  realm: Realm;
  actorId: string;
  actor: Member | undefined;
}

const STATE: Readonly<Record<DeviceState, string>> = {
  checking: "",
  off: "Off",
  on: "On",
  blocked: "Blocked",
  unsupported: "Not available here",
};

/**
 * Push reminders for routines (`docs/REMINDERS-CONTRACT.md`), closed until
 * tapped. The top half is this device for the member the phone is acting as;
 * adults get the household's settings below it.
 */
export function RemindersCard({ realm, actorId, actor }: RemindersCardProps) {
  const { config, device, busy, note, turnOn, turnOff, sendTest, save } = useReminders(
    remindersAllowed(realm, usingFixture),
    actorId,
  );
  const [open, setOpen] = useState(false);
  const bodyId = useId();
  if (config === null || !remindersOffered(realm, usingFixture, config)) return null;

  const on = device === "on";
  return (
    <section className="ph-rem" aria-label="Reminders" data-open={open ? "" : undefined}>
      <h2 className="ph-rem__heading">
        <button
          type="button"
          className="ph-rem__toggle"
          aria-expanded={open}
          aria-controls={bodyId}
          onClick={() => setOpen((was) => !was)}
        >
          <span className="ph-rem__title">Reminders</span>
          <span className="ph-rem__state">{STATE[device]}</span>
          <span className="ph-rem__chevron" aria-hidden="true">
            ▾
          </span>
        </button>
      </h2>

      <div className="ph-rem__body" id={bodyId} hidden={!open}>
        <p className="ph-rem__who">Reminders for {actor?.displayName ?? "you"} on this device</p>

        {device === "unsupported" ? (
          <p className="ph-rem__text">
            This browser can’t show reminders. On an iPhone or iPad, add Airhead to the Home Screen first (Share, then
            Add to Home Screen), then open it from there and come back to this page.
          </p>
        ) : device === "blocked" ? (
          <p className="ph-rem__text">
            Notifications from Airhead are blocked on this device. Allow them in its notification settings, then come
            back here.
          </p>
        ) : (
          <>
            <p className="ph-rem__text">
              One notification when a routine you’re part of comes due. It shows only the routine’s name. A watch shows
              it too when it mirrors the phone.
            </p>
            {on && !config.settings.enabled ? (
              <p className="ph-rem__text">Reminders are switched off for the whole family right now.</p>
            ) : null}
            {device !== "checking" ? (
              // Not `disabled` while busy: that would drop the keyboard's place on the page.
              <div className="ph-rem__actions">
                <button
                  type="button"
                  className={on ? "ph-btn" : "ph-btn ph-rem__primary"}
                  aria-disabled={busy !== null}
                  onClick={() => {
                    if (busy === null) void (on ? turnOff() : turnOn());
                  }}
                >
                  {busy === "on"
                    ? "Turning on…"
                    : busy === "off"
                      ? "Turning off…"
                      : on
                        ? "Turn off"
                        : "Turn on reminders on this device"}
                </button>
                {on ? (
                  <button
                    type="button"
                    className="ph-btn"
                    aria-disabled={busy !== null}
                    onClick={() => {
                      if (busy === null) void sendTest();
                    }}
                  >
                    {busy === "test" ? "Sending…" : "Send a test"}
                  </button>
                ) : null}
              </div>
            ) : null}
          </>
        )}
        <NoteLine note={note} about="device" />

        {config.canEditSettings ? (
          <RemindersSettings settings={config.settings} busy={busy !== null} saving={busy === "save"} onSave={save}>
            <NoteLine note={note} about="settings" />
          </RemindersSettings>
        ) : null}
      </div>
    </section>
  );
}

/** Always in the page, so a screen reader hears it change. */
function NoteLine({ note, about }: { note: ReminderNote | null; about: ReminderNote["about"] }) {
  const mine = note !== null && note.about === about ? note : null;
  return (
    <p className="ph-rem__note" role="status" data-failed={mine?.failed === true ? "" : undefined}>
      {mine?.text}
    </p>
  );
}
