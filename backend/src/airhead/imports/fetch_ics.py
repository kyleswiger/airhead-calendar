"""An ICS feed as one short line per event.

A year of a school's feed is mostly alarms, UIDs and timestamps. The model needs the five
fields a person would read, and two conversions are done here because arithmetic is better
done by code: times become household-local, and an all-day DTEND (exclusive in the format)
becomes the last day the event covers.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from airhead.imports.fetch_html import decode_text

MAX_ICS_CHARS = 100_000
# A feed carries years of history. Matches the oldest date the validator accepts.
KEEP_PAST_DAYS = 31
_MAX_FIELD_CHARS = 200
_MAX_EXCEPTIONS = 40


@dataclass(frozen=True, slots=True)
class IcsText:
    text: str
    events: int  # how many are listed
    past: int  # left out because they are over
    truncated: bool


@dataclass(frozen=True, slots=True)
class _Property:
    name: str
    params: str
    value: str


def read_ics(data: bytes, *, tz: str, today: date) -> IcsText:
    zone = ZoneInfo(tz)
    oldest = today - timedelta(days=KEEP_PAST_DAYS)
    name = ""
    lines: list[tuple[str, str]] = []
    past = 0
    for block in _blocks(decode_text(data)):
        if isinstance(block, _Property):
            name = _clean(block.value)
            continue
        try:
            entry = _event(block, zone)
        except OverflowError:  # dates near year 9999, which some exporters use for "forever"
            entry = None
        if entry is None:
            continue
        last, line = entry
        if last is not None and last < oldest:
            past += 1
            continue
        lines.append((line[:16], line))
    lines.sort()

    kept: list[str] = []
    size = 0
    for _, line in lines:
        size += len(line) + 1
        if size > MAX_ICS_CHARS:
            break
        kept.append(line)

    header = [f"Calendar feed: {name or 'unnamed'}. Times are {tz}; end dates are inclusive."]
    if past:
        header.append(f"Already over, so not listed: {past}.")
    if len(kept) < len(lines):
        header.append(f"Too long to list in full: the first {len(kept)} of {len(lines)} events.")
    return IcsText(
        text="\n".join([*header, "", *kept]),
        events=len(kept),
        past=past,
        truncated=len(kept) < len(lines),
    )


def _blocks(text: str) -> Iterator[list[_Property] | _Property]:
    """Each VEVENT's own properties, and the calendar's name when it has one."""
    current: list[_Property] | None = None
    nested = 0
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        head, _, value = _split(line)
        name, _, params = head.partition(";")
        prop = _Property(name.strip().upper(), params, value)
        if prop.name == "BEGIN":
            if prop.value.strip().upper() == "VEVENT":
                current, nested = [], 0
            elif current is not None:
                nested += 1  # an alarm, whose fields would overwrite the event's
        elif prop.name == "END":
            if prop.value.strip().upper() == "VEVENT" and current is not None:
                yield current
                current = None
            elif nested:
                nested -= 1
        elif current is not None and not nested:
            current.append(prop)
        elif current is None and prop.name == "X-WR-CALNAME":
            yield prop


def _split(line: str) -> tuple[str, str, str]:
    """At the first colon outside quotes: `DTSTART;TZID="A:B":2026...`."""
    quoted = False
    for index, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        elif char == ":" and not quoted:
            return line[:index], ":", line[index + 1 :]
    return line, "", ""


def _event(props: list[_Property], zone: ZoneInfo) -> tuple[date | None, str] | None:
    """The event's last day (None when it repeats without a stated end) and its line."""
    first: dict[str, _Property] = {}
    for prop in props:
        first.setdefault(prop.name, prop)
    if "DTSTART" not in first:
        return None
    if "STATUS" in first and first["STATUS"].value.strip().upper() == "CANCELLED":
        return None
    start = _when(first["DTSTART"], zone)
    if start is None:
        return None
    end = _when(first["DTEND"], zone) if "DTEND" in first else None
    if end is None and "DURATION" in first:
        length = _duration(first["DURATION"].value)
        end = start + length if length else None

    if isinstance(start, datetime):
        when, last = f"{start:%Y-%m-%d %H:%M}", start.date()
        if isinstance(end, datetime) and end > start:
            last = end.date()
            when += f"-{end:%H:%M}" if last == start.date() else f" to {end:%Y-%m-%d %H:%M}"
    else:
        when, last = f"{start} all day", start
        # Exclusive in the format; a feed that wrote the same day twice means one day.
        if isinstance(end, date) and not isinstance(end, datetime) and end - start > ONE_DAY:
            last = end - ONE_DAY
            when = f"{start} to {last} all day"

    parts = [when, _text(first, "SUMMARY") or "(no title)"]
    if place := _text(first, "LOCATION"):
        parts.append(f"at {place}")
    finished: date | None = last
    if "RRULE" in first:
        rule = _clean(first["RRULE"].value)
        parts.append(f"repeats {rule}")
        until = re.search(r"UNTIL=(\d{8})", rule, re.I)
        finished = _day(until.group(1)) if until else None
        skipped = [
            day.isoformat()
            for prop in props
            if prop.name == "EXDATE"
            for raw in prop.value.split(",")
            if (day := _day(raw.strip()[:8]))
        ]
        if skipped:
            parts.append(f"except {', '.join(skipped[:_MAX_EXCEPTIONS])}")
    return finished, " | ".join(parts)


ONE_DAY = timedelta(days=1)


def _day(raw: str) -> date | None:
    try:
        return datetime.strptime(raw, "%Y%m%d").date()
    except ValueError:
        return None


def _when(prop: _Property, zone: ZoneInfo) -> date | datetime | None:
    """A date, or a naive datetime on the household's clock."""
    raw = prop.value.strip()
    if len(raw) == 8:
        return _day(raw)
    try:
        moment = datetime.strptime(raw.removesuffix("Z"), "%Y%m%dT%H%M%S")
        if raw.endswith("Z"):
            source: ZoneInfo | None = ZoneInfo("UTC")
        else:
            source = _zone(prop.params)
        if source is None:
            return moment  # floating, or a zone name nobody else knows: as written
        return moment.replace(tzinfo=source).astimezone(zone).replace(tzinfo=None)
    except (ValueError, OverflowError):
        return None


def _zone(params: str) -> ZoneInfo | None:
    match = re.search(r"TZID=\"?([^\";]+)", params, re.I)
    if not match:
        return None
    try:
        return ZoneInfo(match.group(1).strip().lstrip("/"))
    except (KeyError, ValueError, OSError):
        return None


def _duration(raw: str) -> timedelta | None:
    match = re.fullmatch(
        r"\+?P(?:(\d{1,4})W)?(?:(\d{1,4})D)?(?:T(?:(\d{1,5})H)?(?:(\d{1,5})M)?(?:(\d{1,6})S)?)?",
        raw.strip().upper(),
    )
    if not match:
        return None
    weeks, days, hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)


def _text(props: dict[str, _Property], name: str) -> str:
    return _clean(props[name].value) if name in props else ""


def _clean(value: str) -> str:
    value = re.sub(r"\\([nN,;\\])", lambda m: " " if m.group(1) in "nN" else m.group(1), value)
    return " ".join(value.split())[:_MAX_FIELD_CHARS]
