"""Filing issues, with `gh` and the outbox replaced by plain functions."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from airhead.triage import intake
from airhead.triage.intake import GhError, issue_body, main, run_gh, run_intake
from airhead.triage.outbox import OutboxRecord

REPO = "someone/some-repo"
TODAY = date(2026, 8, 5)


def make_record(number: int = 1, **kw: Any) -> OutboxRecord:
    fields: dict[str, Any] = {
        "created_at": datetime(2026, 8, 1, tzinfo=UTC) + timedelta(minutes=number),
        "created_date": date(2026, 8, 1),
        "kind": "idea",
        "area": "agenda",
        "title": f"Show moon phase {number}",
        "summary": "A family member would like to see the moon phase.",
        "via": "form",
        "surface": "phone",
        "device_class": "phone",
        "ttl": 2_000_000_000,
    }
    return OutboxRecord(feedback_id=f"fb_{number:012x}", **{**fields, **kw})


class FakeGh:
    """An issue tracker with just enough of `gh` in front of it."""

    def __init__(self, bodies: Sequence[str | None] = (), fail_at: int | None = None) -> None:
        self.bodies = list(bodies)
        self.searched: list[str] = []  # bodies only the search finds
        self.unindexed = False
        self.fail_at = fail_at
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> str:
        assert all(isinstance(a, str) for a in args)
        self.calls.append(list(args))
        if args[:2] == ["issue", "list"]:
            if "--search" not in args:
                return json.dumps([{"body": b} for b in self.bodies])
            found = [] if self.unindexed else [b for b in self.bodies if "feedback-id" in (b or "")]
            return json.dumps([{"body": b} for b in [*found, *self.searched]])
        assert args[:2] == ["issue", "create"]
        if len(self.bodies) == self.fail_at:
            raise GhError("exit 1: label not found")
        self.bodies.append(args[list(args).index("--body") + 1])
        return f"https://github.com/{REPO}/issues/{100 + len(self.bodies)}\n"

    @property
    def creates(self) -> list[list[str]]:
        return [c for c in self.calls if c[1] == "create"]


def run(gh: FakeGh, *records: OutboxRecord, **kw: Any) -> intake.IntakeResult:
    given: dict[str, Any] = {"today": TODAY, "since_days": 30}
    return run_intake(REPO, gh=gh, fetch=lambda since: list(records), **{**given, **kw})


def test_the_issue_is_the_contract() -> None:
    gh = FakeGh()
    result = run(gh, make_record())
    assert result.created == [101]
    listing, search, create = gh.calls
    # No `--label`: a label someone removed must not get the note filed again.
    expected = ["issue", "list", "--repo", REPO, "--state", "all"]
    expected += ["--limit", "500", "--json", "body"]
    assert listing == expected
    assert search == [*expected, "--search", '"feedback-id" in:body']
    body = (
        "<!-- feedback-id: fb_000000000001 -->\n"
        "**Source:** family feedback, 2026-08-01, via form, phone, phone\n"
        "**Kind:** idea · **Area:** agenda\n"
        "\n"
        "A family member would like to see the moon phase.\n"
        "\n"
        "_Filed automatically from a paraphrase. The note's own wording stays private._"
    )
    assert create == (
        ["issue", "create", "--repo", REPO, "--title", "Show moon phase 1", "--body", body]
        + ["--label", "feedback", "--label", "needs-grooming"]
    )


def test_what_is_not_known_is_left_out() -> None:
    body = issue_body(make_record(via="agent", surface=None, device_class="unknown"))
    assert "**Source:** family feedback, 2026-08-01, via agent\n" in body


def test_a_second_run_files_nothing() -> None:
    gh = FakeGh(["written by hand", None])
    records = [make_record(1), make_record(2)]
    assert run(gh, *records).created == [103, 104]
    again = run(gh, *records, make_record(3))
    assert (again.records, again.skipped, again.created) == (3, 2, [105])


def test_a_groomed_issue_with_other_text_and_labels_still_counts() -> None:
    marker = "<!-- feedback-id: fb_000000000001 -->"
    gh = FakeGh([f"## Problem\nRewritten.\n\n{marker}\r\nmore"])
    assert run(gh, make_record(1)).skipped == 1


def test_an_issue_the_search_has_not_indexed_yet_still_counts() -> None:
    gh = FakeGh([issue_body(make_record(1))])
    gh.unindexed = True
    assert run(gh, make_record(1)).skipped == 1


def test_an_issue_too_old_for_the_listing_still_counts() -> None:
    gh = FakeGh()
    gh.searched = [issue_body(make_record(1))]
    assert run(gh, make_record(1)).skipped == 1


def test_at_most_ten_a_run_oldest_first() -> None:
    gh = FakeGh()
    records = [make_record(i) for i in range(1, 14)]
    assert len(run(gh, *records).created) == 10
    assert [c[5] for c in gh.creates] == [f"Show moon phase {i}" for i in range(1, 11)]
    assert run(gh, *records).created == [111, 112, 113]


def test_an_empty_outbox_never_calls_gh() -> None:
    gh = FakeGh()
    result = run(gh)
    assert (result.records, result.created, gh.calls) == (0, [], [])


def test_the_outbox_is_read_from_since_days_ago() -> None:
    asked: list[date] = []
    run_intake(REPO, gh=FakeGh(), fetch=lambda d: asked.append(d) or [], today=TODAY, since_days=7)
    assert asked == [date(2026, 7, 29)]


def test_dry_run_files_nothing() -> None:
    gh = FakeGh()
    result = run(gh, make_record(), dry_run=True)
    assert (result.created, result.pending, gh.creates) == ([], ["fb_000000000001"], [])


def cli(gh: Any, *records: OutboxRecord, extra: Sequence[str] = ()) -> int:
    return main(["--repo", REPO, *extra], gh=gh, fetch=lambda since: list(records))


def test_stdout_and_github_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "output"
    output.write_text("earlier=1\n")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    gh = FakeGh([issue_body(make_record(1))])
    assert cli(gh, make_record(1), make_record(2), make_record(3)) == 0
    line = capsys.readouterr().out
    assert line.endswith("\n") and line.count("\n") == 1
    assert json.loads(line) == {"created": [102, 103], "skipped": 1, "records": 3}
    assert output.read_text() == "earlier=1\ncreated=[102, 103]\ncount=2\n"


def test_nothing_to_do_is_a_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert cli(FakeGh()) == 0
    assert json.loads(capsys.readouterr().out) == {"created": [], "skipped": 0, "records": 0}
    assert output.read_text() == "created=[]\ncount=0\n"


def test_a_failure_halfway_still_reports_what_was_filed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    records = [make_record(i) for i in range(1, 4)]
    gh = FakeGh(fail_at=2)
    assert cli(gh, *records) == 0
    assert output.read_text() == "created=[101, 102]\ncount=2\n"
    assert "label not found" in capsys.readouterr().err
    # Still broken an hour later: nothing filed, and now it says so.
    assert cli(gh, *records) == 1


def test_a_failed_listing_files_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    def broken(args: Sequence[str]) -> str:
        assert args[1] == "list"
        raise GhError("exit 4: not signed in")

    assert cli(broken, make_record()) == 1
    assert json.loads(capsys.readouterr().out)["created"] == []


def test_dry_run_from_the_command_line(capsys: pytest.CaptureFixture[str]) -> None:
    gh = FakeGh()
    assert cli(gh, make_record(), extra=["--dry-run"]) == 0
    shown = capsys.readouterr()
    assert json.loads(shown.out) == {"created": [], "skipped": 0, "records": 1}
    assert shown.err == "would file fb_000000000001\n"
    assert gh.creates == []


def test_gh_runs_without_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(args: Any, **kw: Any) -> Any:
        seen.update(kw, args=args)
        return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    hostile = "$(touch x); `id` && rm -rf"
    assert run_gh(["issue", "create", "--title", hostile]) == "ok"
    assert seen["args"] == ["gh", "issue", "create", "--title", hostile]
    assert not seen.get("shell")


def test_gh_failures_are_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: Any, **kw: Any) -> Any:
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="could not add\nlabel\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(GhError, match="^exit 1: could not add label$"):
        run_gh(["issue", "list"])

    def missing(args: Any, **kw: Any) -> Any:
        raise FileNotFoundError("gh")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(GhError, match="FileNotFoundError"):
        run_gh(["issue", "list"])
