"""Around the grooming model: its inputs, and everything its output is allowed to do.

    python -m airhead.triage.groom prepare --repo <owner>/<name> --issue <n> --dir .groom
    python -m airhead.triage.groom apply   --repo <owner>/<name> --issue <n> --dir .groom

docs/FEEDBACK-TRIAGE-CONTRACT.md § Grooming. The model reads public text, holds no token and
runs no commands: it leaves files. `apply` is the security boundary. It treats those files as
hostile, refuses the whole result before touching GitHub, and then makes every change itself.

Both run from the root of the checkout. The logs are public, so a refusal names the rule and
the file, never the text.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from airhead.triage.intake import GhError, run_gh

BRANCH = "docs/roadmap-triage"
ROADMAP = "docs/ROADMAP.md"
PR_TITLE = "docs: roadmap update from feedback"
# The model cannot know the number of an issue that does not exist yet. It writes this.
SECOND = "SECOND_ISSUE"

MAX_CHARS = 20_000
MAX_ROADMAP_LINES = 12
MAX_TITLE = 200
MAX_SOURCE = 300
MAX_KNOWN_BODY = 600
MAX_ISSUES_LISTED = 500
GIT_TIMEOUT_SECONDS = 120

# Injected, so tests need no GitHub.
Runner = Callable[[Sequence[str]], str]  # arguments after `gh` or `git` -> stdout

_TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
_ACTIONS = frozenset({"groom", "duplicate", "question", "unsure"})
_KEYS = frozenset(
    {"action", "title", "size", "duplicate_of", "body_file", "comment_file", "second"}
)
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_MARKER = re.compile(r"<!-- feedback-id: [A-Za-z0-9_-]{1,64} -->")  # as intake writes it
_SOURCE = re.compile(r"^\*\*Source:\*\*.*$", re.MULTILINE)
# GitHub decodes entities before it looks for mentions, so this is an "@" too. The numbered
# ones are refused altogether.
_AT = re.compile(r"@|&commat;?", re.IGNORECASE)
_SECOND = re.compile(rf"(?<![A-Za-z0-9_]){SECOND}(?![A-Za-z0-9_])")
_CREDENTIAL = re.compile(
    r"gh[oprsu]_[A-Za-z0-9]|github_pat_|(?:AKIA|ASIA)[A-Z0-9]{4}|sk-ant-|-----BEGIN"
)

# The kinds of line that may be added to the roadmap, and what none of them may contain.
_ROW = re.compile(r"\|.*\|")
_ITEM = re.compile(r"(?:[-*+]|[0-9]{1,3}[.)]) +\S.*")
_CONTINUATION = re.compile(r" {2,}\S.*")
_MARKUP = re.compile(r"[<>]|```|~~~")
_HEADING = re.compile(r"(?:\s|[-*+]\s|[0-9]{1,3}[.)]\s)*#{1,6}(?:\s|\Z)|\s*(?:=+|-+)\s*\Z")

# The model's rules keep it out of `.git`; this keeps a hook or a monitor planted there from
# running with the token in reach anyway.
_GIT = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]
_IDENTITY = [
    *("-c", "user.name=github-actions[bot]"),
    *("-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"),
]
# For the push only: git asks `gh`, which reads GH_TOKEN. Nothing is stored and the token is
# never an argument. The empty entry drops any helper configured before this one.
_CREDENTIALS = [
    *("-c", "credential.https://github.com.helper="),
    *("-c", "credential.https://github.com.helper=!gh auth git-credential"),
]


class GitError(Exception):
    pass


class Refused(Exception):
    """The result breaks a rule. Nothing has been changed on GitHub."""


def run_git(args: Sequence[str], *, cwd: Path | None = None) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(
            ["git", *_GIT, *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
            cwd=cwd,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(type(exc).__name__) from None
    if done.returncode:
        raise GitError(f"exit {done.returncode}: {' '.join(done.stderr.split())[:300]}")
    return done.stdout


# --- prepare ---------------------------------------------------------------------------------


def prepare(repo: str, issue: int, work: Path, *, gh: Runner, git: Runner) -> str | None:
    """Write the model's inputs and check out the rolling branch, or say why to skip."""
    found = _view(repo, issue, "number,title,body,labels,state,url,comments", gh)
    if reason := _nothing_to_do(found):
        return reason

    for name in ("in", "out"):
        shutil.rmtree(work / name, ignore_errors=True)
        (work / name).mkdir(parents=True)
    _write_json(
        work / "in" / "issue.json",
        {
            "number": found["number"],
            "title": found["title"],
            "body": found["body"] or "",
            "labels": _labels(found),
            "comments": [
                {"author_association": c["authorAssociation"], "body": c["body"]}
                for c in found["comments"]
                if c["authorAssociation"] in _TRUSTED
            ],
        },
    )
    listed = gh(
        ["issue", "list", "--repo", repo, "--label", "groomed", "--state", "open"]
        + ["--limit", str(MAX_ISSUES_LISTED), "--json", "number,title,labels,body"]
    )
    _write_json(
        work / "in" / "known-issues.json",
        [
            {
                "number": known["number"],
                "title": known["title"],
                "labels": _labels(known),
                "body": (known["body"] or "")[:MAX_KNOWN_BODY],
            }
            for known in json.loads(listed)
            if known["number"] != issue
        ],
    )

    # The checkout step has just fetched every branch. Without an open pull request the branch is
    # a leftover: its rows were turned down, or its pull request was never opened.
    remote = f"refs/remotes/origin/{BRANCH}"
    exists = bool(git(["for-each-ref", "--format=%(refname)", remote]).strip())
    continues = exists and _open_pr(repo, gh) is not None
    _write_json(work / "in" / "state.json", {"stale_branch": exists and not continues})
    if continues:
        git(["switch", "--no-track", "-C", BRANCH, remote])
        try:
            git([*_IDENTITY, "merge", "--no-edit", "refs/remotes/origin/main"])
        except GitError:
            raise GitError(
                f"{BRANCH} does not merge cleanly with main. Merge or close the roadmap"
                " pull request (and delete its branch), then groom this issue again."
            ) from None
    else:
        git(["switch", "--no-track", "-C", BRANCH, "refs/remotes/origin/main"])
    _check_branch(git)
    return None


