# Roadmap

What is planned, in order, and where each item came from. The PRD (`docs/PRD.md`) is the spec;
this file is the queue. Every item is a GitHub issue or a PRD milestone, so the detail lives
there and this page stays short.

Last groomed: 2026-12-25.

## How an idea gets here

1. It arrives: a family member's note (phone Feedback form or "tell the maintainer …" to the
   agent, see `docs/FEEDBACK-CONTRACT.md`), a follow-up listed in a PR, the owner, or research
   (see [Ideas](#ideas)).
2. It is groomed: checked against the code as it is today, split if it is really two things,
   sized (S = under a day, M = a few days, L = a milestone), and given acceptance criteria.
3. It becomes an issue (label `feedback` when it came from a note, `groomed` once checked) and
   a row below.
4. Notes are logged in [Feedback log](#feedback-log) without names or the note's own wording.
   This repository is public.

Steps 1 to 4 run by themselves for family notes once the triage pipeline is switched on
(`docs/FEEDBACK-TRIAGE-CONTRACT.md`): a note becomes a name-free paraphrase, then an issue, then
a groomed issue and a pull request against this file. A person merges that pull request, and
nothing is built until a person adds the `agent:claude` label.

## Now

Ready to build: no open decisions, no infra.

| Item | Issue | Size | Why now |
|---|---|---|---|
| M3 spike: Google Calendar through a service account, no Workspace | [#49](https://github.com/kyleswiger/airhead-calendar/issues/49) | S | Owner, 2026-12-25: avoid a Workspace seat. About 20 minutes of the owner's clicks decides how M3 is built. |

## Next

Wanted, but each needs a contract or a measurement first.

| Item | Issue | Size | Waiting on |
|---|---|---|---|
| Tap an event to edit or delete it, on the phone and the kitchen screen | [#46](https://github.com/kyleswiger/airhead-calendar/issues/46) | L | A contract note first (`docs/EVENT-EDIT-CONTRACT.md`). Decided 2026-12-25: both shells, "this event" and "all events" for repeating events, every field in the sheet with a "More" section. Whole-series edits already have API routes; single-occurrence edits need API and agent-tool work. |
| Agent turn latency: first turn about 14 s against a target under 8 s | [#9](https://github.com/kyleswiger/airhead-calendar/issues/9) | M | A fresh measurement after the `agent_effort = low` default (#23). If still over target: streaming or an async turn. |
| A choice of color themes beyond the one dark palette, picked on the phone | [#56](https://github.com/kyleswiger/airhead-calendar/issues/56) | M | Owner decisions 4 to 6: which themes, whether the kitchen screen gets a picker, whether a light theme is wanted on the wall display. |
| Push reminders for routines to the tablet and the watch, with different times on school days and weekends | [#59](https://github.com/kyleswiger/airhead-calendar/issues/59) | L | A contract note first (`docs/REMINDERS-CONTRACT.md`) and owner decisions 7 to 9. No push code exists today, and routines have no time of day. |
| Private task lists for each person, such as morning and bedtime tasks, hidden from the shared calendar | [#60](https://github.com/kyleswiger/airhead-calendar/issues/60) | M | A contract note first (`docs/TASKS-CONTRACT.md`) and owner decisions 10 to 13. Visibility today is only everyone or adults, so a one-person level is new. |
| Meal planning day by day, fresh and leftover days, and recipe suggestions sized for few leftovers | [#61](https://github.com/kyleswiger/airhead-calendar/issues/61) | L | A contract note first (`docs/MEALS-CONTRACT.md`) and owner decisions 14 to 17. Meal planning is a v1 non-goal in the PRD, and nothing for it exists today. |

## Later

PRD §15 milestones not yet started. M0 to M2 are done.

| Milestone | Scope | Blocked on |
|---|---|---|
| M3 | Calendar adapters and the sync Lambda. The adapter protocol and its contract suite are in `backend/src/airhead/adapters/`; no provider is implemented. Order after the 2026-12-25 research: ICS subscription feeds first (no sign-in at all; covers teams, schools, holidays), then Google, then Microsoft Graph and iCloud CalDAV. | The result of [#49](https://github.com/kyleswiger/airhead-calendar/issues/49) for Google. Nothing for ICS. |
| M4 | Dedup and merge, tier classifier, review queue | M3 |
| M5 | Kitchen display. It starts as an iPad mini (6th generation, 64 GB) rather than the PRD's laptop: Guided Access with Auto-Lock off, Screen Wake Lock re-requested when the page becomes visible, an in-app night dim, an offline copy of the day with a "last synced" time, auto-reload after an error. That model has no charge limit, so permanent power wants a timed plug. | A real-device check of the layout; the mount |
| M6 | Voice on the kitchen screen, SMS channel. Browser speech recognition is not available to a Home Screen web app on iPadOS, so kitchen voice means either running in a Safari tab or recording in the page and transcribing server-side. | A choice between those two; SMS carrier registration (PRD §17 R3) |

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

## Owner decisions

Nothing below can move without the owner.

1. [#49](https://github.com/kyleswiger/airhead-calendar/issues/49): create the Cloud project and service account, store the key, share one test
   calendar. The outcome picks the Google route for M3.
2. Real-device check of the tablet layout (#48, shipped) on both iPad minis: Safari tab and
   Home Screen app, both orientations.
3. M6: kitchen voice in a Safari tab, or server-side transcription.
4. [#56](https://github.com/kyleswiger/airhead-calendar/issues/56): which color themes to offer (suggest the current dark, one light and two or three others).
5. [#56](https://github.com/kyleswiger/airhead-calendar/issues/56): does the kitchen screen get a theme picker, or one fixed theme? Suggest phone-only first.
6. [#56](https://github.com/kyleswiger/airhead-calendar/issues/56): is a light theme wanted on the kitchen screen, which needs a real-device check?
7. [#59](https://github.com/kyleswiger/airhead-calendar/issues/59): does the watch need its own delivery, or is the paired phone mirroring enough? Suggest mirroring, checked on the real devices.
8. [#59](https://github.com/kyleswiger/airhead-calendar/issues/59): where does "school day" come from, a household setting (suggested) or imported school calendars? Also who is reminded, and does the kitchen screen get reminders?
9. [#59](https://github.com/kyleswiger/airhead-calendar/issues/59): a scheduled Lambda and SSM keys need a manual `terraform apply`. Is that fine?
10. [#60](https://github.com/kyleswiger/airhead-calendar/issues/60): who may see a child's private list: the child only, or the child and all adults? Suggest the child and all adults, as a per-list setting.
11. [#60](https://github.com/kyleswiger/airhead-calendar/issues/60): a checklist that resets daily with a morning or evening label, or items with their own days? Suggest the daily checklist.
12. [#60](https://github.com/kyleswiger/airhead-calendar/issues/60): may the agent read and edit a member's own list in that member's session? Suggest yes.
13. [#60](https://github.com/kyleswiger/airhead-calendar/issues/60): does the kitchen screen show personal lists? Suggest no, since it is shared.
14. [#61](https://github.com/kyleswiger/airhead-calendar/issues/61): is meal planning in scope, given the PRD lists it as a v1 non-goal? Suggest lifting it for the family household, or trying the one-line "Dinner tonight" first.
15. [#61](https://github.com/kyleswiger/airhead-calendar/issues/61): a small meal record per day with fresh or leftover (suggested), or an ordinary event with a tag?
16. [#61](https://github.com/kyleswiger/airhead-calendar/issues/61): recipe suggestions from the model's own knowledge only (suggested), or from a recipe source?
17. [#61](https://github.com/kyleswiger/airhead-calendar/issues/61): does the kitchen screen show meals? Suggest yes, one line per day.

Decided 2026-12-25: push-to-talk on the phone is on for the family household; the two
kitchen-screen overflows are to be fixed (in #48); tap-to-edit scope (on #46); no Workspace
seat, verification only if the app goes beyond family and friends.

## Ideas

Proposed by the maintainer's assistant from research on 2026-12-25, not asked for by anyone in
the household. None is groomed or scheduled; each needs the same grooming as any other idea
before it moves up. Evidence is vendor pages, app-store and Trustpilot reviews, Hacker News
threads and Home Assistant forum posts. Reddit could not be read (it blocks automated readers),
so that gap is open.

**Get everyone to see it, not just the person who maintains it.** The most repeated complaint
about family calendars is that one adult does all the noticing.

| Idea | Why | Builds on | Size |
|---|---|---|---|
| Morning briefing per person: today's household events and anything that needs them, by push or email | Cozi and newer AI organisers lead with it; "I'm the only one who maintains events" recurs in threads | Relevance tiers; Web Push works for Home Screen apps on iOS 16.4+ | S to M |
| Reminders that reach the right person, with "leave by" | Owners of wall calendars complain they cannot set a reminder per event or per person | Tiers, `involves` | M |
| Who is driving: a drop-off and pick-up owner on an event, unclaimed ones flagged on the kitchen screen | Parents create several events to express one car problem | T1 events (they constrain someone else) | M |
| Conflict warning when something is added, shown on screen, not only when asked | Reviewers ask for double-booking alerts | The agent's `find_conflicts` tool | S |

**Less typing.**

| Idea | Why | Builds on | Size |
|---|---|---|---|
| Forward an email to the calendar (school newsletters, invitations) | Sold as a paid tier elsewhere (about $79 a year); matches how schools communicate | Import pipeline and its review step; inbound email on SES. Senders can be forged, so allowlist and drafts only | M |
| An Apple Shortcut that sends a photo, PDF or link from the share sheet to Import | iOS has no web share target, so this is the only route from the share sheet | Import | S |
| Remember each child's school, grade and activities (already in Backlog) | Makes every import one tap shorter | Import | S |

**Compatibility.** Ranked by value for effort.

| Idea | Direction | What it unlocks | Size |
|---|---|---|---|
| Read ICS / webcal subscription feeds | in | Sports teams, school and district calendars, holidays, travel itineraries, with no account linking. First M3 adapter | S to M |
| Publish the household calendar as a secret, revocable ICS feed | out | The family calendar inside Apple Calendar, Google Calendar, Outlook and Home Assistant on any device. Subscribers refresh slowly (hours) | S |
| MCP server over the agent's tools | both | AI assistants can read and change the calendar with the same permission rules | M |
| Google Calendar, Microsoft Graph, iCloud CalDAV as a client | in, later both | Each adult's own calendar (M3) | M each |
| Birthdays and public holidays as built-in packs | in | No manual entry | S |
| Reminders in feeds (VALARM), tasks (VTODO) | both | Reminders travel with the feed | S, M |

Not worth building: a CalDAV server (large, little gained over the two feeds), JMAP Calendars
(not finished as a standard), a custom Alexa or Google Assistant skill (both already read the
calendars a feed can reach).

**Kitchen screen.**

| Idea | Why | Size |
|---|---|---|
| Weather in the header and on outdoor events | The most common element on home-built wall dashboards | S |
| Offline copy of the day, a "last synced" time, self-recovery | A wall calendar that is blank without internet is a standing complaint about the commercial ones | S to M |
| Countdowns ("12 days to the trip") | Cheap; common on wall dashboards | S |
| Night dim and an idle photo screen | Photo display is a paid feature elsewhere | S to M |
| Shared lists (groceries, to-do) with "add milk to the list" through the agent | Core feature of every competitor | M |
| Dinner tonight | Common, but reviews say it often goes unused; try as one line before building a planner | S |

**Children.**

| Idea | Why | Builds on | Size |
|---|---|---|---|
| Chores a child marks done and an adult approves, with a simple tally | Chore rewards are the most-used paid feature of wall calendars according to their reviews | Routines; the proposed-event confirm flow | M |
| Surprise events hidden from one person | Asked for in reviews of shared calendars | Visibility (today: adults or everyone) | S |

**Editing quality.** "This and following" for repeating events, and undo after any change:
both are where reviews say competitors lose data. Candidates for a second pass on #46.

**Deliberately not planned:** paid tiers, location tracking, ads or analytics on household data.
The repeated reasons people give for leaving the commercial products are subscriptions on
hardware they already bought and cloud lock-in.

## Shipped

| Version | Date | What |
|---|---|---|
| next release | 2026-12-25 | Show/hide password at sign-in (#44); phone chat shows that events can be changed by asking (#45); push-to-talk for the family on the phone; layout fits every tablet size, iPad minis included (#48) |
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
| 2026-12-29 | agent, phone | Would like day-by-day meal planning that tells fresh cooking days from leftover days, with recipe suggestions sized for few leftovers | #61 (Next) |
| 2026-12-29 | agent, phone | Would like a private task list for each person, such as morning and bedtime tasks, not shown on the shared calendar | #60 (Next) |
| 2026-12-29 | agent, phone | Would like routine reminders pushed to a tablet and a smartwatch, timed differently for school days and weekends | #59 (Next) |
| 2026-12-27 | phone form, phone | Would like a wider choice of color themes than a basic light and dark | #56 (Next) |
| 2026-12-25 | agent, tablet | Wants a way to see the password while typing it at sign-in | #44 (shipped) |
| 2026-12-25 | phone form, tablet | Could not tell how to change an event after adding it, or whether asking the agent was the way | #45 (shipped) for the wayfinding, #46 (Next) for direct editing |
