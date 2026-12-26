"""File one GitHub issue per outbox record (docs/FEEDBACK-TRIAGE-CONTRACT.md § Intake).

    python -m airhead.triage.intake --repo <owner>/<name> [--table airhead]
        [--since-days 30] [--dry-run]

Runs in GitHub Actions, whose logs are public, with a role that can read the outbox and
nothing else. An issue carries its note's id in a comment, so running this twice files
nothing twice.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from airhead.triage.outbox import DynamoOutboxRepo, OutboxRecord

LABELS = ("feedback", "needs-grooming")
MAX_ISSUES_PER_RUN = 10
MAX_ISSUES_LISTED = 500
GH_TIMEOUT_SECONDS = 60

# Both injected, so tests need neither GitHub nor AWS.
Gh = Callable[[Sequence[str]], str]  # arguments after `gh` -> stdout
Fetch = Callable[[date], list[OutboxRecord]]

MARKER_SEARCH = '"feedback-id" in:body'
_MARKER = re.compile(r"<!-- feedback-id: ([A-Za-z0-9_-]{1,64}) -->")
_ISSUE_URL = re.compile(r"/issues/([0-9]+)\s*\Z")


class GhError(Exception):
    pass


@dataclass(slots=True)
class IntakeResult:
    records: int = 0
    skipped: int = 0
    created: list[int] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)  # note ids still without an issue
    error: str | None = None


def run_gh(args: Sequence[str]) -> str:
    try:
        done = subprocess.run(
            ["gh", *args], capture_output=True, text=True, timeout=GH_TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GhError(type(exc).__name__) from None
    if done.returncode:
        raise GhError(f"exit {done.returncode}: {' '.join(done.stderr.split())[:300]}")
    return done.stdout


def run_intake(
    repo: str, *, gh: Gh, fetch: Fetch, today: date, since_days: int, dry_run: bool = False
) -> IntakeResult:
    records = fetch(today - timedelta(days=since_days))
    result = IntakeResult(records=len(records))
    if not records:
        return result
    try:
        filed = _filed(repo, gh)
    except GhError as exc:
        result.error = str(exc)
        return result
    waiting = [r for r in records if r.feedback_id not in filed]
    result.skipped = len(records) - len(waiting)
    result.pending = [r.feedback_id for r in waiting]
    if dry_run:
        return result
    for record in waiting[:MAX_ISSUES_PER_RUN]:
        try:
            result.created.append(_create(repo, record, gh))
        except GhError as exc:
            # Stop, but report the issues that do exist: the grooming job needs their
            # numbers, and the next run will skip them.
            result.error = str(exc)
            break
        result.pending.remove(record.feedback_id)
    return result


def _filed(repo: str, gh: Gh) -> set[str]:
    """Note ids that any issue carries, whatever its labels: a person may change those.

    Asked twice. The listing is always current but stops at the newest issues; the search
    reaches the rest, but its index can miss an issue filed minutes ago.
    """
    listing = ["issue", "list", "--repo", repo, "--state", "all"]
    listing += ["--limit", str(MAX_ISSUES_LISTED), "--json", "body"]
    issues = json.loads(gh(listing)) + json.loads(gh([*listing, "--search", MARKER_SEARCH]))
    return {i for issue in issues for i in _MARKER.findall(issue["body"] or "")}


def _create(repo: str, record: OutboxRecord, gh: Gh) -> int:
    args = ["issue", "create", "--repo", repo]
    args += ["--title", record.title, "--body", issue_body(record)]
    for label in LABELS:
        args += ["--label", label]
    match = _ISSUE_URL.search(gh(args))
    if match is None:
        raise GhError("gh did not print an issue URL")
    return int(match[1])


def issue_body(record: OutboxRecord) -> str:
    source = ["family feedback", record.created_date.isoformat(), f"via {record.via}"]
    if record.surface:
        source.append(record.surface)
    if record.device_class != "unknown":
        source.append(record.device_class)
    return "\n".join(
        [
            f"<!-- feedback-id: {record.feedback_id} -->",
            f"**Source:** {', '.join(source)}",
            f"**Kind:** {record.kind} · **Area:** {record.area}",
            "",
            record.summary,
            "",
            "_Filed automatically from a paraphrase. The note's own wording stays private._",
        ]
    )


def report(result: IntakeResult) -> None:
    created = json.dumps(result.created)
    print(
        json.dumps(
            {"created": result.created, "skipped": result.skipped, "records": result.records}
        )
    )
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as out:
            out.write(f"created={created}\ncount={len(result.created)}\n")


def _positive_int(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def main(argv: list[str] | None = None, *, gh: Gh = run_gh, fetch: Fetch | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m airhead.triage.intake")
    parser.add_argument("--repo", required=True, help="<owner>/<name>")
    parser.add_argument("--table", default="airhead")
    parser.add_argument("--since-days", type=_positive_int, default=30)
    parser.add_argument("--dry-run", action="store_true", help="file nothing")
    args = parser.parse_args(argv)

    result = run_intake(
        args.repo,
        gh=gh,
        fetch=fetch or DynamoOutboxRepo(args.table).list_since,
        today=datetime.now(UTC).date(),
        since_days=args.since_days,
        dry_run=args.dry_run,
    )
    report(result)
    if args.dry_run:
        for feedback_id in result.pending:
            print(f"would file {feedback_id}", file=sys.stderr)
    if result.error:
        print(f"gh failed: {result.error}", file=sys.stderr)
    # A failed job would skip grooming the issues that were filed. Whatever stopped this run
    # stops the next one too, before it files anything, and that one fails.
    return 1 if result.error and not result.created else 0


if __name__ == "__main__":
    raise SystemExit(main())
