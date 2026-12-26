"""The privacy boundary, tested as an adversary would: everything here is invented."""

from __future__ import annotations

import time

import pytest

from airhead.triage.scrub import (
    _CONTACT,
    MAX_SUMMARY,
    MAX_TITLE,
    ScrubRejected,
    _name_patterns,
    scrub,
)

ROSTER = ["Sam", "Jo", "Alex", "Riley"]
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


# --- names --------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Sam wants larger icons.",
        "The icons are too small for sam.",
        "SAM asked for larger icons.",
        "Sam's icons are too small.",
        "Sam`s icons are too small.",
        "Sams schedule is hidden from others.",
        "The schedule is hidden from Jo.",
        "Jos list is hidden.",
        "Joes list is hidden.",
        "Alexes list is hidden.",
        "Sam2 is hidden.",
        "Sams2 is hidden.",
        "2Sam is hidden.",
        "Larger icons (Sam).",
        "Larger icons for _Sam_.",
        "Larger icons for **sam**",
        "Larger icons:Sam",
        "The icons are too small for Sam-",
        "S-a-m wants larger icons.",
        "S.a.m wants larger icons.",
        "S**am** wants larger icons.",
        "S_a_m's icons are too small.",
        "S a m wants larger icons.",
        "S. A. M. wants larger icons.",
        "J-o wants larger icons.",
        "A.l.e.x wants larger icons.",
        "S--------------------am wants larger icons.",
        "S\x00am wants larger icons.",
        "S#am wants larger icons.",  # only a name once the "#" is gone
        "S<a>m wants larger icons.",
        "Wanted by Sam\nand others.",
        # Two names in one word.
        "SamRiley wants larger icons.",
        "SamAlex wants larger icons.",
        "JoSam wants larger icons.",
        # Five letters: anywhere at all.
        "rileysphone is too small.",
        "The unrileyed icons.",
        "xR.i.l.e.yx",
        "R*il*ey",
        "R i l e y",
        "R[i]l`e`y",
    ],
)
def test_a_roster_name_is_rejected(text: str) -> None:
    assert reason(summary=text) == "name"
    assert reason(title=text) == "name"


@pytest.mark.parametrize(
    "text",
    [
        "A job on the same day hides the sample.",
        "Everyone would enjoy a less complex major view.",
        "Balsam, flotsam and joint events.",
        "It's a matter of taste: the event's a mess at 9 a.m. and 5 p.m.",
        "The s and a and m keys.",
        "Alexandrite is a colour.",
    ],
)
def test_an_ordinary_word_with_a_short_name_in_it_is_not_a_name(text: str) -> None:
    assert reason(summary=text) is None


def test_a_long_name_is_not_found_across_words() -> None:
    names = ["Helen", "Ethan", "Karen"]
    text = "The length is more than it was; break a renewal."
    assert reason(summary=text, names=names) is None
    assert reason(summary="Methane levels", names=names) == "name"


@pytest.mark.parametrize(
    "character",
    [
        "\u0430",  # Cyrillic a
        "\u3164",  # Hangul filler
        "\u2800",  # blank Braille
        "\u20dd",  # combining circle
        "\u200b",
        "\u00ad",
        "\u0301",
        "\uff41",  # full-width a
        "\u2032",  # a prime, which is not in the table
        "\u00e9",
        "\u0085",
        "\N{PARTY POPPER}",
        "\ud800",
    ],
)
def test_only_ascii_is_accepted(character: str) -> None:
    assert reason(summary=f"S{character}m wants larger icons.") == "not_ascii"
    assert reason(title=f"Larger icons{character}") == "not_ascii"


