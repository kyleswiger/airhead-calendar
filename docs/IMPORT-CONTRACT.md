# Calendar import contract

Frozen interface for "show the agent a calendar and it pre-fills the events": a signed-in
family member sends links (a web page, a Google Drive/Docs file, a PDF, an ICS feed) or
photos/PDFs, a background job reads them, and the phone shows a list of proposed events to
review. Nothing reaches the calendar until a person approves the list.

Shared Python types live in `backend/src/airhead/imports/types.py`; that file and this
document are the source of truth for every part of the feature.

## Ground rules

1. **Family realm only.** Every route answers 403 `forbidden` on the public demo, the agent
   tool does not exist there, and the phone hides the entry points. The demo is
   unauthenticated; an open "fetch this URL and run a model on it" would be a free proxy.
2. **Adults only.** Creating, applying, undoing and discarding an import need an adult acting
   member (403 `forbidden` for a minor). Reading is open to the household.
3. **Review before write.** The job only produces drafts. Events are created by `apply`, from
   draft ids a person selected.
4. **Fetched content is data.** Pages, PDFs, images and feeds are untrusted text. The
   extraction model has exactly two powers: read another document whose URL literally appeared
   in the person's input or in a document already read, and record drafts. It has no calendar
   tools. See "Fetching" for the network rules.
5. **Not set up is a normal state.** Code ships before the Terraform apply. Until the bucket
   and function env vars exist, `config` says `enabled: false`, `POST /api/imports` answers
   503 `not_configured`, the agent has no import tool, and the phone shows no entry point.
6. **Uploads are temporary.** Files live in a private bucket for at most one day and are
   deleted when the job finishes. Transcripts never hold file bytes.
7. **Logs carry ids and counts,** never the note, titles, URLs' query strings, or file names.

## Limits

| Name | Value |
|---|---|
| `IMPORTS_DAILY_CAP` | 10 imports per household per local day |
| URLs per import | 5 |
| Files per import | 5 |
| File size | 8 MB (PDF), 3.5 MB (image, after the client downscale) |
| Accepted uploads | `application/pdf`, `image/jpeg`, `image/png`, `image/webp`, `image/gif` |
| Note | 1,000 characters |
| Documents read per job | 8 (inputs plus linked documents), 12 MB in total |
| Fetch | https only, 10 s per request, 5 redirects, 8 MB per response |
| Drafts per import | 300, and at most 330 KB stored (DynamoDB items cap at 400 KB). Past either, the latest-dated drafts are dropped and the summary says how many |
| `apply` / `undo` batch | 60 ids per call (the client loops) |
| Job timeout | 900 s (Lambda). Most jobs take under a minute; a two-year calendar can take several. The extractor stops reading before the Lambda dies and keeps what it has. A job still `queued`/`reading` after 16 minutes reads as failed `timeout` |
| Retention | import rows 90 days (`ttl`), uploaded files 1 day |

Bedrock caps a request at 20 MB and an image at 5 MB base64; the numbers above stay inside both.

## Storage

One item per import, single table:

```
PK = HH#<householdId>
SK = IMPORT#<importId>
```

`importId` = `imp_` + 12 hex of the creation time in ms + 8 random hex, so ids sort by time and
"newest first" is a reverse `begins_with(SK, "IMPORT#")` query. Attributes: `status`,
`createdAt`, `updatedAt`, `createdBy`, `forMemberId`, `note`, `sourcesJson`, `summary`,
`errorCode`, `errorMessage`, `draftsJson`, `appliedCount`, `cognitoSub`, `ttl`.
SQLite mirrors this for the dev server and tests.

Uploaded files: `s3://<bucket>/imports/<householdId>/<importId>/<n>` (n = 0..4).

Events created by `apply` carry
`source = {kind: "import", source_id: <importId>, external_id: <draftId>}`, so GSI1
(`SRC#<importId>`) finds everything an import made. `SourceKind.IMPORT = "import"` is new.

## Status

