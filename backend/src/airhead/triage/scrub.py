"""The privacy boundary: what a paraphrase must not contain before it goes public.

Deterministic on purpose. The model is asked not to name anyone or quote the note; this is
what happens when it does anyway. It rejects rather than repairs, because text with a name
cut out of it still says who it was about. The exception is characters that mean something
to GitHub (mentions, links, issue numbers, tags): those are removed.

Every check runs on the text as the model wrote it and again on the text that would be
published: removing a character can hide an email address, and can also assemble a name.

A rejection carries a reason code and never the text, so it is safe to log.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

MAX_TITLE = 80
MAX_SUMMARY = 400
MIN_NAME = 3
COPIED_WORDS = 6

_REMOVED = str.maketrans("", "", "<>[]`@#")
# Everything people and keyboards use as an apostrophe. Some of these are letters to
# Unicode, and would otherwise make "Sam's" one long word.
_APOSTROPHES = dict.fromkeys(
    map(ord, "\u2018\u2019\u201b\u02b9\u02bb\u02bc\u2032\u00b4\uff07`"), "'"
)

# All of these are linear: one character class at a time, nothing nested that can overlap.
_WORD = re.compile(r"[^\W_]+")
_EMAIL = re.compile(r"[^\s@]@[^\s@]")
# With a scheme, with www, or bare ("example.com"): a domain names a school or a doctor
# just as well as a link does.
_URL = re.compile(r"://|\bwww\.|[^\W_]\.[^\W\d_]{2,}")
# Seven digits with nothing between them, or spaced the way a phone number is.
_DIGITS = re.compile(r"\d(?:[\s()./+\u2010-\u2015-]{0,3}\d){6}")

# Joining words in a display name ("Sam and Riley"), which are not anyone's name.
_NOT_NAMES = frozenset({"and", "the"})


class ScrubRejected(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Scrubbed:
    title: str
    summary: str


def scrub(title: str, summary: str, *, note: str, names: Iterable[str]) -> Scrubbed:
    """The publishable title and summary, or `ScrubRejected`."""
    roster = [pattern for name in names for pattern in _name_patterns(name)]
    copied = _sequences(note)
    return Scrubbed(
        title=_scrub_field(title, MAX_TITLE, roster, copied),
        summary=_scrub_field(summary, MAX_SUMMARY, roster, copied),
    )


def _scrub_field(
    text: str, limit: int, roster: list[re.Pattern[str]], copied: set[tuple[str, ...]]
) -> str:
    # First, so that nothing below ever works on more than a few hundred characters.
    if len(text) > limit:
        raise ScrubRejected("too_long")
    cleaned = _clean(text)
    if not cleaned:
        raise ScrubRejected("empty")
    if len(cleaned) > limit:  # compatibility characters can expand
        raise ScrubRejected("too_long")
    for version in (text, cleaned):
        _check(version, roster, copied)
    return cleaned


def _check(text: str, roster: list[re.Pattern[str]], copied: set[tuple[str, ...]]) -> None:
    # "&commat;" is an "@" once GitHub has rendered it.
    if html.unescape(text) != text:
        raise ScrubRejected("entity")
    folded = _fold(text)
    if any(pattern.search(folded) for pattern in roster):
        raise ScrubRejected("name")
    if _EMAIL.search(folded):
        raise ScrubRejected("email")
    if _URL.search(folded):
        raise ScrubRejected("url")
    if _DIGITS.search(folded):
        raise ScrubRejected("digits")
    if not copied.isdisjoint(_sequences(text)):
        raise ScrubRejected("copied")


def _clean(text: str) -> str:
    """One line, without control, invisible or special characters."""
    # Normalized first: a full-width "@" is an "@" to whoever reads it.
    normal = unicodedata.normalize("NFKC", text)
    return " ".join(_visible(normal).translate(_REMOVED).split())


def _visible(text: str) -> str:
    return "".join(
        " " if c.isspace() else c
        for c in text
        if c.isspace() or not unicodedata.category(c).startswith("C")
    )


def _fold(text: str) -> str:
    """For comparing only: no case, no accents, one kind of apostrophe, single spaces."""
    plain = unicodedata.normalize("NFKD", _visible(text.translate(_APOSTROPHES)))
    bare = "".join(c for c in plain if unicodedata.category(c) != "Mn")
    return " ".join(bare.casefold().split())


def _name_patterns(name: str) -> list[re.Pattern[str]]:
    """The whole display name, and each of its words: "Sam" gives "Sam Rivers" away too."""
    folded = _fold(name)
    words = _WORD.findall(folded)
    if not words or len(folded) < MIN_NAME:
        return []
    found = {r"[\W_]{1,3}".join(map(re.escape, words))}
    found |= {re.escape(w) for w in words if len(w) >= MIN_NAME and w not in _NOT_NAMES}
    # Not `\b`: an underscore would count as part of the word and hide the name.
    return [re.compile(rf"(?<![^\W_]){each}(?![^\W_])") for each in sorted(found)]


def _sequences(text: str) -> set[tuple[str, ...]]:
    words = _WORD.findall(_fold(text).replace("'", ""))
    return {tuple(words[i : i + COPIED_WORDS]) for i in range(len(words) - COPIED_WORDS + 1)}
