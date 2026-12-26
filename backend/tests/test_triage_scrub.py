"""The privacy boundary, tested as an adversary would: everything here is invented."""

from __future__ import annotations

import time

import pytest

from airhead.triage.scrub import MAX_SUMMARY, MAX_TITLE, ScrubRejected, scrub

ROSTER = ["Alex", "Sam", "Riley"]
NOTE = "The clouds on the weather strip look like potatoes, could they be drawn as real clouds"
TITLE = "Redraw the weather icons"
SUMMARY = "A family member finds the icons hard to recognize."


def reason(title: str = TITLE, summary: str = SUMMARY, **kw: object) -> str | None:
    try:
        scrub(title, summary, **{"note": NOTE, "names": ROSTER, **kw})
    except ScrubRejected as exc:
        return exc.reason
    return None


def cleaned(summary: str, **kw: object) -> str:
    return scrub(TITLE, summary, **{"note": NOTE, "names": ROSTER, **kw}).summary


def test_a_clean_paraphrase_is_unchanged() -> None:
    done = scrub(TITLE, SUMMARY, note=NOTE, names=ROSTER)
    assert (done.title, done.summary) == (TITLE, SUMMARY)


@pytest.mark.parametrize(
    "text",
    [
        "Sam wants larger icons.",
        "The icons are too small for sam.",
        "SAM asked for larger icons.",
        "Sam's icons are too small.",
        "Sam\u2019s icons are too small.",
        "Sam\u02bcs icons are too small.",  # an apostrophe Unicode calls a letter
        "Sam`s icons are too small.",
        "Larger icons (Sam).",
        "Larger icons for _Sam_.",
        "Larger icons for **sam**",
        "Larger icons:Sam",
        "The icons are too small for Sam-",
        "S\u200bam wants larger icons.",  # zero-width space
        "Sa\u00adm wants larger icons.",  # soft hyphen
        "S\x00am wants larger icons.",
        "\uff33\uff41\uff4d wants larger icons.",  # full-width letters
        "S\u00e1m wants larger icons.",
        "S#am wants larger icons.",  # only a name once the "#" is gone
        "S<a>m wants larger icons.",
        "Wanted by Sam\nand others.",
    ],
)
def test_a_roster_name_is_rejected(text: str) -> None:
    assert reason(summary=text) == "name"
    assert reason(title=text) == "name"


@pytest.mark.parametrize(
    "text",
    [
        "The same icons, on a sample screen.",
        "Balsam and flotsam.",
        "Alexandrite is a colour.",
        "Sam2 is a firmware name.",
        "Sams is a different word.",
    ],
)
def test_a_name_inside_a_longer_word_is_not_a_name(text: str) -> None:
    assert reason(summary=text) is None


def test_names_shorter_than_three_characters_are_skipped() -> None:
    assert reason(summary="Al and Sa are words here.", names=["Al", "Sa", " X "]) is None


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Sam Rivers", "Sam wants larger icons."),
        ("Sam Rivers", "The Rivers family wants larger icons."),
        ("Alex-Riley", "Alex Riley wants larger icons."),
        ("Riley \N{PARTY POPPER}", "Riley wants larger icons."),
        ("Al\u00e9x", "Alex wants larger icons."),
        ("Alex", "Ale\u0301x wants larger icons."),
        ("S. R.", "S.R. wants larger icons."),
        ("D\u2019Alex", "D'Alex wants larger icons."),
    ],
)
def test_the_forms_a_display_name_takes(name: str, text: str) -> None:
    assert reason(summary=text, names=[name]) == "name"


def test_an_odd_display_name_is_text_and_not_a_pattern() -> None:
    names = [".*", "(((", "Sam (the and) [x]", "\N{PARTY POPPER}" * 4, ""]
    assert reason(summary="The icons and the text are too small.", names=names) is None


@pytest.mark.parametrize(
    "text",
    [
        "Reply to kid@example.com",
        "Reply to kid@localhost",
        "Reply to kid\uff20example",
        "Reply to <kid@example.com>",
    ],
)
def test_an_email_address_is_rejected(text: str) -> None:
    assert reason(summary=text) == "email"


