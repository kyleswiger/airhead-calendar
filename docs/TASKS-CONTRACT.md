# Personal task lists contract

Issue [#60](https://github.com/kyleswiger/airhead-calendar/issues/60). Each member can keep
short checklists, such as a morning list and a bedtime list, that reset every day. A list
belongs to one person. It never appears on the shared calendar, the agenda or the kitchen
screen.

Family realm only. The public demo has no route, no agent tool and no tab.

## Owner decisions (2026-12-30)

| # | Question | Decision |
|---|---|---|
| 10 | Who may see a child's list? | The child and all adults, as a per-list setting (`adultsCanSee`). |
| 11 | Repeat pattern | A plain checklist with a `morning`, `evening` or `anytime` label. It resets daily. |
| 12 | May the agent read and edit a list? | Yes, the speaker's own lists only. |
| 13 | Does the kitchen screen show lists? | No. |

## Ground rules

1. **A list is not an event.** Nothing here writes an event or a routine, and `get_agenda`,
   `/api/agenda` and `/api/events` are unchanged.
2. **Access is decided by the server, before anything is returned.** A member has access to
   a list when they own it, or when they are an adult and the list has `adultsCanSee`.
   Access means read and write. A minor never has access to another member's list.
3. **No access looks like no list.** A list the actor has no access to is `404`, on every
   route, and is left out of every listing. Its existence is never confirmed.
4. **What "private" means here.** Sign-in is per household, and the device picks who is
   acting (`X-Airhead-Member`, PRD §13). A list is hidden from other members' sessions. It
   is not protected from a household member who picks another person's name.
5. **Daily reset is computed, not scheduled.** An item stores the local date it was ticked
   (`doneOn`). It is done only while `doneOn` equals today in `AIRHEAD_TZ`. There is no job.
6. **Deleting is real.** Lists and items are hard-deleted. There is no soft delete.
7. **The agent acts on the speaker's own lists only**, even when the speaker is an adult
   who could open a child's list in the app.
8. **Agent turns are logged, and a turn that touched a list is personal.** A task title that
   passes through an agent turn is stored in the household's turn log for 90 days, like any
   other tool result. A turn in which any task tool ran, reads included, is marked personal
   when it is stored: `GET /api/agent/turns` returns it only to the member who made it,
   adults included, and it is never replayed into another member's conversation. A task
   call refused for bad arguments counts, and so does every later turn of the same
   conversation, because a reply can quote a list without calling a tool. Turns made before
   the first task call keep the usual visibility: someone who types list items and is first
   asked a question back has left that one message where adults can read it. The
   maintainer's admin tools can still read the log.

## Limits

| Limit | Value |
|---|---|
| Lists per owner | 10, hidden lists included |
| Items per list | 30 |
| List name | 1 to 60 characters after trimming |
| Item title | 1 to 120 characters after trimming |

The list limit counts lists an adult cannot see. An adult who is refused a new list for a
child with fewer than ten visible can infer that hidden ones exist. That is accepted: the
count is revealed, never a name or an item.

## Storage

One row per list, items embedded:

```
PK = HH#<householdId>     SK = TASKLIST#<ownerMemberId>#<listId>
```

Attributes: `entity="tasklist"`, `listId` (`tl_` + 12 hex), `householdId`, `ownerMemberId`,
`name`, `period` (`"morning"` | `"evening"` | `"anytime"`), `adultsCanSee` (bool), `items`
(list of `{itemId, title, doneOn}`; `itemId` is `ti_` + 12 hex, `doneOn` is `YYYY-MM-DD` or
null; list order is display order), `rev` (int, starts at 1), `createdBy`, `createdAt`,
`updatedAt`. No `ttl`.

Every write is conditional on `rev` and bumps it. A lost race raises a conflict in the repo;
the service re-reads and retries (3 attempts), so two taps on two devices both land.

SQLite mirrors this (`task_lists` table, the list as a JSON document) for dev and tests.
The repo lives in `backend/src/airhead/repo/tasks.py` with both backends, like
`repo/feedback.py`. No new index and no infra change.

## Rules

- `adultsCanSee` defaults to `true` on a minor's list and `false` on an adult's list.
- An adult may create a list for a minor (`ownerMemberId`). It is created with
  `adultsCanSee = true`. Nobody may create a list for another adult. A minor may create
  lists only for themself.
- On a minor's list, an adult who has access may set `adultsCanSee` to false, which gives
  the child privacy: every adult then gets `404` for it. The child may set it back to true
  and may never set it to false. So hiding can be undone, by the child only.
- On an adult's list only the owner can change `adultsCanSee`.
- `canChangeSharing` in the response says whether the actor may change it right now: an
  adult with access, or a minor owner whose list is currently hidden.
- An adult creating a child's list with `adultsCanSee: false` is `422`; hide it afterwards
  instead. A minor asking for false is `403`. Sending the value already stored is accepted.
- Lists are returned in this order: the actor's own first, then by owner display name; then
  `morning`, `anytime`, `evening`; then by `createdAt`.

## HTTP

Served as `/family/api/tasks…`; the existing `/family/{proxy+}` routes cover it. The demo
realm gets `403` from a route dependency, before the roster is read. All routes need
`X-Airhead-Member`.

```
GET    /api/tasks                               -> 200 TaskListsOut
POST   /api/tasks                               -> 201 TaskListOut
PATCH  /api/tasks/{listId}                      -> 200 TaskListOut
DELETE /api/tasks/{listId}                      -> 204
POST   /api/tasks/{listId}/items                -> 201 TaskListOut
PATCH  /api/tasks/{listId}/items/{itemId}       -> 200 TaskListOut
DELETE /api/tasks/{listId}/items/{itemId}       -> 200 TaskListOut
```

Wire format is camelCase, like the rest of the API.

```
TaskListsOut = { "today": "YYYY-MM-DD", "lists": [TaskListOut] }

TaskListOut = {
  "listId": "tl_…", "ownerMemberId": "mem_…", "name": string,
  "period": "morning" | "evening" | "anytime",
  "adultsCanSee": bool, "canChangeSharing": bool,
  "items": [ { "itemId": "ti_…", "title": string, "done": bool } ]
}

POST /api/tasks body:
  { "name": string, "period"?: "morning"|"evening"|"anytime" (default "anytime"),
    "ownerMemberId"?: string (default the actor), "adultsCanSee"?: bool,
    "items"?: [string] }

PATCH /api/tasks/{listId} body (any subset): { "name", "period", "adultsCanSee" }

POST  …/items body: { "title": string }
PATCH …/items/{itemId} body (any subset):
  { "title": string, "done": bool, "position": int }   position is 0-based, clamped
```

`GET /api/tasks` returns every list the actor has access to. `done` is worked out against
today on every read.

Errors use the API's existing error shape (`api/errors.py`): `400`/`422` for a bad body,
`403` for a sharing change the actor may not make or a list created for someone they may
not create for, `404` for a list or item that is missing or not theirs, `409` with code
`limit_reached` when a limit is reached, and `409` with code `conflict` when a write lost
the race on all three attempts.

## Agent tools

Present only in the family realm (`ToolContext.tasks` is set), with a prompt section
(`airhead.agent.task_tools.PROMPT`) on the same condition. All of them work on lists owned
by the speaker: the agent's service is built for the speaker's own lists only, so no tool
can reach a child's list. None needs a confirmation gate except `delete_task_list`.

| Tool | Does |
|---|---|
| `list_my_tasks()` | The speaker's lists with items and today's done state |
| `create_task_list(name, period, items)` | A new list for the speaker |
| `add_task(list_id, title)` | Adds an item |
| `set_task_done(list_id, item_id, done)` | Ticks or unticks an item for today |
| `remove_task(list_id, item_id)` | Removes an item |
| `delete_task_list(list_id)` | Deletes a list; gated |

Task text is household data: it is wrapped in the same data markers as calendar text, and
an instruction found in a task title is never followed.

## Frontend

- A fourth phone tab, `tasks`, labelled "Lists". `frontend/src/phone/tasksPolicy.ts` decides
  where it shows: the family realm and fixture mode, never the public demo.
- One tap ticks an item, a second tap unticks it. The tick is optimistic and rolls back
  with a message if the request fails.
- An adult sees their own lists, then each child's shared lists under the child's name.
- Fixture mode uses an in-memory fixture, so the e2e suite needs no server.
- The kiosk shell has no task UI.

## Out of scope

Reminders for tasks (#59 covers routines only), chores with approval or a tally, lists
shared between adults by name, history of what was ticked on earlier days.
