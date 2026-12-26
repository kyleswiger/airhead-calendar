"""The privacy boundary: what a paraphrase must not contain before it goes public.

Deterministic on purpose. The model is asked not to name anyone or quote the note; this is
what happens when it does anyway. It rejects rather than repairs, because text with a name
cut out of it still says who it was about, and it rejects what it is unsure about: a note
that is held costs the maintainer a minute, a published name cannot be taken back. The
exception is characters that mean something to GitHub (mentions, links, issue numbers,
tags): those are removed.

Title and summary are checked as one text, so nothing gets by in two halves. Every check
runs on that text as the model wrote it and again as it would be published: removing a
character can hide an email address, and can also assemble a name.

A rejection carries a reason code and never the text, so it is safe to log.

The patterns run over untrusted text, so they are all linear: every repeated class is
possessive, or bounded, or followed by something it cannot itself match.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

MAX_TITLE = 80
MAX_SUMMARY = 400
MIN_NAME = 2
# From this length on a name is rejected even inside another word. Shorter ones are inside
# too many ordinary words ("sam" in "sample") for that.
MIN_NAME_ANYWHERE = 5
COPIED_WORDS = 5
MAX_DIGITS = 6

_REMOVED = str.maketrans("", "", "<>[]`@#")
# What a model writes when it means the ASCII character. Punctuation and spaces only, and
# only these: mapping letters would turn a look-alike into the name it imitates.
_TYPOGRAPHY = str.maketrans(
    {
        **dict.fromkeys("\u2018\u2019\u201a\u201b", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f", '"'),
        **dict.fromkeys("\u2013\u2014\u2212", "-"),  # en dash, em dash, minus
        **dict.fromkeys("\u2022\u00b7", "-"),  # bullet, middle dot
        **dict.fromkeys("\u00a0\u202f\u2009", " "),  # no-break, narrow no-break, thin
        "\u2026": "...",
    }
)
_LINE_BREAKS = str.maketrans(dict.fromkeys("\t\n\v\f\r", " "))
# What people type as an apostrophe. Some of these are letters to Unicode.
_APOSTROPHES = dict.fromkeys(
    map(ord, "\u2018\u2019\u201b\u02b9\u02bb\u02bc\u2032\u00b4\uff07`"), "'"
)
# Letters that do not decompose into an ASCII one and an accent. The published text is
# ASCII, so this is how the names they are in would be spelled there.
_LATIN = str.maketrans(
    {"æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
)

_WORD = re.compile(r"[^\W_]+")
# Words in a display name that are not anyone's name. "family" is also in every paraphrase:
# the prompt asks for "a family member".
_NOT_NAMES = frozenset({"and", "the", "of", "family"})

# Everything below runs on lowercase ASCII.
_FILE_TYPES = "ics|pdf|png|jpg|jpeg|heic|csv"  # an import app talks about these
_TLDS = "com|org|net|edu|gov|io"
_CONTACT: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (reason, re.compile(pattern, re.X))
    for reason, pattern in (
        ("email", r"[^\s@]@[^\s@]"),
        ("email", r"[(\[{<] \s*+ (?:at|dot) \s*+ [)\]}>]"),
        # "kid at school dot org": one to three words in between.
        (
            "email",
            r"(?<![a-z0-9]) at [^a-z0-9]++ (?:[a-z0-9]++ [^a-z0-9]++){1,3}? dot (?![a-z0-9])",
        ),
        ("url", rf"(?<![a-z0-9]) dot [^a-z0-9]++ (?:{_TLDS}) (?![a-z0-9])"),
        ("url", r"://"),
        # Not a bare "http": "an HTTP 500 error" is how a bug gets described, and a real link
        # still needs "://" or a domain, which the rules around this one catch.
        ("url", r"(?<![a-z0-9]) www (?![a-z0-9])"),
        # A domain names a school or a doctor just as well as a link does.
        ("url", rf"\. (?! (?:{_FILE_TYPES}) (?![a-z0-9]) ) [a-z]{{2}}"),
        ("url", rf"\. [^a-z0-9.]++ (?:{_TLDS}) (?![a-z0-9])"),
        # GitHub links these, and "Fixes GH-12" in an issue or a commit closes one.
        ("reference", r"(?<![a-z0-9]) gh-\d"),
        ("reference", r"/ [^\s/\#]*+ \#\d"),
    )
)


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
    title, summary = title.translate(_TYPOGRAPHY), summary.translate(_TYPOGRAPHY)
    done = Scrubbed(title=_clean(title, MAX_TITLE), summary=_clean(summary, MAX_SUMMARY))
    roster = [pattern for name in names for pattern in _name_patterns(name)]
    copied = _copies(note)
    _check(f"{title}\n{summary}", roster, copied)
    _check(f"{done.title}\n{done.summary}", roster, copied)
    return done


def _clean(text: str, limit: int) -> str:
    """One line of printable ASCII, without the characters GitHub gives a meaning."""
    # Look-alike letters, combining marks and invisible characters are endless; ASCII is not.
    if not text.isascii():
        raise ScrubRejected("not_ascii")
    plain = "".join(c for c in text.translate(_LINE_BREAKS) if c.isprintable())
    cleaned = " ".join(plain.translate(_REMOVED).split())
    if not cleaned:
        raise ScrubRejected("empty")
    if len(cleaned) > limit:
        raise ScrubRejected("too_long")
    return cleaned


def _check(text: str, roster: list[re.Pattern[str]], copied: set[tuple[str, ...]]) -> None:
    # "&commat;" is an "@" once GitHub has rendered it.
    if html.unescape(text) != text:
        raise ScrubRejected("entity")
    lower = text.lower()
    # "SamAlex" is two words to whoever reads it.
    parted = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text).lower()
    if any(pattern.search(lower) or pattern.search(parted) for pattern in roster):
        raise ScrubRejected("name")
    for reason, pattern in _CONTACT:
        if pattern.search(lower):
            raise ScrubRejected(reason)
    if sum(c.isdigit() for c in text) > MAX_DIGITS:
        raise ScrubRejected("digits")
    words = _words(text)
    if any(not copied.isdisjoint(_sequences(words, n)) for n in {len(c) for c in copied}):
        raise ScrubRejected("copied")


# --- names --------------------------------------------------------------------


def _name_patterns(name: str) -> list[re.Pattern[str]]:
    """Patterns for each word of a display name, and for all of it ("J. R." has no words)."""
    words = re.findall(r"[a-z]+", _fold(name).translate(_LATIN))
    names = {w for w in [*words, "".join(words)] if len(w) >= MIN_NAME} - _NOT_NAMES
    return [re.compile(pattern) for each in sorted(names) for pattern in _spellings(each)]


def _spellings(name: str) -> list[str]:
    start, end = r"(?<![a-z])", r"(?:'?e?s)?(?![a-z])"  # "sam", "sams", "sam's", "sam2"
    # With punctuation anywhere between the letters: "s-a-m", "s**am**". Not with spaces,
    # or "the length" would contain "helen".
    punctuated = r"[^a-z0-9\s]*+".join(name)
    # With something, spaces included, between all of them: "s a m", "t. j.". Not after an
    # apostrophe inside a word: "it's a m...".
    spaced = r"[^a-z0-9]++".join(name)
    anywhere = len(name) >= MIN_NAME_ANYWHERE
    return [
        punctuated if anywhere else f"{start}{punctuated}{end}",
        f"(?<![a-z0-9]')(?<![a-z0-9]){spaced}{end}",
    ]


# --- copies of the note -------------------------------------------------------


def _copies(note: str) -> set[tuple[str, ...]]:
    """The runs of words that would quote the note: the whole of it when it is short."""
    words = _words(note)
    return _sequences(words, min(COPIED_WORDS, len(words))) if words else set()


def _sequences(words: list[str], length: int) -> set[tuple[str, ...]]:
    return {tuple(words[i : i + length]) for i in range(len(words) - length + 1)}


def _words(text: str) -> list[str]:
    return _WORD.findall(_fold(text).translate(_LATIN).replace("'", ""))


def _fold(text: str) -> str:
    """For comparing only: no case, no accents, no invisible characters, one apostrophe."""
    plain = unicodedata.normalize("NFKD", text.translate(_APOSTROPHES))
    return "".join(
        c for c in plain if c.isspace() or unicodedata.category(c)[0] not in "CM"
    ).casefold()
