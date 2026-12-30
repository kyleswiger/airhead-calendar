# Routine reminders contract

Issue [#59](https://github.com/kyleswiger/airhead-calendar/issues/59). A family member can
turn on push notifications on a phone or tablet and get one reminder when a routine comes
due. The time of day differs for school days and other days.

Family realm only. The public demo stores no subscription and is never sent a push.

## Owner decisions (2026-12-30)

| # | Question | Decision |
|---|---|---|
| 7 | Watch delivery | None of its own. A watch mirrors the paired phone. To be checked on the real devices. |
| 8a | Where does "school day" come from? | A household setting: weekdays plus a list of no-school dates. |
| 8b | Who is reminded? | The routine's owner and the members in `involves`. |
| 8c | Kitchen screen | No push. It already shows due routines. |
| 9 | Infra | A scheduled Lambda and SSM keys, applied by hand. Approved. |

## Ground rules

1. **Web Push, nothing else.** Standard Web Push with VAPID (RFC 8030, 8291, 8292). No
   email, no SMS, no native app. On iOS this needs the app on the Home Screen (16.4+).
2. **Works before the infra exists.** With the env below unset, `GET /api/reminders/config`
   says `enabled: false`, the frontend offers nothing, and no route stores anything.
3. **At most one reminder per routine per due date**, for the whole household. The job
   writes a marker before it sends. A crash after the marker loses that reminder; it never
   sends it twice.
4. **A reminder carries the routine's name and nothing else.** Title `Airhead`, body the
   routine name. No member name, date, note or other routine.
5. **Visibility holds.** A minor is never sent a routine they may not see
   (`visibility = adults`).
6. **The server only posts to known push services.** A subscription endpoint must be
   `https` and its host must be one of `web.push.apple.com`, `*.push.apple.com`,
   `fcm.googleapis.com`, `updates.push.services.mozilla.com`, `*.notify.windows.com`.
   Anything else is refused on write and skipped on send, so a stored endpoint cannot make
   the job call an arbitrary address. An address with user info, an IP literal or any
   explicit port (`:443` included) is refused too.
7. **The private key is read only by the reminders function.** It lives in SSM
   SecureString, is never in Terraform state, the repo, a log line or an API response.
8. **A dead subscription is dropped quietly.** `404` or `410` from the push service deletes
   it. Any other failure is counted and logged without the endpoint's path. No failure
   stops the job or another member's reminder.
9. **Due dates are untouched.** This reads routines; it never changes one.

## Configuration

| Function | Env | Meaning |
|---|---|---|
| api | `AIRHEAD_VAPID_PUBLIC_KEY` | Base64url uncompressed P-256 point. Unset = reminders off. |
| api | `AIRHEAD_REMINDERS_FUNCTION` | Name of the reminders function, for the test push. Unset = reminders off. Also tells `deploy.yml` the infra is applied. |
| reminders | `AIRHEAD_TABLE`, `AIRHEAD_TZ`, `AIRHEAD_LOG_LEVEL`, `AIRHEAD_REPO_BACKEND` | As on the api function. |
| reminders | `AIRHEAD_FAMILY_HOUSEHOLD_ID` | The only household the job serves. Unset = the job does nothing. |
| reminders | `AIRHEAD_VAPID_PUBLIC_KEY` | Same value as above. |
| reminders | `AIRHEAD_VAPID_PRIVATE_KEY_PARAM` | SSM SecureString name holding the private key (base64url, 32 bytes). |
| reminders | `AIRHEAD_VAPID_SUBJECT` | The VAPID `sub`: the site's `https://` URL. |

Terraform (`infra/reminders.tf`): variable `vapid_public_key` (default `""`; empty leaves
both api env vars unset) and `vapid_private_key_param` (default
`/airhead/reminders/vapid-private-key`). The SecureString itself is created by hand with
`aws ssm put-parameter`, never by Terraform.

## Storage

All in the family household's partition, `PK = HH#<householdId>`.

| SK | What | Attributes |
|---|---|---|
| `PUSHSUB#<memberId>#<subscriptionId>` | One device of one member | `entity="pushsub"`, `subscriptionId` (`ps_` + first 16 hex of SHA-256 of the endpoint), `memberId`, `endpoint`, `p256dh`, `auth`, `label` (up to 60 characters, or absent), `createdAt`, `lastOkAt`, `failures` (int) |
| `REMINDERCFG` | Household settings | `entity="remindercfg"`, the settings below, `updatedBy`, `updatedAt` |
| `REMINDED#<routineId>#<dueOn>` | "Already sent" marker | `entity="reminded"`, `sentAt`. No `ttl`: an expired marker would allow a second reminder, and a household writes about a hundred of these small rows a year |
| `PUSHTEST#<memberId>#<localDate>` | Test pushes a member asked for that day | `entity="pushtest"`, `sent` (int), `ttl` (2 days) |

Limit: 10 subscriptions per member. Subscribing again from the same device replaces the
row (same id). Two members who turn reminders on on one device each keep a row; a routine
that is for both of them reaches that device once. SQLite mirrors all three for dev and tests. The repo lives in
`backend/src/airhead/repo/reminders.py` with both backends, like `repo/feedback.py`.

## Settings

```
ReminderSettings = {
  "enabled": bool,                 default true
  "schoolDays": [int],             ISO weekdays 1 (Mon) to 7 (Sun), default [1,2,3,4,5]
  "schoolDayTime": "HH:MM",        default "17:00"
  "otherDayTime": "HH:MM",         default "10:00"
  "noSchoolDates": ["YYYY-MM-DD"]  default [], at most 120, treated as other days
}
```

Times are household local (`AIRHEAD_TZ`), on a 15-minute grid, between `06:00` and `20:45`.
A day is a school day when its weekday is in `schoolDays` and its date is not in
`noSchoolDates`.

## The job (`airhead.reminders.worker.handler`)

Runs every 15 minutes (EventBridge). For the family household:

1. Stop if settings say `enabled: false`.
2. Work out today's reminder time from the settings. Stop unless the local time is at or
   after it and before `21:00`.
3. Take every routine that is not deleted, not paused, has a `due_on`, and `due_on <=
   today`.
4. For each one without a `REMINDED#<routineId>#<dueOn>` marker: recipients are the owner
   and `involves`, minus minors who may not see it. If the recipients have no subscription
   at all, skip it and write no marker, so a device that subscribes later still gets it.
   Otherwise write the marker (conditional: it must not exist), then send to every
   subscription of every recipient.
5. Return counts only: `{"due", "sent", "failed", "dropped", "skipped", "errors"}`.

An overdue routine is reminded once, for its due date. Snoozing or completing it moves
`due_on`, and the new date gets its own reminder. Markers never expire, so pausing a
routine or switching reminders off for months cannot cause a second one. A database error
on one routine's marker skips that routine, unsent, and the run carries on with the next.

`due`, `skipped` and `errors` (routines whose marker could not be written) count routines;
`sent`, `failed` and `dropped` count devices. The job
does not start a routine with under 35 seconds of its time left; the next run takes it.

The same handler takes `{"test": {"memberId", "subscriptionId"}}` (async invoke from the
api function): it sends `Reminders are on for this device.` to that one subscription and
writes no marker.

Push payload (JSON, encrypted with `aes128gcm`), read by the service worker:

```
{ "title": "Airhead", "body": "<routine name>", "tag": "routine-<routineId>", "url": "/?tab=routines" }
```

Headers: `TTL: 43200`, `Urgency: normal`, VAPID `Authorization: vapid t=<jwt>, k=<public key>`
(JWT `aud` = the endpoint's origin, `exp` = 12 hours, `sub` = `AIRHEAD_VAPID_SUBJECT`).
Requests use the standard library with a 10 second timeout and follow no redirect.
Encryption and signing use the `cryptography` package; the RFC 8291 appendix A vector is a
test.

## HTTP

Served as `/family/api/reminders…`; the existing `/family/{proxy+}` routes cover it. The
demo realm gets `403` from a route dependency. All routes need `X-Airhead-Member`.

```
GET    /api/reminders/config                           -> 200 ReminderConfigOut
POST   /api/reminders/subscriptions                    -> 201 { "subscriptionId": "ps_…" }
DELETE /api/reminders/subscriptions/{subscriptionId}   -> 204
POST   /api/reminders/subscriptions/{subscriptionId}/test -> 202 {}
PATCH  /api/reminders/settings                         -> 200 ReminderSettings   (adults only)

ReminderConfigOut = {
  "enabled": bool,                      both api env vars set
  "vapidPublicKey": string | null,
  "settings": ReminderSettings,
  "canEditSettings": bool,              the actor is an adult
  "subscriptions": [ { "subscriptionId", "label": string | null, "createdAt" } ]   the actor's own
}

POST /api/reminders/subscriptions body:
  { "endpoint": string, "keys": { "p256dh": string, "auth": string }, "label"?: string }
```

Subscriptions belong to the acting member; deleting or testing another member's is `404`.
While `enabled` is false every route except `config` answers `409`, and `vapidPublicKey`
is null. A missing or unknown member is `401`, checked before the `409`. `PATCH` takes any
subset of the settings; an unknown field or a null is `422`, and `{}` returns the current
settings. Subscribing ignores unknown fields, so a browser's `PushSubscription.toJSON()`
can be sent as it is; an 11th device or a label over 60 characters is `422` with a message
that can be shown. The test push is limited to 5 per member per local day (`429`); one
that cannot be started is `502` and still counts. Its payload has `tag: "reminders-test"`.
Errors use the API's existing shape.

Known gaps: signing out does not turn reminders off on that device, and when two members
share a device, one turning reminders off there ends the browser's subscription for both.

## Infra (`infra/reminders.tf`)

- Lambda `<project>-reminders`: same package and runtime as the others, handler
  `airhead.reminders.worker.handler`, timeout 60 s, reserved concurrency 1, no VPC.
- Its role: logs; `Query`, `GetItem`, `PutItem`, `UpdateItem`, `DeleteItem` on the table;
  `ssm:GetParameter` on the one parameter. Nothing else.
- An EventBridge rule `rate(15 minutes)` targeting it, with the invoke permission.
- The api role gets `lambda:InvokeFunction` on it. The GitHub deploy role gets
  `UpdateFunctionCode` on it, like the other functions.
- `deploy.yml` updates its code once `AIRHEAD_REMINDERS_FUNCTION` is on the api function,
  the same way it treats the import function, and ships `sw.js` with `no-cache`.

## Frontend

- `frontend/public/sw.js`: a `push` handler that shows the notification and a
  `notificationclick` handler that focuses or opens the app at `url`. No `fetch` handler
  and no caching. Registered with `updateViaCache: "none"`, only when the person turns
  reminders on.
- `frontend/src/phone/remindersPolicy.ts`: the family realm and fixture mode, never the
  public demo. The section also needs `config.enabled`.
- A "Reminders" card at the top of the phone's Routines tab, closed by default: turn on
  for this device (asks for permission from the tap), turn off, send a test. Where the browser has no Push API it
  explains that on an iPhone or iPad the app must be added to the Home Screen first.
- Adults also see the household settings: school days, the two times, no-school dates.
- The kiosk shell has no reminders UI and never registers the service worker.

## Out of scope

Reminders for ordinary events or task lists; email or SMS; a native watch app; quiet hours
per person; changing how due dates are worked out; reading school days from an imported
calendar.