def test_typography_becomes_ascii() -> None:
    done = scrub(
        "Icons \u2013 \u201ctoo small\u201d",
        "A family member\u2019s view\u00a0is cramped\u2014it\u2009needs\u202froom\u2026 "
        "\u2022 icons \u00b7 text \u2212 \u2018both\u2019",
        note=NOTE,
        names=ROSTER,
    )
    assert done.title == 'Icons - "too small"'
    assert done.summary == (
        "A family member's view is cramped-it needs room... - icons - text - 'both'"
    )
    assert (done.title + done.summary).isascii()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Sam\u2019s icons are too small.", "name"),
        ("S\u2014a\u00b7m wants larger icons.", "name"),
        ("Call 555\u20131234", "digits"),
        ("See example\u2026com", "url"),
        ("Clouds\u2014on the\u00a0weather strip", "copied"),
        ("S\u0430m\u2019s icons are too small.", "not_ascii"),  # Cyrillic a
        ("x" * (MAX_SUMMARY - 2) + "\u2026", "too_long"),
    ],
)
def test_typography_hides_nothing(text: str, expected: str) -> None:
    assert reason(summary=text) == expected


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Sam Rivers", "Sam wants larger icons."),
        ("Sam Rivers", "The Rivers family wants larger icons."),
        ("Sam Rivers", "SamRivers wants larger icons."),
        ("Alex-Riley", "Alex Riley wants larger icons."),
        ("Riley \N{PARTY POPPER}", "Riley wants larger icons."),
        ("Al\u00e9x", "Alex wants larger icons."),
        ("Ale\u0301x", "Alex wants larger icons."),
        ("S\u00f8m", "Som wants larger icons."),
        ("S. R.", "S.R. wants larger icons."),
        ("S. R.", "SR wants larger icons."),
        ("SR", "S. R. wants larger icons."),
        ("D\u2019Alex", "D'Alex wants larger icons."),
        ("Sam2", "Sam wants larger icons."),
        ("The", "The wants larger icons."),
        ("Sam and Jo", "Jo wants larger icons."),
    ],
)
def test_the_forms_a_display_name_takes(name: str, text: str) -> None:
    expected = None if name == "The" else "name"
    assert reason(summary=text, names=[name]) == expected


def test_an_odd_display_name_is_text_and_not_a_pattern() -> None:
    names = [".*", "(((", "Sam (the and) [x]", "\N{PARTY POPPER}" * 4, "", "X", "Family"]
    text = "A family member finds the icons and the text of x too small."
    assert reason(summary=text, names=names) is None


# --- contact details and links ------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Reply to kid@example.com", "email"),
        ("Reply to kid@localhost", "email"),
        ("Reply to <kid@example.com>", "email"),
        ("Reply to kid(at)school(dot)org", "email"),
        ("Reply to kid [at] school", "email"),
        ("Reply to kid ( AT ) school", "email"),
        ("Reply to kid at school dot org", "email"),
        ("Reply to kid at oak hill school dot example", "email"),
        ("Reply to kid_at_school_dot_example", "email"),
        ("See https://example.com/page", "url"),
        ("See HTTP://EXAMPLE", "url"),
        ("See ftp://host", "url"),
        ("See www.example", "url"),
        ("See www example", "url"),
        ("See example.com", "url"),
        ("See example .com", "url"),
        ("See example. com", "url"),
        ("See example . com", "url"),
        ("See example... com", "url"),
        ("See example .school", "url"),
        ("See school dot org", "url"),
        ("See oak-school.example/news", "url"),
        ("See example.pdf.com", "url"),
        ("See http:<//host", "url"),
        ("See example.<b>com", "url"),
    ],
)
def test_contact_details_are_rejected(text: str, expected: str) -> None:
    assert reason(summary=text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Call 5550123",
        "Call 555-0123",
        "Call (555) 555-0123",
        "Call 555,1234",
        "Call 555_1234",
        "Call 555*123*4567",
        "Call 555 and then 1234",
        "Call 5 5 5 1 2 3 4",
        "Id 1<23>45#67",
    ],
)
def test_seven_digits_are_rejected_however_they_are_separated(text: str) -> None:
    assert reason(summary=text) == "digits"


def test_the_digits_of_both_fields_count_together() -> None:
    assert reason(title="Call 555", summary="Then 1234") == "digits"
    assert reason(title="Call 555", summary="Then 123") is None


@pytest.mark.parametrize(
    "text",
    [
        "Six digits, 123456, are fine.",
        "An event at 10:30 is cut off, e.g. on the week view.",
        "Version 1.5.0 shows 12 events at a time.",
        "Importing a .pdf or calendar.ics file fails. It should work.",
        "The dot at the top is hard to see.",
        "Saving fails with an HTTP 500 error.",
    ],
)
def test_ordinary_numbers_and_abbreviations_pass(text: str) -> None:
    assert reason(summary=text) is None


@pytest.mark.parametrize(
    "text",
    ["Fixes GH-12", "closes gh-1", "Fixes someone/some-repo#12", "Fixes GH<->1", "Fixes GH-#1"],
)
def test_a_reference_to_an_issue_is_rejected(text: str) -> None:
    assert reason(summary=text) == "reference"
    assert reason(title=text) == "reference"


