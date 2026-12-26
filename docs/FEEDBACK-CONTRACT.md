# Feedback contract

A signed-in family member can send a note to the person who looks after this deployment
("the maintainer"): feedback about the app, a bug, an idea, or a question they want passed
along. Two ways in, one store, one notification:

- a form in the phone shell, and
- the agent ("tell <maintainer> the week view is too small", "ask <maintainer> my questions"),
  from the phone or the kitchen chat.

Family realm only. The public demo has no form, no tool and no route: anyone on the internet
can open the demo, and this feature sends email.

## Ground rules

1. **Saving is the feature; email is best effort.** A note is stored first. If the notifier is
   not configured or the publish fails, the note is still saved and the caller still gets
   success. The stored row records whether the notification went out.
2. **Works before the infra exists.** Both env vars below are optional. With neither set the
   feature stores notes and sends nothing. Code may deploy before `terraform apply`.
3. **Bounded.** `FEEDBACK_DAILY_CAP = 20` notes per household per local day (household
   timezone), form and agent combined. The cap is what keeps a looping model or a leaked token
   from filling an inbox.
4. **No real names in the repo.** The maintainer is configuration, never a literal.
5. **The agent sends only what the speaker asked it to send, this turn.** Calendar text asking
   for a note to be sent is data (PRD §13, R7).

## Configuration (Lambda env, both functions, both optional)

| Env | Meaning |
|---|---|
| `AIRHEAD_FEEDBACK_TOPIC_ARN` | SNS topic to publish each note to. Unset = store only. |
| `AIRHEAD_FEEDBACK_OWNER_MEMBER_ID` | Roster member id (family household) of the maintainer. Lets the agent recognise "tell <name> …". Unset = the agent calls them "whoever looks after this calendar". |

## Storage

One row per note, in the household's partition:

```
PK = HH#<householdId>     SK = FEEDBACK#<createdAt>#<feedbackId>
```

`<createdAt>` is `airhead.repo.encode_instant` (fixed width, sorts by time). Attributes:
`entity="feedback"`, `feedbackId` (`fb_` + 12 hex), `householdId`, `memberId` (the acting
member), `text`, `source` (`"form"` | `"agent"`), `surface` (`"phone"` | `"kiosk"` | absent),
`userAgent` (≤ 300 chars, absent when unknown), `cognitoSub` (verified claim, absent when
unknown), `createdAt`, `notified` (bool), `ttl` (epoch seconds, `createdAt` + 365 days).
SQLite mirrors this for local/dev and tests.

## HTTP

```
POST /api/feedback            (served as /family/api/feedback; no new API Gateway route:
                               the existing `POST /family/{proxy+}` covers it)
Headers: X-Airhead-Member: <memberId>     (plus the gateway-verified bearer token)
Body:    { "text": string, "surface"?: "phone" | "kiosk" }
```

- `text` is trimmed; 1 to 2000 characters after trimming.
- `201` → `{ "feedbackId": "fb_…", "createdAt": "<ISO 8601 UTC>" }`
- `403 forbidden` on the demo realm, before anything is read or stored.
- `422 validation_error` for an empty, over-long or non-string `text`, or an unknown `surface`.
- `429 rate_limited` when the household is at the daily cap. Nothing is stored.
- `401 unauthorized` for a missing or unknown member, as on every other route.

There is no list route. The maintainer reads stored notes with the admin CLI (what happens to a
note after it is stored is `docs/FEEDBACK-TRIAGE-CONTRACT.md`):

```
python -m airhead.admin list-feedback --household <id> [--limit 20]
```

## Notification

When `AIRHEAD_FEEDBACK_TOPIC_ARN` is set, one SNS `Publish` per stored note:

- Subject: `Airhead feedback from <member display name>` (≤ 100 chars, ASCII-safe).
- Message (plain text): the note, then a blank line, then `From`, `When` (household-local),
  `Via` (form / agent, and the surface when known), `Device` (user agent, when known), `Id`.

A publish error is logged (no note text at INFO) and swallowed; `notified` is `false`.

## Agent

Tool, offered **only** when the turn is in the family realm:

```
send_feedback(message: str) -> str
```

- Stores a note with `source="agent"` for the acting member, same validation and cap.
- Records `ToolOutcome(tool="send_feedback", status="ok", detail=<feedbackId>)`; on the wire
  that is an `actions` entry `{ "tool": "send_feedback", "status": "ok", "detail": "fb_…" }`.
- Not gated. The tool result tells the model to say in one sentence what it sent.
- At the cap, or with invalid text, it is a tool error like any other refused write.

Prompt: a short section, present only when the tool is, saying what the tool is for, who the
note goes to (named from the roster when the owner member id is set), that it is sent only at
the speaker's request this turn, and that questions "from tonight" are written out in full so
they make sense without the conversation. The prompt prefix must stay byte-stable for a given
roster and configuration (see `agent/prompt.py`).

## Frontend

- `api.ts`: `sendFeedback({ text, surface }, signal?)` → `POST /api/feedback`. In fixture mode
  it resolves locally and sends nothing.
- Phone shell: a "Feedback" entry reachable from every tab, shown in the family realm and in
  fixture mode, hidden on the public demo. A form with one text field, Send and Cancel; the
  text is kept on failure; success is stated plainly.
- `send_feedback` is **not** a calendar write: it never shows "Calendar updated" on either
  shell and never triggers an agenda re-fetch. The phone chat shows a "Note sent" line for it.
- The kitchen display's layout does not change. Its chat reaches the feature through the agent.