@pytest.mark.parametrize(
    "text",
    [
        "See https://example.com/page",
        "See HTTP://EXAMPLE",
        "See ftp://host",
        "See www.example",
        "See example.com",
        "See the site at oak-school.example/news",
        "See http:<//host",
        "See http:/\u200b/host",
    ],
)
def test_a_url_is_rejected(text: str) -> None:
    assert reason(summary=text) == "url"


@pytest.mark.parametrize(
    "text",
    ["Call 5550123", "Call 555-0123", "Call (555) 555-0123", "Call 555.555.0123", "Id 1<23>45#67"]
    + ["Call \uff15\uff15\uff15\uff10\uff11\uff12\uff13", "Call 555\u2013555\u20130123"],
)
def test_seven_digits_are_rejected(text: str) -> None:
    assert reason(summary=text) == "digits"


@pytest.mark.parametrize(
    "text",
    [
        "Six digits, 123456, are fine.",
        "An event from 10:30-11:45 is cut off, e.g. on the week view.",
        "Version 1.5.0 shows 12 events in 2 columns.",
    ],
)
def test_ordinary_numbers_and_abbreviations_pass(text: str) -> None:
    assert reason(summary=text) is None


def test_length_limits_are_exact() -> None:
    assert reason(title="x" * MAX_TITLE, summary="y" * MAX_SUMMARY) is None
    assert reason(title="x" * (MAX_TITLE + 1)) == "too_long"
    assert reason(summary="y" * (MAX_SUMMARY + 1)) == "too_long"
    # One character that is eighteen once normalized.
    assert reason(title="\ufdfa" * 10) == "too_long"


@pytest.mark.parametrize("text", ["", "  \n ", "#@<>", "\u200b"])
def test_nothing_left_to_say_is_rejected(text: str) -> None:
    assert reason(title=text) == "empty"
    assert reason(summary=text) == "empty"


@pytest.mark.parametrize(
    "text",
    [
        "The clouds on the weather strip are odd.",
        'They wrote "could they be drawn as real clouds".',
        "THE CLOUDS, ON THE WEATHER: STRIP",
        "the clouds on\nthe  weather strip",
        "the clo\u200buds on the weather strip",
        "the clo#uds on the weather strip",
    ],
)
def test_six_words_of_the_note_are_rejected(text: str) -> None:
    assert reason(summary=text) == "copied"
    assert reason(title=text) == "copied"


def test_five_words_of_the_note_are_not() -> None:
    assert reason(summary="A change to the clouds on the weather screen.") is None


def test_an_apostrophe_does_not_hide_a_copy() -> None:
    note = "I can't see what's on Friday's list"
    assert reason(summary="Can\u2019t see whats on Friday's list.", note=note) == "copied"


def test_characters_with_a_meaning_to_github_are_removed() -> None:
    text = "Ping @octocat about #12, [see](x) <b>`now`</b>\x07"
    assert cleaned(text) == "Ping octocat about 12, see(x) bnow/b"
    assert cleaned("\uff20octocat \uff1cb\uff1e \uff03\uff11") == "octocat b 1"


def test_the_result_is_one_line_of_visible_characters() -> None:
    text = "# Heading\r\n\n- item\u2028next\u202egnp\x1b[31m"
    assert cleaned(text) == "Heading - item nextgnp31m"


@pytest.mark.parametrize("text", ["&commat;octocat", "&#64;octocat", "&num;12", "&<lt;b"])
def test_an_html_entity_cannot_bring_a_removed_character_back(text: str) -> None:
    assert reason(summary=text) == "entity"


def test_the_reason_never_quotes_the_text() -> None:
    with pytest.raises(ScrubRejected) as caught:
        scrub("Sam's secret", SUMMARY, note=NOTE, names=ROSTER)
    assert str(caught.value) == "name"


@pytest.mark.parametrize("filler", ["a", " ", "1 ", "a.", "-", "@", "\u0301", "555-", "w", "'"])
def test_hostile_text_is_checked_in_linear_time(filler: str) -> None:
    started = time.monotonic()
    reason(title="x", summary=filler * 100_000, note=filler * 2000)
    reason(title="x", summary=(filler * 400)[:400], note=filler * 2000, names=[filler * 100])
    assert time.monotonic() - started < 1
