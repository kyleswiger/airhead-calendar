"""The agent's note-link guard and the worker's note-link finder must agree.

`start_import` refuses a note containing a link the person did not type
(`agent/tools.py`), and the import worker offers every link it finds in a note to its
reader (`imports/extract.py`). They are two regexes in two modules. If the worker's ever
matched something the guard's did not, a link planted by calendar text could ride into a
job inside the note, which is the bypass this file exists to keep closed.
"""

from __future__ import annotations

import re

import pytest

from airhead.agent import tools
from airhead.imports import extract


def test_the_guard_is_the_workers_pattern_widened_only_by_http() -> None:
    assert tools._NOTE_LINK.pattern.replace("https?", "https") == extract._URL.pattern
    assert tools._NOTE_LINK.flags & re.IGNORECASE
    assert extract._URL.flags & re.IGNORECASE


@pytest.mark.parametrize(
    "note",
    [
        "see https://school.example/cal and HTTPS://Other.example/x?y=1.",
        "xhttps://glued.example/a,https://b.example/c",
        "(https://wiki.example/Band_(school)) `https://tick.example/z`",
        "http://plain.example/a https://a.example/?u=https://inner.example/b",
        "no links here, just www.example.org and school.example/calendars",
    ],
)
def test_everything_the_worker_would_open_is_seen_by_the_guard(note: str) -> None:
    seen = set(tools._NOTE_LINK.findall(note))
    for link in extract._URL.findall(note):
        assert link in seen
