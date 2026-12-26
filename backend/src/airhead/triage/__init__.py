"""From a family member's note to a groomed issue (docs/FEEDBACK-TRIAGE-CONTRACT.md).

`worker` runs inside AWS and is the only part that sees a note; `outbox` holds what it is
willing to say in public; `intake` runs in CI and can read nothing else.
"""