def _nothing_to_do(issue: dict[str, Any]) -> str | None:
    if "/pull/" in issue["url"]:
        return "it is a pull request"
    if issue["state"] != "OPEN":
        return "the issue is closed"
    if "groomed" in _labels(issue):
        return "the issue is already groomed"
    return None


# --- apply: what the model wrote -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Result:
    """A result that has passed every check, with its text ready to publish."""

    action: str
    title: str
    duplicate_of: int | None
    body: str | None
    comment: str | None
    second: tuple[str, str] | None  # title, body


def read_result(work: Path, issue: int) -> Result:
    out = work / "out"
    try:
        raw = json.loads(_read(out, "result.json"))
    except (ValueError, RecursionError):  # not only syntax: a number can be too long to read
        raise Refused("result.json is not JSON") from None
    if not isinstance(raw, dict) or "action" not in raw or not raw.keys() <= _KEYS:
        raise Refused("result.json has the wrong keys")
    action = raw["action"]
    if not isinstance(action, str) or action not in _ACTIONS:
        raise Refused("result.json: unknown action")

    needed = {"groom": {"title", "size", "body_file"}, "duplicate": {"duplicate_of"}}
    must = needed.get(action, set()) | (set() if action == "groom" else {"comment_file"})
    may = must | {"title", "size"} | ({"comment_file", "second"} if action == "groom" else set())
    given = {key for key, value in raw.items() if value is not None} - {"action"}
    if missing := must - given:
        raise Refused(f"result.json: {action} needs {', '.join(sorted(missing))}")
    if extra := given - may:
        raise Refused(f"result.json: {action} cannot have {', '.join(sorted(extra))}")

    if raw.get("size") not in (None, "S", "M", "L"):
        raise Refused("result.json: size is not S, M or L")
    duplicate_of = raw.get("duplicate_of")
    if duplicate_of is not None and (
        type(duplicate_of) is not int
        or duplicate_of == issue
        or duplicate_of not in _known_numbers(work)
    ):
        raise Refused("duplicate_of is not in known-issues.json")

    second = raw.get("second")
    if second is not None and (
        not isinstance(second, dict) or second.keys() != {"title", "body_file"}
    ):
        raise Refused("result.json: second needs a title and a body_file, and nothing else")
    body_file, comment_file = raw.get("body_file"), raw.get("comment_file")
    return Result(
        action=action,
        # Only a groomed issue gets a new title; for the rest the value is not used.
        title=_title(raw["title"], "title") if action == "groom" else "",
        duplicate_of=duplicate_of,
        body=None if body_file is None else _text(out, body_file),
        comment=None if comment_file is None else _text(out, comment_file),
        second=None
        if second is None
        else (_title(second["title"], "second title"), _text(out, second["body_file"])),
    )