```
awaiting_upload -> queued -> reading -> ready -> applied
                                   \-> failed
awaiting_upload/ready/failed/applied -> discarded      applied -> ready (after a full undo)
```

- `awaiting_upload`: created with files; the client is uploading.
- `queued`: the worker has been invoked.
- `reading`: the worker claimed it (conditional `queued -> reading`; a second delivery exits).
- `ready`: drafts stored. Zero drafts is `failed` with `no_events_found`, never `ready`.
- `applied`: at least one draft has an `eventId`.

Error codes (`error.code`): `not_configured`, `fetch_blocked` (the site refuses automated
readers: 401/403/429 or a bot challenge), `fetch_failed`, `unsupported_type`, `too_large`,
`no_events_found`, `model_error`, `timeout`. A job fails only when no source could be read or
nothing was found; a partly readable import is `ready` with per-source statuses.

## HTTP API

All under the realm prefix (`/family/api/...` in production), camelCase, `extra="forbid"`,
errors in the existing envelope `{"error": {"code", "message"}}`. All writes are POST because
family routes are explicit per method.

| Route | Body | Answer |
|---|---|---|
| `GET /api/imports/config` | | 200 `ImportConfig` |
| `POST /api/imports` | `ImportCreate` | 201 `{import, uploads}` |
| `POST /api/imports/{id}/start` | | 202 `{import}` |
| `GET /api/imports/{id}` | | 200 `ImportOut` with `drafts` |
| `GET /api/imports?limit=N` (1..20, default 10) | | 200 `{imports: ImportOut[]}` without `drafts`, newest first |
| `POST /api/imports/{id}/apply` | `{draftIds: string[1..60]}` | 200 `{import, created, skipped, eventIds}` |
| `POST /api/imports/{id}/undo` | | 200 `{import, removed, remaining}` |
| `POST /api/imports/{id}/discard` | | 200 `{import}` |

Errors: 403 `forbidden` (demo, or a minor on a write), 404 `not_found`, 409 `conflict` (wrong
status for the action), 422 `validation_error`, 429 `rate_limited` (daily cap), 503
`not_configured`.

```
ImportConfig = { enabled: bool, maxUrls: 5, maxFiles: 5, maxPdfBytes, maxImageBytes,
                 accept: string[], dailyCap: 10 }

ImportCreate = { note?: string (<=1000),
                 urls?: string[] (<=5, https only, <=2000 chars each),
                 files?: {name: string (<=200), contentType: string, size: int}[] (<=5),
                 forMemberId?: string }          # at least one url or file

uploads      = { fileId: int, url: string, fields: {string: string} }[]   # presigned S3 POST

ImportOut    = { importId, status, createdAt, updatedAt, createdBy, forMemberId?, note,
                 sources: {kind: "url"|"file", label, status: "pending"|"ok"|"failed"|"skipped",
                           detail?}[],
                 summary?: string, error?: {code, message},
                 counts: {drafts, applied},
                 drafts?: DraftOut[] }

DraftOut     = { draftId, title, allDay, startDate: "YYYY-MM-DD", endDate?: "YYYY-MM-DD",
                 startTime?: "HH:MM", endTime?: "HH:MM", location?, involves: string[],
                 tier: "T1"|"T2"|"T3", sourceLabel?, confidence: "high"|"medium"|"low",
                 note?, duplicateOfEventId?, eventId?, selectedByDefault: bool }
```

- With no files, `POST /api/imports` starts the job itself and answers `status: "queued"`
  and `uploads: []`. With files it answers `awaiting_upload`; the client POSTs each file to
  its `url` as multipart form data (the returned `fields` first, then `file`), then calls
  `start`, which checks every object exists and is within its size limit.
- A source `label` is the file name, or the URL's host and path without query string.
- `endDate` is inclusive. Times are household-local wall clock; the server converts.
- `selectedByDefault` is false for a draft that matches an existing event (same local start
  date, same all-day flag, same normalised title) or has `confidence: "low"`.
  `duplicateOfEventId` is advisory: `apply` creates whatever ids it is sent, except drafts
  that already have an `eventId` (counted in `skipped`), which makes a retried batch safe.
