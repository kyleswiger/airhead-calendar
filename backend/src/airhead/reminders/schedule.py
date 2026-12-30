"""When a household is reminded (docs/REMINDERS-CONTRACT.md § Settings).

Everything here is household local: callers convert the instant to `AIRHEAD_TZ` first,
which is what decides whose "today" and which weekday it is.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, datetime

from airhead.repo.reminders import ReminderSettings

EARLIEST = "06:00"
LATEST = "20:45"
# A run that starts late may still send, but nobody's phone buzzes after this.
CLOSING = "21:00"
MAX_NO_SCHOOL_DATES = 120

_TIME = re.compile(r"[0-2][0-9]:(?:00|15|30|45)")


class SettingsError(ValueError):
    """Settings we do not accept. The message is written for the person changing them."""


def clean_settings(settings: ReminderSettings) -> ReminderSettings:
    """The settings as they are stored: sorted, without repeats. Raises `SettingsError`."""
    if not all(1 <= day <= 7 for day in settings.school_days):
        raise SettingsError("School days are numbered 1 (Monday) to 7 (Sunday).")
    for value in (settings.school_day_time, settings.other_day_time):
        # `HH:MM` sorts as text in the order of the clock.
        if not _TIME.fullmatch(value) or not EARLIEST <= value <= LATEST:
            raise SettingsError(
                f"Reminder times are on a quarter hour between {EARLIEST} and {LATEST}."
            )
    no_school = tuple(sorted(set(settings.no_school_dates)))
    if len(no_school) > MAX_NO_SCHOOL_DATES:
        raise SettingsError(f"At most {MAX_NO_SCHOOL_DATES} no-school dates can be kept.")
    return replace(
        settings,
        school_days=tuple(sorted(set(settings.school_days))),
        no_school_dates=no_school,
    )


def is_school_day(settings: ReminderSettings, day: date) -> bool:
    return day.isoweekday() in settings.school_days and day not in settings.no_school_dates


def reminder_time(settings: ReminderSettings, day: date) -> str:
    return settings.school_day_time if is_school_day(settings, day) else settings.other_day_time


def may_remind(settings: ReminderSettings, now_local: datetime) -> bool:
    clock = now_local.strftime("%H:%M")
    return settings.enabled and reminder_time(settings, now_local.date()) <= clock < CLOSING
