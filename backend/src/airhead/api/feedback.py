"""`POST /api/feedback` (docs/FEEDBACK-CONTRACT.md): the phone form's way in.

A thin wrapper over `airhead.feedback`, which the agent's `send_feedback` tool shares.
What this module owns is the realm: the demo is open to the internet and this feature
sends email, so the refusal is a *route* dependency - FastAPI resolves those first,
before the actor lookup touches the roster.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi import status as http_status

from airhead.api.deps import Actor, DemoRealm, get_feedback_channel
from airhead.api.errors import Forbidden
from airhead.api.schemas import FeedbackIn, FeedbackOut
from airhead.feedback import FeedbackChannel


def _family_only(demo: DemoRealm) -> None:
    if demo:
        raise Forbidden("Feedback is not available on the public demo.")


router = APIRouter(prefix="/api/feedback", tags=["feedback"], dependencies=[Depends(_family_only)])


@router.post("", response_model=FeedbackOut, status_code=http_status.HTTP_201_CREATED)
def send_feedback(
    body: FeedbackIn,
    actor: Actor,
    channel: Annotated[FeedbackChannel, Depends(get_feedback_channel)],
) -> FeedbackOut:
    note = channel.send(body.text, sender=actor, source="form", surface=body.surface)
    return FeedbackOut(feedback_id=note.feedback_id, created_at=note.created_at)