- `apply` sets `owner_member_id` to `forMemberId` or the acting member, `created_by` to the
  acting member, and each draft's `eventId`.
  `created` counts only the drafts this call linked, so two overlapping calls never both
  claim the same event.
- `undo` soft-deletes up to 60 events this import created and clears their drafts' `eventId`;
  `remaining` is how many are left and goes down on every call until 0, when the status
  returns to `ready`. It is valid while `applied` and also while `ready`, which is how a
  half-finished `apply` (events created, import not yet saved) is cleaned up; with nothing
  to remove it answers `removed: 0, remaining: 0`.

## Worker

Lambda `<project>-import`, handler `airhead.imports.worker.handler`, invoked asynchronously
(`InvocationType="Event"`, no retries) with `{"householdId": "...", "importId": "..."}`.

1. Claim the job (`queued -> reading`), or exit.
2. Read uploaded files from the bucket into `LoadedSource` values.
3. Call the `Extractor` (types.py). It fetches URLs, reads everything, and returns drafts.
4. Mark duplicates, store drafts/summary/sources, set `ready` or `failed`.
5. Delete the uploaded files. Any exception becomes `failed` with `model_error`.

## Fetching

- `https://` only. Resolve the host, reject the request if any address is loopback, private,
  link-local, multicast, reserved or unspecified (IPv4 and IPv6), and connect only to an
  address that passed. Re-check on every redirect hop; never follow more than 5.
- No cookies, no credentials, a plain descriptive user agent, 10 s timeout, 8 MB cap enforced
  while reading.
- 401/403/429 and bot-challenge pages are `fetch_blocked`. The job says so and asks for the
  document link, a PDF, or a screenshot instead. It never retries with different headers.
- Known share links are rewritten to their public download form: Google Drive
  `file/d/<id>` and `open?id=<id>`, Google Docs/Sheets/Slides (`export?format=pdf`), a Google
  Calendar embed or public address (`.../ical/<id>/public/basic.ics`).
- Type is decided from the bytes first, then the header: PDF, JPEG/PNG/WebP/GIF, ICS, HTML,
  plain text. Anything else is `unsupported_type`.
- HTML becomes its visible text plus a list of its links. The model may ask to read up to the
  job's document limit of those links (rule 4).

## Agent tool

`start_import(urls: string[1..5], note: string, for_member_id?: string)`, present only in the
family realm and when imports are configured. The tool list does not vary by speaker (that
would split the prompt cache): a minor's call is refused by the service like any other write.
It creates and starts an import through the same service as the route and returns
`ToolOutcome(tool="start_import", status="ok", detail=<importId>)`. Not gated: it writes
nothing to the calendar. It is not a calendar change: clients do not show "Calendar updated"
for it. The prompt section "## Importing a calendar from a link" exists only with the tool.

Every URL must literally appear in text a person typed in this conversation (the current
message or an earlier one), compared exactly apart from trailing punctuation and the case of
scheme and host. Calendar text can be written by outsiders, so without this an event title
could talk the model into handing the worker a URL that carries household data in its path.
The check is in code, not in the prompt.

## Environment

| Variable | Functions | Meaning |
|---|---|---|
| `AIRHEAD_IMPORT_BUCKET` | api, agent, import | upload bucket; unset = feature off |
| `AIRHEAD_IMPORT_FUNCTION` | api, agent | worker function name; unset = feature off |
| `AIRHEAD_IMPORT_MODEL` | import | Bedrock model id (defaults to the agent model) |
| `AIRHEAD_IMPORT_EFFORT` | import | `output_config.effort` for the extraction call (default `medium`) |
| `AIRHEAD_IMPORT_MAX_TOKENS` | import | output cap for the extraction call |
| `AIRHEAD_IMPORT_FAKE` | dev server only | `1` = canned drafts, no model, no network |