def test_a_plain_issue_number_is_defused() -> None:
    assert cleaned("Fixes #12") == "Fixes 12"


# --- copies -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Odd clouds on the weather strip.",
        'They wrote "could they be drawn as".',
        "CLOUDS, ON THE WEATHER: STRIP",
        "clouds on\nthe  weather strip",
        "clouds on the weather-strip",
        "clo#uds on the weather strip",
    ],
)
def test_five_words_of_the_note_are_rejected(text: str) -> None:
    assert reason(summary=text) == "copied"
    assert reason(title=text) == "copied"


def test_four_words_of_the_note_are_not() -> None:
    assert reason(summary="A change to clouds on the weather screen.") is None


def test_a_copy_cannot_run_from_the_title_into_the_summary() -> None:
    assert reason(title="Clouds on the", summary="weather strip") == "copied"


@pytest.mark.parametrize("note", ["Add a dark mode", "add a DARK-mode!!", "  Add\na dark mode. "])
def test_a_short_note_cannot_be_published_whole(note: str) -> None:
    assert reason(title="Add a dark mode", note=note) == "copied"
    assert reason(summary="The request is: add a dark mode.", note=note) == "copied"
    assert reason(title="Offer a dark color scheme", note=note) is None


def test_a_note_without_words_cannot_be_copied() -> None:
    assert reason(note="\N{PARTY POPPER}!!") is None


def test_an_apostrophe_or_an_accent_does_not_hide_a_copy() -> None:
    note = "I can\u2019t see what\u2019s on the caf\u00e9 list"
    assert reason(summary="Can't see whats on the list.", note=note) == "copied"
    assert reason(summary="It is whats on the cafe list.", note=note) == "copied"


# --- what is removed, and limits ----------------------------------------------


def test_characters_with_a_meaning_to_github_are_removed() -> None:
    text = "Ping @octocat about #12, [see](x) <b>`now`</b>\x07"
    assert cleaned(text) == "Ping octocat about 12, see(x) bnow/b"


def test_the_result_is_one_line_of_visible_characters() -> None:
    assert cleaned("# Heading\r\n\n- item\tnext\x1b[31m\x7f") == "Heading - item next31m"


@pytest.mark.parametrize("text", ["&commat;octocat", "&#64;octocat", "&num;12", "&<lt;b"])
def test_an_html_entity_cannot_bring_a_removed_character_back(text: str) -> None:
    assert reason(summary=text) == "entity"


def test_length_limits_are_exact_and_apply_after_removal() -> None:
    assert reason(title="x" * MAX_TITLE, summary="y" * MAX_SUMMARY) is None
    assert reason(title="x" * (MAX_TITLE + 1)) == "too_long"
    assert reason(summary="y" * (MAX_SUMMARY + 1)) == "too_long"
    assert reason(title="#" * 9 + "x" * MAX_TITLE) is None


@pytest.mark.parametrize("text", ["", "  \n ", "#@<>", "\x00"])
def test_nothing_left_to_say_is_rejected(text: str) -> None:
    assert reason(title=text) == "empty"
    assert reason(summary=text) == "empty"


def test_the_reason_never_quotes_the_text() -> None:
    with pytest.raises(ScrubRejected) as caught:
        scrub("Sam's secret", SUMMARY, note=NOTE, names=ROSTER)
    assert str(caught.value) == "name"


HOSTILE = ["a", " ", "1 ", "a.", ".", "-", "@", "<", "< ", "at ", "at a ", "dot ", "/", "/a", "#"]
HOSTILE += ["r-", "s-", "ril", "rile ", "&", "gh-", "x y ", "\x00", ". <"]


@pytest.mark.parametrize("filler", HOSTILE)
def test_hostile_text_is_checked_in_linear_time(filler: str) -> None:
    note = (filler * 2000)[:2000]
    names = [*ROSTER, (filler * 50)[:50], "aaaaaaaaaaaa"]
    full = (filler * MAX_SUMMARY)[:MAX_SUMMARY]
    started = time.perf_counter()
    reason(title="x", summary=full, note=note, names=names)
    reason(title="x", summary=f"{full[:200]}{'<' * 20_000}{full[200:]}", note=note, names=names)
    # Each pattern alone too, on more text than the length limits let through.
    patterns = [p for name in names for p in _name_patterns(name)] + [p for _, p in _CONTACT]
    for pattern in patterns:
        pattern.search(filler * 20_000)
    assert time.perf_counter() - started < 1
