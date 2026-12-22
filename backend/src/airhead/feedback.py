"""Sending a note to the maintainer (docs/FEEDBACK-CONTRACT.md).

`FeedbackChannel.send` is the one code path: the phone form's route and the agent's
`send_feedback` tool both call it, so the validation and the daily cap cannot differ
between them.

Saving is the feature and the notification is best effort. A note is stored first;
after that nothing - no topic, a failed publish, a failed `notified` update - may turn
a saved note into an error, because the person would send it again.

Log lines carry ids and counts, never the text (PRD §13).
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from airhead.api.budget import day_start
from airhead.api.errors import InvalidRequest, TooManyRequests
from airhead.domain import Member
from airhead.repo.feedback import (
    Feedback,
    FeedbackRepo,
    FeedbackSource,
    FeedbackSurface,
    new_feedback_id,
)

log = logging.getLogger("airhead.feedback")

FEEDBACK_DAILY_CAP = 20
MAX_TEXT = 2000
MAX_USER_AGENT = 300
# SNS documents both "up to 100 characters" and "less than 100"; 99 satisfies either.
MAX_SUBJECT = 99

CAP_REACHED = (
    "That's all the notes this calendar can send today. This one was not saved - "
    "try again tomorrow."
)


# --- notification -------------------------------------------------------------


class FeedbackNotifier(Protocol):
    def notify(self, note: Feedback, *, sender: Member, tz: str) -> None:
        """Tell the maintainer about a stored note. Raises when it could not."""
        ...


class SnsFeedbackNotifier:
    def __init__(self, topic_arn: str, *, client: Any = None) -> None:
        self._topic_arn = topic_arn
        self._client = client

    @property
    def client(self) -> Any:
        # Lazy, so only a request that actually sends a note pays for the import.
        if self._client is None:
            import boto3
            from botocore.config import Config

            # botocore's 60s defaults outlive the Lambda: a hung publish would kill the
            # request after the note was stored, and the person would send it twice.
            self._client = boto3.client(
                "sns",
                config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 2}),
            )
        return self._client

    def notify(self, note: Feedback, *, sender: Member, tz: str) -> None:
        self.client.publish(
            TopicArn=self._topic_arn,
            Subject=subject_for(sender),
            Message=message_for(note, sender=sender, tz=tz),
        )


def subject_for(sender: Member) -> str:
    """An email subject SNS accepts: ASCII, one line, under its length limit."""
    ascii_name = (
        unicodedata.normalize("NFKD", sender.display_name).encode("ascii", "ignore").decode()
    )
    name = " ".join("".join(c if c.isprintable() else " " for c in ascii_name).split())
    return f"Airhead feedback from {name or 'a family member'}"[:MAX_SUBJECT].rstrip()


def message_for(note: Feedback, *, sender: Member, tz: str) -> str:
    when = note.created_at.astimezone(ZoneInfo(tz)).strftime("%a, %b %-d, %Y at %-I:%M %p %Z")
    lines = [
        note.text,
        "",
        f"From: {sender.display_name}",
        f"When: {when}",
        f"Via: {note.source} ({note.surface})" if note.surface else f"Via: {note.source}",
    ]
    if note.user_agent:
        lines.append(f"Device: {note.user_agent}")
    lines.append(f"Id: {note.feedback_id}")
    return "\n".join(lines)


# --- the one code path --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FeedbackChannel:
    """One request's way to reach the maintainer: storage, notifier and provenance.

    Holds the *server* clock on purpose. The agent's `ToolContext.now` comes from the
    client, and a caller who could choose the time could choose which day's cap applies.
    """

    household_id: str
    repo: FeedbackRepo
    clock: Callable[[], datetime]
    tz: str
    notifier: FeedbackNotifier | None = None
    user_agent: str | None = None
    cognito_sub: str | None = None
    # The maintainer's roster id, for the agent prompt. None = not configured.
    owner_member_id: str | None = None

    def send(
        self,
        text: str,
        *,
        sender: Member,
        source: FeedbackSource,
        surface: FeedbackSurface | None = None,
    ) -> Feedback:
        """Validate, enforce the cap, store, notify. Raises only if nothing was stored."""
        # Half an emoji, cut by a length limit, is a lone surrogate: legal in JSON, but no
        # store can encode it. Losing that one character beats losing the note.
        body = text.encode("utf-8", "replace").decode().strip()
        if not body:
            raise InvalidRequest("The note is empty.")
        if len(body) > MAX_TEXT:
            raise InvalidRequest(f"The note is too long; keep it under {MAX_TEXT} characters.")

        now = self.clock()
        # Not atomic with the write below, the same trade `airhead.api.budget` makes:
        # requests that arrive together can all pass the check, so a burst can
        # overshoot by as many as the gateway lets through at once (its burst limit).
        # The cap bounds a day, not a burst.
        used = self.repo.count_since(self.household_id, since=day_start(now, self.tz))
        if used >= FEEDBACK_DAILY_CAP:
            log.warning("feedback_cap_reached", extra={"used": used})
            raise TooManyRequests(CAP_REACHED)

        note = Feedback(
            feedback_id=new_feedback_id(),
            household_id=self.household_id,
            member_id=sender.member_id,
            text=body,
            source=source,
            surface=surface,
            user_agent=(self.user_agent or "")[:MAX_USER_AGENT] or None,
            cognito_sub=self.cognito_sub,
            created_at=now,
        )
        self.repo.put(note)
        if self._notify(note, sender):
            note = replace(note, notified=True)
        log.info(
            "feedback_saved",
            extra={
                "feedback_id": note.feedback_id,
                "actor": note.member_id,
                "source": note.source,
                "notified": note.notified,
            },
        )
        return note

    def _notify(self, note: Feedback, sender: Member) -> bool:
        if self.notifier is None:
            return False
        try:
            self.notifier.notify(note, sender=sender, tz=self.tz)
        except Exception as exc:  # Best effort: whatever went wrong, the note is saved.
            # Type only. A provider error may quote the request, and that is the note.
            log.warning(
                "feedback_notify_failed",
                extra={"feedback_id": note.feedback_id, "error_type": type(exc).__name__},
            )
            return False
        try:
            self.repo.mark_notified(note)
        except Exception as exc:
            # It was saved and sent; only the record of that is missing. Anything
            # raised here (a repo error, or a network error boto does not wrap)
            # would otherwise turn a delivered note into a 500 and invite a resend.
            log.warning(
                "feedback_mark_notified_failed",
                extra={"feedback_id": note.feedback_id, "error_type": type(exc).__name__},
            )
        return True
