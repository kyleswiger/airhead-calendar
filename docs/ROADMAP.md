# Roadmap

What is planned, in order, and where each item came from. The PRD (`docs/PRD.md`) is the spec;
this file is the queue. Every item is a GitHub issue or a PRD milestone, so the detail lives
there and this page stays short.

Last groomed: 2026-12-25.

## How an idea gets here

1. It arrives: a family member's note (phone Feedback form or "tell the maintainer …" to the
   agent, see `docs/FEEDBACK-CONTRACT.md`), a follow-up listed in a PR, or the owner.
2. It is groomed: checked against the code as it is today, split if it is really two things,
   sized (S = under a day, M = a few days, L = a milestone), and given acceptance criteria.
3. It becomes an issue (label `feedback` when it came from a note) and a row below.
4. Notes are logged in [Feedback log](#feedback-log) without names or the note's own wording.
   This repository is public.

## Now

Ready to build: no open decisions, no infra.

| Item | Issue | Size | Why now |
|---|---|---|---|
| Sign-in: show/hide password toggle | [#44](https://github.com/kyleswiger/airhead-calendar/issues/44) | S | Asked for. The first-sign-in password is 12+ characters typed blind on a touch keyboard. |
| Phone chat: make it obvious that events can be changed by asking | [#45](https://github.com/kyleswiger/airhead-calendar/issues/45) | S | Asked for. Changing an event already works through the agent; nothing on screen says so. |

## Next

Wanted, but each needs a contract or a measurement first.

| Item | Issue | Size | Waiting on |
|---|---|---|---|
| Tap an event to edit or delete it, on the phone and the kitchen screen | [#46](https://github.com/kyleswiger/airhead-calendar/issues/46) | L | A contract note first (`docs/EVENT-EDIT-CONTRACT.md`). Decided 2026-12-25: both shells, "this event" and "all events" for repeating events, every field in the sheet with a "More" section. Whole-series edits already have API routes; single-occurrence edits need API and agent-tool work. |
| Agent turn latency: first turn about 14 s against a target under 8 s | [#9](https://github.com/kyleswiger/airhead-calendar/issues/9) | M | A fresh measurement after the `agent_effort = low` default (#23). If still over target: streaming or an async turn. |

## Later

PRD §15 milestones not yet started. M0 to M2 are done.

| Milestone | Scope | Blocked on |
|---|---|---|
| M3 | Calendar adapters (Google, ICS, Graph, CalDAV) and the sync Lambda. The adapter protocol and its contract suite are in `backend/src/airhead/adapters/`; no provider is implemented. | The Google OAuth path (PRD §17 R1; options are written up on #6). |
| M4 | Dedup and merge, tier classifier, review queue | M3 |
| M5 | Kiosk hardware: reflash, kiosk mode, mount, power management | Hardware work, independent of the rest |
| M6 | Voice (push-to-talk) on the kitchen screen, SMS channel | SMS carrier registration (PRD §17 R3) |

## Backlog

Smaller follow-ups noted in merged PRs. Not filed as issues and not re-checked since the PR
that listed them; groom before picking one up.

| Item | From |
|---|---|
| Remember a member's school, grade and activities so an import does not need the note each time | #42 |
| Share-to-Airhead from other apps on the phone | #42 |
| Send-on-tap for read-only suggestion chips; pull-to-refresh on Agenda | #38 |
| A write with an empty reply shows no change card | #38 |
| Routines on the phone keeps the kiosk panel's `aria-modal` and focus trap | #38 |
| Long gate summary in phone landscape | #38 |
| e2e TypeScript is not typechecked in CI; WebKit is not in the Playwright suite | #38 |
| Kiosk layout overflows at 1024x768 | #38 |

## Owner decisions

Nothing below can move without the owner.

1. Voice for the family household on the phone. It is demo-only today
   (`frontend/src/phone/voicePolicy.ts`); turning it on sends the household's audio to the
   browser vendor's speech service.
2. The two known kiosk overflows (busy band, chat composer). Fixing them changes kitchen-screen
   pixels.
3. M3: which Google path (R1).

## Shipped

| Version | Date | What |
|---|---|---|
| 1.5.0 | 2026-12-22 | Import events from shared calendar links, PDFs and photos |
| 1.4.0 | 2026-12-22 | Feedback to the maintainer from the phone form or the agent |
| 1.3.0 | 2026-12-21 | Phone surface: chat-first home, push-to-talk (demo), agenda, install |
| 1.2.x | 2026-11-10 to 2026-12-20 | Private family sign-in alongside the public demo; daily turn cap and fixes |
| 1.1.0 | 2026-09-27 | Routines: occasional tasks and when they are next due |
| 1.0.0 | 2026-08-27 | M0 to M2: infra, data model and API, tiered day view, the agent |

Full detail: `CHANGELOG.md`.

## Feedback log

One row per note, newest first. Read the notes themselves with
`python -m airhead.admin list-feedback --household <id>`.

| Date | Via | Summary | Outcome |
|---|---|---|---|
| 2026-12-25 | agent, tablet | Wants a way to see the password while typing it at sign-in | #44 (Now) |
| 2026-12-25 | phone form, tablet | Could not tell how to change an event after adding it, or whether asking the agent was the way | #45 (Now) for the wayfinding, #46 (Next) for direct editing |