def _known_numbers(work: Path) -> set[int]:
    known = json.loads((work / "in" / "known-issues.json").read_text(encoding="utf-8"))
    return {issue["number"] for issue in known}


def _title(value: object, field: str) -> str:
    title = " ".join(clean(value, field).split()) if isinstance(value, str) else ""
    if not title or len(title) > MAX_TITLE:
        raise Refused(f"{field} is missing or longer than {MAX_TITLE} characters")
    return title


def _text(out: Path, name: object) -> str:
    text = clean(_read(out, name), "a named file").strip()
    if not text:
        raise Refused("a named file is empty")
    return text


def _read(out: Path, name: object) -> str:
    """A regular file under `out`, reached without a single symlink."""
    if not isinstance(name, str) or not name or "\0" in name:
        raise Refused("a file name is not a name")
    path = PurePosixPath(name)
    # Both "issue.md" and ".groom/out/issue.md" are natural ways to name the file.
    prefix = (out.parent.name, out.name)
    parts = path.parts[2:] if path.parts[:2] == prefix else path.parts
    if path.is_absolute() or ".." in parts or not parts:
        raise Refused("a named file is outside .groom/out")
    try:
        if any(p.is_symlink() for p in (out.parent, out)):
            raise Refused("a named file is behind a symlink")
        full = out
        for part in parts:
            full = full / part
            if full.is_symlink():
                raise Refused("a named file is behind a symlink")
        found = full.stat()
        if not stat.S_ISREG(found.st_mode):
            raise Refused("a named file is not a regular file")
        if found.st_size > 4 * MAX_CHARS:
            raise Refused(f"a named file is longer than {MAX_CHARS} characters")
        text = full.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("a named file is not UTF-8") from None
    except (OSError, ValueError):  # ValueError: a name that cannot be a file name
        raise Refused("a named file cannot be read") from None
    if len(text) > MAX_CHARS:
        raise Refused(f"a named file is longer than {MAX_CHARS} characters")
    return text


