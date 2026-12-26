"""Owner-run household admin against the live table. Not deployed; nothing imports it.

    cd backend
    .venv/bin/python -m airhead.admin add-member --household hh_family \\
        --id mem_kim --name Kim --role adult --color '#7aa2f7'
    .venv/bin/python -m airhead.admin list-members --household hh_family
    .venv/bin/python -m airhead.admin move-event --from hh_1 --to hh_family \\
        --event evt_... --owner mem_kim
    .venv/bin/python -m airhead.admin list-feedback --household hh_family --limit 20
    .venv/bin/python -m airhead.admin triage-feedback --household hh_family --dry-run
    .venv/bin/python -m airhead.admin mark-feedback --household hh_family \\
        --id fb_... --status manual

Real names go in as arguments, never into this repo (it is public). Runs with your own
AWS credentials; the table name comes from AIRHEAD_TABLE (default `airhead`).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import replace
from datetime import UTC, datetime

from airhead.domain import Member, MemberRole
from airhead.repo.dynamo import DynamoEventRepo, DynamoMemberRepo
from airhead.repo.feedback import DEFAULT_LIMIT, DynamoFeedbackRepo
from airhead.triage import worker
from airhead.triage.outbox import DynamoOutboxRepo

_MEMBER_ID = re.compile(r"^mem_[a-z0-9_]{1,40}$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
# More notes than the daily cap lets a household keep in the year they are stored.
_ALL_NOTES = 10_000


def _add_member(args: argparse.Namespace) -> int:
    if not _MEMBER_ID.match(args.id):
        print("--id must look like mem_<lowercase>", file=sys.stderr)
        return 2
    if not _COLOR.match(args.color):
        print("--color must be #rrggbb", file=sys.stderr)
        return 2
    member = Member(
        member_id=args.id,
        household_id=args.household,
        display_name=args.name,
        role=MemberRole(args.role),
        color=args.color,
    )
    DynamoMemberRepo().put(member)
    print(f"put {member.member_id} ({member.role.value}) in {member.household_id}")
    return 0


def _list_members(args: argparse.Namespace) -> int:
    for m in DynamoMemberRepo().list(args.household):
        print(f"{m.member_id}\t{m.role.value}\t{m.color}\t{m.display_name}")
    return 0


def _move_event(args: argparse.Namespace) -> int:
    """Copy an event into another household and tombstone the original.

    For lifting a real event someone typed into the public demo into the private
    household. Owner (and `involves`) must be re-pointed at the target roster, since
    member ids differ between households.
    """
    events, members = DynamoEventRepo(), DynamoMemberRepo()
    source = events.get(args.src, args.event)
    if source is None or source.deleted_at is not None:
        print(f"{args.event} not found in {args.src}", file=sys.stderr)
        return 1
    if members.get(args.dst, args.owner) is None:
        print(f"{args.owner} is not a member of {args.dst}", file=sys.stderr)
        return 1
    events.put(
        replace(
            source,
            household_id=args.dst,
            owner_member_id=args.owner,
            involves=[args.owner],
            created_by=args.owner,
        )
    )
    events.delete(args.src, args.event, at=datetime.now(UTC))
    print(f"moved {args.event}: {args.src} -> {args.dst} (owner {args.owner})")
    return 0


def _list_feedback(args: argparse.Namespace) -> int:
    for note in DynamoFeedbackRepo().list_recent(args.household, limit=args.limit):
        via = f"{note.source}/{note.surface or '-'}"
        sent = "notified" if note.notified else "not-notified"
        when = note.created_at.isoformat(timespec="seconds")
        status = note.triage_status or "-"
        print(f"{when}\t{note.member_id}\t{via}\t{sent}\t{status}\t{note.feedback_id}")
        for line in note.text.splitlines():
            print(f"    {line}")
    return 0


def _triage_feedback(args: argparse.Namespace) -> int:
    """One sweep of the triage worker, here instead of in its Lambda."""
    swept = worker.run_sweep(
        args.household,
        notes=DynamoFeedbackRepo(),
        members=DynamoMemberRepo(),
        outbox=DynamoOutboxRepo(),
        paraphrase=worker.build_paraphraser(),
        clock=lambda: datetime.now(UTC),
        tz=os.environ.get("AIRHEAD_TZ", "America/New_York"),
        dry_run=args.dry_run,
    )
    for result in swept.results:
        print("\t".join(filter(None, [result.feedback_id, result.status, result.reason])))
    return 1 if any(r.status in (worker.ERROR, worker.STORE_ERROR) for r in swept.results) else 0


def _mark_feedback(args: argparse.Namespace) -> int:
    repo = DynamoFeedbackRepo()
    recent = repo.list_recent(args.household, limit=_ALL_NOTES)
    note = next((n for n in recent if n.feedback_id == args.id), None)
    if note is None:
        print(f"{args.id} not found in {args.household}", file=sys.stderr)
        return 1
    if args.status == worker.RETRY:
        repo.clear_triage(note)
    else:
        repo.mark_triage(
            note, status=args.status, at=datetime.now(UTC), attempts=note.triage_attempts
        )
    print(f"{note.feedback_id}: {note.triage_status or '-'} -> {args.status}")
    if note.triage_status == worker.PUBLISHED:
        # The status is a record, not a recall.
        print(
            "This note was already published: its outbox record, and any issue filed from it, "
            "are still there.",
            file=sys.stderr,
        )
    return 0


def _positive_int(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m airhead.admin", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    add = sub.add_parser("add-member", help="create or replace a roster member")
    add.add_argument("--household", required=True)
    add.add_argument("--id", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--role", choices=[r.value for r in MemberRole], required=True)
    add.add_argument("--color", required=True)
    add.set_defaults(fn=_add_member)

    ls = sub.add_parser("list-members", help="print a household's roster")
    ls.add_argument("--household", required=True)
    ls.set_defaults(fn=_list_members)

    mv = sub.add_parser("move-event", help="move one event between households")
    mv.add_argument("--from", dest="src", required=True)
    mv.add_argument("--to", dest="dst", required=True)
    mv.add_argument("--event", required=True)
    mv.add_argument("--owner", required=True, help="owner member id in the target household")
    mv.set_defaults(fn=_move_event)

    fb = sub.add_parser("list-feedback", help="print notes to the maintainer, newest first")
    fb.add_argument("--household", required=True)
    fb.add_argument("--limit", type=_positive_int, default=DEFAULT_LIMIT)
    fb.set_defaults(fn=_list_feedback)

    tr = sub.add_parser("triage-feedback", help="run one triage sweep over untriaged notes")
    tr.add_argument("--household", required=True)
    tr.add_argument(
        "--dry-run", action="store_true", help="print what would happen (still calls the model)"
    )
    tr.set_defaults(fn=_triage_feedback)

    mk = sub.add_parser("mark-feedback", help="set a note's triage status by hand")
    mk.add_argument("--household", required=True)
    mk.add_argument("--id", required=True)
    mk.add_argument(
        "--status",
        choices=[worker.MANUAL, worker.HELD, worker.PRIVATE, worker.NOTED, worker.RETRY],
        required=True,
        help="retry = untriaged again, for the next sweep to pick up",
    )
    mk.set_defaults(fn=_mark_feedback)

    args = parser.parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