def clean(text: str, field: str) -> str:
    """Text that mentions nobody and hides nothing, or `Refused`."""
    text = text.replace("\r\n", "\n")
    if any(unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\t" for c in text):
        raise Refused(f"{field} contains control characters")
    cleaned = text
    # Until nothing is left: removing one can put the next one together.
    while (shorter := _AT.sub("", cleaned)) != cleaned:
        cleaned = shorter
    # A comment is invisible on GitHub, and could also pass for a feedback marker.
    cleaned = cleaned.replace("<!--", "&lt;!--")
    # "&#64;" is an "@", and "&#" in front of a number we fill in later could become one.
    if "&#" in text or "&#" in cleaned:
        raise Refused(f"{field} contains a numbered character reference")
    # Last, on what would be published: removing characters can put a credential together.
    if _CREDENTIAL.search(cleaned):
        raise Refused(f"{field} contains something shaped like a credential")
    return cleaned


# --- apply: the working tree -----------------------------------------------------------------


def _check_branch(git: Runner) -> None:
    """The rolling branch is checked out, and commits nothing but the roadmap over main."""
    if git(["symbolic-ref", "--short", "HEAD"]).strip() != BRANCH:
        raise Refused(f"{BRANCH} is not checked out")
    if _ahead(git) - {ROADMAP}:
        raise Refused(f"{BRANCH} changes files other than {ROADMAP}")


def _ahead(git: Runner) -> set[str]:
    """The files in which the branch differs from main."""
    main = "refs/remotes/origin/main"
    changed = git(["diff", "--no-ext-diff", "--name-only", "-z", main, "HEAD"])
    return set(changed.split("\0")) - {""}


def read_roadmap(root: Path, work: Path, git: Runner) -> str | None:
    """The roadmap as it should be committed, or None if the model left it alone."""
    _check_branch(git)
    status = git(["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"])
    ours = f"{work.resolve().relative_to(root.resolve()).as_posix()}/"
    changed = [entry for entry in status.split("\0") if entry and not entry[3:].startswith(ours)]
    if not changed:
        return None
    if changed != [f" M {ROADMAP}"]:
        raise Refused(f"the working tree has changes other than edits to {ROADMAP}")

    path = root / ROADMAP
    before = git(["show", f"HEAD:{ROADMAP}"])
    # A type change is not " M", so this is a regular file.
    if path.stat().st_size > len(before.encode()) + 4 * MAX_CHARS:
        raise Refused(f"{ROADMAP} grew by more than {MAX_CHARS} characters")
    try:
        after = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(f"{ROADMAP} is not UTF-8") from None
    checked = check_roadmap(before, after)
    return None if checked == before else checked


def check_roadmap(before: str, after: str) -> str:
    """`after` with its added lines cleaned, or `Refused`.

    Every line of `before` must still be there, in order. What is added must be a table row or
    a list item, in a place where it does not change how the lines around it are rendered.
    """
    kept = before.split("\n")
    lines: list[str] = []
    added: list[int] = []
    for line in after.split("\n"):
        position = len(lines) - len(added)
        if position < len(kept) and line == kept[position]:
            lines.append(line)
            continue
        if _MARKUP.search(line):
            raise Refused(f"{ROADMAP}: an added line contains HTML or a code fence")
        added.append(len(lines))
        lines.append(clean(line, ROADMAP))
    if len(lines) - len(added) < len(kept):
        raise Refused(f"{ROADMAP}: an existing line was removed, changed or moved")
    if len(added) > MAX_ROADMAP_LINES:
        raise Refused(f"{ROADMAP}: more than {MAX_ROADMAP_LINES} lines were added")
    if sum(len(lines[i]) for i in added) > MAX_CHARS:
        raise Refused(f"{ROADMAP} grew by more than {MAX_CHARS} characters")
    for i in added:
        _check_added_line(lines, i, added)
    return "\n".join(lines)


def _check_added_line(lines: list[str], i: int, added: list[int]) -> None:
    line = lines[i]
    above = lines[i - 1] if i else ""
    below = lines[i + 1] if i + 1 < len(lines) else ""
    if _MARKUP.search(line) or _HEADING.match(line):  # again: `clean` removes characters
        raise Refused(f"{ROADMAP}: an added line contains a heading or a code fence")
    if _ROW.fullmatch(line):
        # Below a header and its separator, which are the first two lines of any table.
        if i < 2 or not (above.startswith("|") and lines[i - 2].startswith("|")):
            raise Refused(f"{ROADMAP}: a row was added outside the body of a table")
        return
    item, more = _ITEM.fullmatch(line), _CONTINUATION.fullmatch(line)
    if not item and not more:
        raise Refused(f"{ROADMAP}: an added line is not a table row or a list item")
    in_list = _ITEM.fullmatch(above) or _CONTINUATION.fullmatch(above)
    if not in_list and (more or above):
        raise Refused(f"{ROADMAP}: a list line was added outside a list")
    if below and not _ITEM.fullmatch(below) and i + 1 not in added:
        raise Refused(f"{ROADMAP}: a list line was added in the middle of something else")


# --- apply: the changes ----------------------------------------------------------------------


def apply(repo: str, issue: int, work: Path, *, root: Path, gh: Runner, git: Runner) -> str:
    """Check everything, then change GitHub. Returns what happened, for the log."""
    # Read again rather than taken from .groom/in: it is what the edit below replaces.
    original = _view(repo, issue, "body,labels,state,url", gh)
    if reason := _nothing_to_do(original):
        return f"nothing to do: {reason}"
    try:
        result, roadmap, stale = _check(repo, issue, work, root=root, gh=gh, git=git)
    except (Refused, GhError, GitError):
        raise
    except Exception as exc:
        # Whatever else the files can provoke is a refusal too. Its message could quote them.
        raise Refused(f"unexpected {type(exc).__name__}") from None

    if result.action == "unsure":
        _comment(repo, issue, result.comment, gh)
        return "unsure: left a comment"
    pr = _open_pr(repo, gh)
    if stale and pr is not None:
        raise Refused("a roadmap pull request was opened in the meantime; groom again")

    # From here on GitHub changes. The issue's own labels come last, so that a failure on the
    # way leaves `needs-grooming` on and the job red instead of a half-done "groomed".
    top = _top(original["body"] or "")
    is_feedback = "feedback" in _labels(original)
    second: int | None = None
    if result.second:
        title, body = result.second
        labels = ["feedback", "groomed"] if is_feedback else ["groomed"]
        args = ["issue", "create", "--repo", repo, "--title", title, "--body", _body(top, body)]
        second = _created(gh([*args, *_each("--label", labels)]))

    def final(text: str) -> str:
        return _SECOND.sub(str(second), text) if second else text

    issues = " and ".join(f"#{n}" for n in (issue, second) if n)
    if roadmap is None:
        print(f"::notice::the model did not change {ROADMAP}")
    else:
        (root / ROADMAP).write_bytes(final(roadmap).encode())
        _push_roadmap(repo, issues, stale=stale, git=git)
    # Not only after a push: rows on the branch without a pull request would never be seen.
    if pr is None and _ahead(git):
        _open_roadmap_pr(repo, issues, gh)
    elif pr is not None and roadmap is not None:
        gh(["pr", "comment", str(pr), "--repo", repo, "--body", f"Added {issues}."])

    comment = final(result.comment or "")
    if result.duplicate_of is not None:
        comment = f"Already covered by #{result.duplicate_of}.\n\n{comment}"
        _comment(repo, result.duplicate_of, f"#{issue} asks for this too.", gh)
    elif second:
        comment = f"Split in two. The other part is #{second}.\n\n{comment}".strip()
    if comment:
        _comment(repo, issue, comment, gh)

    edit = ["issue", "edit", str(issue), "--repo", repo]
    if result.action == "groom":
        edit += ["--title", final(result.title), "--body", _body(top, final(result.body or ""))]
    label = {"groom": "groomed"}.get(result.action, result.action)
    edit += ["--add-label", label]
    if "needs-grooming" in _labels(original):
        edit += ["--remove-label", "needs-grooming"]
    gh(edit)
    if result.action == "duplicate":
        gh(["issue", "close", str(issue), "--repo", repo, "--reason", "not planned"])
    return result.action


def _check(
    repo: str, issue: int, work: Path, *, root: Path, gh: Runner, git: Runner
) -> tuple[Result, str | None, bool]:
    """The result, the new roadmap, and whether a stale branch is in the way."""
    result = read_result(work, issue)
    roadmap = read_roadmap(root, work, git)
    stale = json.loads((work / "in" / "state.json").read_text(encoding="utf-8"))["stale_branch"]
    if result.action == "unsure" and roadmap is not None:
        raise Refused(f"unsure must leave {ROADMAP} alone")
    texts = (result.body, result.comment, roadmap, result.title)
    if result.second is None and any(_SECOND.search(text or "") for text in texts):
        raise Refused(f"{SECOND} is used, but there is no second issue")
    if result.second and any(_SECOND.search(text) for text in result.second):
        raise Refused(f"the second issue cannot use {SECOND}")
    if result.duplicate_of is not None:
        other = _view(repo, result.duplicate_of, "labels,state", gh)
        if other["state"] != "OPEN" or "groomed" not in _labels(other):
            raise Refused("duplicate_of is no longer an open, groomed issue")
    return result, roadmap, stale is True


def _push_roadmap(repo: str, issues: str, *, stale: bool, git: Runner) -> None:
    git(["add", "--", ROADMAP])
    git([*_IDENTITY, "commit", "-m", f"docs: roadmap update for {issues}", "--", ROADMAP])
    # The address comes from --repo, not from the checkout's config. Never forced.
    url, ref = f"https://github.com/{repo}.git", f"refs/heads/{BRANCH}"
    if stale and git([*_CREDENTIALS, "ls-remote", "--heads", url, ref]).strip():
        git([*_CREDENTIALS, "push", url, "--delete", ref])
    git([*_CREDENTIALS, "push", url, f"HEAD:{ref}"])


def _open_pr(repo: str, gh: Runner) -> int | None:
    listed = gh(
        ["pr", "list", "--repo", repo, "--head", BRANCH, "--base", "main", "--state", "open"]
        + ["--json", "number,isCrossRepository"]
    )
    # --head also matches a branch of that name in anybody's fork.
    ours = [pr["number"] for pr in json.loads(listed) if not pr["isCrossRepository"]]
    return ours[0] if ours else None


def _open_roadmap_pr(repo: str, issues: str, gh: Runner) -> None:
    body = (
        f"Adds groomed feedback to `{ROADMAP}`, starting with {issues}. Later issues are added"
        " while this pull request is open; each one leaves a comment.\n\n"
        "Checks do not start by themselves here (docs/FEEDBACK-TRIAGE-CONTRACT.md § Workflow)."
        " Close and reopen this pull request when you are ready to merge it."
    )
    args = ["pr", "create", "--repo", repo, "--base", "main", "--head", BRANCH]
    gh([*args, "--title", PR_TITLE, "--body", body])


def _top(original: str) -> str:
    """The marker and Source lines of the issue as it was filed, if it has them."""
    lines = list(dict.fromkeys(_MARKER.findall(original)))
    if source := _SOURCE.search(original):
        lines.append(_AT.sub("", source[0].strip()[:MAX_SOURCE]).replace("<!--", ""))
    return "\n".join(lines)


def _body(top: str, body: str) -> str:
    # The model may have copied the two lines; `clean` has already disarmed the marker.
    own = [
        line
        for line in body.split("\n")
        if not line.startswith(("**Source:**", "&lt;!-- feedback-id:"))
    ]
    return f"{top}\n\n{'\n'.join(own).strip()}".strip()


def _view(repo: str, issue: int, fields: str, gh: Runner) -> dict[str, Any]:
    return json.loads(gh(["issue", "view", str(issue), "--repo", repo, "--json", fields]))


def _comment(repo: str, issue: int, text: str | None, gh: Runner) -> None:
    gh(["issue", "comment", str(issue), "--repo", repo, "--body", text or ""])


def _created(stdout: str) -> int:
    match = re.search(r"/issues/([0-9]+)\s*\Z", stdout)
    if match is None:
        raise GhError("gh did not print an issue URL")
    return int(match[1])


def _labels(issue: dict[str, Any]) -> list[str]:
    return [label["name"] for label in issue["labels"]]


def _each(flag: str, values: Sequence[str]) -> list[str]:
    return [arg for value in values for arg in (flag, value)]


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")


def _repo_name(raw: str) -> str:
    if not _REPO.fullmatch(raw):
        raise argparse.ArgumentTypeError("must be <owner>/<name>")
    return raw


def _issue_number(raw: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,8}", raw):
        raise argparse.ArgumentTypeError("must be an issue number")
    return int(raw)


def main(argv: list[str] | None = None, *, gh: Runner = run_gh, git: Runner = run_git) -> int:
    parser = argparse.ArgumentParser(prog="python -m airhead.triage.groom")
    parser.add_argument("command", choices=["prepare", "apply"])
    parser.add_argument("--repo", required=True, type=_repo_name, help="<owner>/<name>")
    parser.add_argument("--issue", required=True, type=_issue_number)
    parser.add_argument("--dir", default=".groom", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "apply":
            print(apply(args.repo, args.issue, args.dir, root=Path.cwd(), gh=gh, git=git))
            return 0
        skipped = prepare(args.repo, args.issue, args.dir, gh=gh, git=git)
    except Refused as exc:
        print(f"::error::refused: {exc}")
        return 1
    except (GhError, GitError) as exc:
        print(f"::error::{type(exc).__name__}: {exc}")
        return 1
    print(f"skipped: {skipped}" if skipped else "prepared")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as out:
            out.write(f"skip={'true' if skipped else 'false'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
