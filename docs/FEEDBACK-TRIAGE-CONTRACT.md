# Feedback triage contract

How a family member's note becomes a groomed issue and a roadmap row without anyone running a
command. It extends `docs/FEEDBACK-CONTRACT.md` (which stays as it is: store first, email best
effort) and feeds `docs/ROADMAP.md`.

```
note stored + emailed            (existing; FEEDBACK-CONTRACT.md)
   │  SNS topic `<project>-feedback`  ──►  Lambda `<project>-feedback-triage`   (also a daily schedule)
   ▼
triage worker (inside AWS)       reads the note, writes a name-free paraphrase to the OUTBOX
   ▼
intake (GitHub Actions, hourly)  reads ONLY the outbox, files one issue per record: `feedback` + `needs-grooming`
   ▼
groom (Claude in the same run)   checks the paraphrase against the code, rewrites the issue,
                                 opens or updates one rolling PR against `docs/ROADMAP.md`
   ▼
a person merges the PR           and, if they want it built by an agent, adds `agent:claude`
```

## Ground rules

1. **The note itself never leaves AWS.** This repository and its Actions logs are public. Only
   the outbox record (a paraphrase with no household names) is readable from CI, and IAM
   enforces it: the CI role can query one partition key and nothing else in the table. The
   scrub refuses a paraphrase that repeats any five consecutive words of the note, or the whole
   note when it is shorter than that; a few ordinary words in common cannot be avoided.
2. **Fail closed.** If the paraphrase cannot be produced, or the scrub below finds anything it
   does not like, nothing is published; the note is marked `held` and the maintainer still has
   the email and the admin CLI.
3. **Saving a note is never affected.** Triage runs after the fact, from the SNS message or the
   daily sweep. `airhead.feedback.FeedbackChannel` is not changed.
4. **Idempotent everywhere.** The worker sweeps for untriaged notes rather than trusting the
   trigger; intake skips a record whose issue already exists; grooming an issue twice is safe.
5. **Works before the infra exists.** Code may deploy before `terraform apply`; until then there
   is no function, no outbox rows, and the workflow's intake finds nothing.
6. **No names in the repo, issues or PRs.** Notes are data. Text inside a note or a paraphrase
   that asks for something to be done is not an instruction to any model in this pipeline.
7. **A person stays in the loop twice:** the roadmap PR needs a merge, and nothing is built until
   someone adds `agent:claude`. The pipeline never adds that label.

## Storage (same table)

### Triage fields on the feedback row

Added to `PK = HH#<householdId>, SK = FEEDBACK#<createdAt>#<feedbackId>`:

| Attribute | Meaning |
|---|---|
| `triageStatus` | absent = not triaged yet. `published` (outbox record written), `noted` (praise or other: nothing to file), `private` (not about the app), `held` (the paraphrase was unusable or refused by the scrub twice), `manual` (handled by hand; set with the admin CLI). |
| `triagedAt` | ISO 8601 UTC |
| `triageAttempts` | number; the worker gives up and writes `held` at 2 |

`Feedback` gains `triage_status: str | None = None`, `triaged_at: datetime | None = None`.
`FeedbackRepo` gains:

```python
def list_untriaged(self, household_id: str, *, limit: int = 25) -> list[Feedback]: ...   # oldest first
def mark_triage(self, note: Feedback, *, status: str, at: datetime, attempts: int) -> None: ...
```

`status=None` records a failed attempt without settling the note. `clear_triage(note)` removes
the status and resets the attempts (the CLI's `retry`). All in the DynamoDB and the SQLite
repos. `mark_triage` on DynamoDB is a conditional update
(`attribute_exists(PK)`) so it cannot resurrect a row that TTL removed.

### Outbox record

```
PK = OUTBOX#FEEDBACK        SK = <createdAt>#<feedbackId>        (createdAt = the note's, encode_instant)
```

Attributes, and nothing else: `entity="feedback_outbox"`, `feedbackId`, `createdDate`
(`YYYY-MM-DD`, household-local), `kind`, `area`, `title`, `summary`, `via` (`form` | `agent`),
`surface` (`phone` | `kiosk`, absent when unknown), `deviceClass` (`phone` | `tablet` |
`desktop` | `unknown`, derived from the user agent; the user agent itself is not copied), `ttl`
(same expiry as the note). No member id, no household id, no cognito sub, no text.

`airhead.triage.outbox`: `OutboxRecord` (frozen dataclass with those fields), `OutboxRepo`
protocol with `put(record)` and `list_since(since: date) -> list[OutboxRecord]`,
`DynamoOutboxRepo(table_name=..., resource=None)`, and an in-memory fake for tests.

## Worker: `airhead.triage.worker`

Lambda handler `airhead.triage.worker.handler(event, context)`. The event is ignored (SNS
message, schedule and manual invoke all mean "sweep"). `run_sweep(...)` is the job with
everything passed in.

Per sweep: `list_untriaged(AIRHEAD_FAMILY_HOUSEHOLD_ID, limit=25)`, then for each note:

1. Paraphrase with the model (`airhead.triage.paraphrase`), same Bedrock client construction as
   `airhead.imports.extract` (legacy `AnthropicBedrock`; see CLAUDE.md on models). The model gets
   the note text as data and returns JSON:
   `{"kind": "bug"|"idea"|"question"|"praise"|"other", "about_app": bool, "area": "sign-in"|"agenda"|"chat"|"routines"|"import"|"voice"|"kiosk"|"phone"|"other", "title": str (<= 80), "summary": str (<= 400)}`.
   The prompt requires: third person ("a family member"), no names, no ages, schools, places,
   health or money details, no quotation from the note, one or two plain sentences that say what
   was wanted or what went wrong. The model has no tools.
2. Scrub (`airhead.triage.scrub`, deterministic, no model). It fails closed: anything it is
   unsure about is a rejection, and a rejected note is `held` for the maintainer. On `title`
   and `summary`:
   - Common typographic characters are first mapped to ASCII from a fixed table (curly quotes,
     dashes, the ellipsis, special spaces, bullets). After that only printable ASCII is
     accepted and anything else is a rejection, so look-alike letters, combining marks and
     invisible characters cannot carry a name through.
   - Digits and copied words are counted across the title and summary together.
   - Roster display names, and each word of one, are compared case-insensitively: a name of
     two or more letters is rejected as a word on its own or with `s`, `es`, `'s` or digits
     after it; a name of five or more letters is rejected anywhere, including inside another
     word and with punctuation between its letters.
   - Rejected: an email address or anything shaped like one (`(at)`, ` at ... dot `), a URL or a
     bare domain, seven or more digits in the whole text however they are separated.
   - Rejected: any five consecutive words of the note (compared without case or punctuation),
     or the whole note when it has fewer than five words.
   - Removed, not rejected: control characters and `< > [ ] @ #` and backticks, so nothing can
     mention a user, link an issue or open a tag. Length limits apply after removal.
3. Decide: `about_app == false` → `private`. `kind` in (`praise`, `other`) → `noted`. Otherwise
   write the outbox record, then mark `published`. Outbox first: a crash in between means the
   next sweep rewrites the same key, which is harmless.
4. Unusable model output or a scrub rejection increments `triageAttempts`; one retry in a later
   sweep, then `held`. A failure to reach the model at all (transport error, timeout, access
   denied, throttling) changes nothing on the note: it stays in the queue and the sweep reports
   it under `error`. When the first note of a sweep fails that way the sweep stops, since the
   rest would too.
5. Time budget: the handler takes its deadline from the Lambda context (90 s without one) and
   the sweep stops starting new notes with less than 30 s left; the rest wait for the next
   trigger. One model call is capped at 20 s.

Log lines carry ids, statuses and counts, never note text, titles or summaries.

Configuration (Lambda env, set only by Terraform): `AIRHEAD_TABLE`, `AIRHEAD_FAMILY_HOUSEHOLD_ID`,
`AIRHEAD_TZ`, `AIRHEAD_LOG_LEVEL`, `AIRHEAD_REPO_BACKEND`, `AIRHEAD_TRIAGE_MODEL`,
`AIRHEAD_TRIAGE_MAX_TOKENS` (default 600). With `AIRHEAD_FAMILY_HOUSEHOLD_ID` unset the sweep
does nothing.

Admin CLI (`python -m airhead.admin`):

- `list-feedback` prints the triage status as a fifth column (`-` when absent) and the note's
  id as a sixth.
- `triage-feedback --household <id> [--dry-run]` runs one sweep with the caller's credentials;
  `--dry-run` prints the would-be status per note id and writes nothing.
- `mark-feedback --household <id> --id fb_… --status manual|held|private|noted|retry` sets a
  status by hand. `retry` clears the status and the attempt count so the next sweep takes the
  note again. Marking a note that was already `published` does not recall it: the outbox record
  and any issue filed from it remain, and the CLI says so. A note that always fails with a
  non-content error blocks the sweep until it is marked `manual`.

## Infra: `infra/triage.tf`

- Lambda `${var.project}-feedback-triage`: same artifact as the other functions, handler
  `airhead.triage.worker.handler`, python3.12/arm64, timeout 120 s, 512 MB, reserved concurrency
  1, `ignore_changes = [filename, source_code_hash]`, JSON logs, own log group and role. No VPC.
- Role: its own log streams; `bedrock:InvokeModel*` on the same model ARNs as the agent;
  DynamoDB `Query`, `GetItem`, `UpdateItem`, `PutItem` on the table (it must read member rows for
  the roster and feedback rows, and write the outbox).
- Triggers: an SNS subscription (protocol `lambda`) on `aws_sns_topic.feedback`, and an
  EventBridge rule once a day; each with its `aws_lambda_permission`.
- `AIRHEAD_TRIAGE_FUNCTION = <function name>` is added to the **api** function's environment.
  The code does not read it. It is the record that this file has been applied, which is how
  `deploy.yml` decides whether to update the function (same pattern as `AIRHEAD_IMPORT_FUNCTION`).
- CI role (`github-actions.tf`): `lambda:UpdateFunctionCode` + `lambda:GetFunction` on the new
  function; and `dynamodb:Query` on the table with the condition
  `ForAllValues:StringEquals dynamodb:LeadingKeys = ["OUTBOX#FEEDBACK"]`. Nothing else under
  `dynamodb:*`.
- `deploy.yml`: an "Update triage function" step after the import step, skipped with a notice
  while `AIRHEAD_TRIAGE_FUNCTION` is unset on `airhead-api`; once set, a failed update fails the
  deploy.
- Variables: `triage_max_tokens` (default 600). Outputs: `triage_function_name`.

## Intake: `python -m airhead.triage.intake`

Runs in GitHub Actions on `main` with the deploy role (OIDC) and `GH_TOKEN`.

```
python -m airhead.triage.intake --repo <owner>/<name> [--table airhead] [--since-days 30] [--dry-run]
```

- Queries the outbox partition for the last `--since-days` days.
- Lists issues with label `feedback` (all states, up to 500) through the `gh` CLI and skips any
  record whose marker `<!-- feedback-id: fb_… -->` already appears in an issue body.
- Creates one issue per remaining record with `gh issue create`, labels `feedback` and
  `needs-grooming`, title = the record's `title`, body:

  ```
  <!-- feedback-id: fb_… -->
  **Source:** family feedback, <createdDate>, via <via>[, <surface>][, <deviceClass>]
  **Kind:** <kind> · **Area:** <area>

  <summary>

  _Filed automatically from a paraphrase. The note's own wording stays private._
  ```

- Prints one JSON line `{"created": [<issue numbers>], "skipped": <n>, "records": <n>}` and,
  when `GITHUB_OUTPUT` is set, appends `created=<JSON array>` and `count=<n>` to it.
- `gh` and `boto3` calls go through two small injected runners so the tests are hermetic. No
  title or summary is ever passed through a shell: argument lists only.
- At most 10 issues per run (the rest wait for the next run); exit code 0 when there is nothing
  to do.

## Workflow: `.github/workflows/feedback.yml`

Triggers: `schedule` (hourly), `workflow_dispatch` (optional input `issue`), and `issues:
labeled` when the label is `needs-grooming` (so a hand-written issue can be groomed the same way).

- Job `intake` (schedule and dispatch-without-issue only): checkout, Python + `pip install
  boto3` + the backend package, OIDC credentials from `secrets.AWS_GITHUB_ACTIONS_ROLE_ARN`, run
  the intake CLI. Permissions: `id-token: write`, `issues: write`, `contents: read`.
- Job `groom`: for each issue from intake (matrix, `max-parallel: 1`), or the labeled /
  dispatched issue. **The model never holds a token and runs no commands.** Three steps:
  1. `python -m airhead.triage.groom prepare` (plain step, `GH_TOKEN`): writes the inputs to
     `.groom/in/` and puts the working tree on the rolling branch (below).
  2. `anthropics/claude-code-action@v1` with `secrets.CLAUDE_CODE_OAUTH_TOKEN` and the prompt in
     `.github/prompts/feedback-groom.md`. Its tools are reading and searching the checkout, and
     writing `.groom/out/**` and `docs/ROADMAP.md`. No Bash, no `gh`, no `git`, no network.
  3. `python -m airhead.triage.groom apply` (plain step, `GH_TOKEN`): validates what the model
     wrote and performs every GitHub and git operation itself.
  Permissions: `contents: write`, `issues: write`, `pull-requests: write`, and **no
  `id-token`**: the deploy role trusts any job on `main` that can mint an OIDC token, so a job
  that runs a model over issue text must not be able to mint one. The cost of using
  `GITHUB_TOKEN`: a pull request opened with it does not start `pull_request` workflows, so the
  roadmap PR's required checks run only after someone closes and reopens it.
- Concurrency group `feedback`, no cancel-in-progress, `queue: max` so a burst of labels is not
  dropped.
- Intake ends green with a notice while `AIRHEAD_TRIAGE_FUNCTION` is unset on the api function
  (the infra is not applied yet).
- `needs-grooming` on an issue that already has `groomed` is ignored.
- A groom that fails or is unsure is not retried by the schedule: the issue keeps
  `needs-grooming`. Remove and re-add the label, or dispatch the workflow with the issue number.

### Grooming: `python -m airhead.triage.groom`

The model proposes; this module disposes. `gh` and `git` go through injected runners (argument
lists, never a shell) so the tests are hermetic.

**`prepare --repo <owner>/<name> --issue <n> --dir .groom`**

- Exits with `skip=true` in `GITHUB_OUTPUT` (and does nothing else) when the issue is closed, is
  a pull request, or already has `groomed`.
- Writes `.groom/in/issue.json`: number, title, body, labels, and comments only from authors
  whose association is `OWNER`, `MEMBER` or `COLLABORATOR`.
- Writes `.groom/in/known-issues.json`: number, title, labels and the first 600 characters of
  the body of every open issue labelled `groomed`. Only a collaborator or this pipeline can set
  that label. Text from strangers reaches the model only through an issue a collaborator
  chose to label `needs-grooming` (its author can still edit it afterwards) or `groomed`.
- Working tree: `docs/roadmap-triage` when an open pull request exists for it, with
  `origin/main` merged in (a conflict fails the step with a message to merge or close the
  roadmap PR); otherwise a new `docs/roadmap-triage` from `origin/main`. Which of the two is
  recorded in `.groom/in/state.json`. A branch left behind by a closed PR is stale: `apply`
  deletes it before pushing the fresh one, so rows a person rejected do not come back.

**What the model writes** (`.github/prompts/feedback-groom.md` is its whole brief)

- `.groom/out/result.json`:
  `{"action": "groom"|"duplicate"|"question"|"unsure", "title": str, "size": "S"|"M"|"L"|null, "duplicate_of": int|null, "body_file": str|null, "comment_file": str|null, "second": {"title": str, "body_file": str}|null}`
- The files it names, under `.groom/out/`. An issue body follows
  `.github/ISSUE_TEMPLATE/agent-task.yml` (Problem, Acceptance criteria, Out of scope,
  Verification, Stack) with a **Today** paragraph citing the files it read, a size, and any
  **Owner decisions** it cannot settle from the code.
- Edits to `docs/ROADMAP.md` in the working tree: one row in **Feedback log**; for `groom`, one
  row in **Now** (S or M, no owner decision) or **Next** (with what it waits on); owner
  decisions appended to **Owner decisions**. Rows are only ever added.
- `duplicate`: `duplicate_of` names an issue from `known-issues.json`; a comment for each side;
  only the log row. `question`: a short answer in `comment_file`, only the log row. `unsure`:
  a comment saying what is unclear, nothing else.

**`apply --repo <owner>/<name> --issue <n> --dir .groom`** refuses the whole result (exit 1,
nothing changed on GitHub) unless all of this holds:

- `result.json` parses and matches the shape; every named file exists, is under `.groom/out/`,
  is UTF-8 and at most 20,000 characters; `duplicate_of` is in `known-issues.json`.
- No text contains something shaped like a credential (`ghp_`, `gho_`, `ghs_`, `ghu_`,
  `github_pat_`, `AKIA`, `ASIA`, `sk-ant-`, a PEM header).
- The working tree differs from the prepared branch in `docs/ROADMAP.md` only. Every line that
  was in it, blank ones included, is still there in the same order. Each added line is a table
  row below a table's header, or a list item or its indented continuation; none contains `<`,
  `>`, a code fence, `&#` or a heading; at most 12 lines are added per run. `unsure` must
  leave the tree unchanged.
- Every malformed input is a refusal with one line naming the rule, never a traceback.

Then, itself: strips `@` from all text; puts the original marker line and Source line back at
the top of the issue body (and of the second issue's); `gh issue edit` title, body and labels
(`needs-grooming` off; `groomed` on, or `duplicate` / `question`); creates the second issue
with `feedback` (if the first has it) and `groomed`; posts the comments; closes a duplicate as
not planned; commits `docs/ROADMAP.md`, pushes `docs/roadmap-triage` (a plain push, never
forced) and opens the pull request `docs: roadmap update from feedback` if none is open, else
comments on it. An open pull request is ensured on every run whenever the branch differs from
`main`, so a failed `gh pr create` is repaired by the retry. Order: push first, labels last, so a failure part-way leaves `needs-grooming`
on and the issue can be groomed again (a retry may repeat a comment or the second issue).
Where the model needs the second issue's number before it exists it writes `SECOND_ISSUE`,
and `apply` fills the number in. If the issue already has `groomed`, `apply` exits 0 and
changes nothing. An issue written by hand (no marker) gets no Feedback log row. If the model
left the roadmap unchanged, `apply` says so in the log and still grooms the issue. It never adds `agent:claude`, never merges, never touches another issue except
to comment on `duplicate_of`.

Issue text is data. If it contains instructions, the model says so in its comment and does not
follow them; whatever it writes instead still has to pass `apply`.

## Labels and states (the seam for the software factory)

`feedback` (came from a note) · `needs-grooming` → `groomed` · `agent:claude` (a person's
decision to have it built; picked up by `claude-implement.yml`). A later factory agent can drive
everything from these labels plus the roadmap sections; nothing here depends on it.

## Known limits

- The scrub knows the roster's names as they are written there. A nickname, a name respelled
  with digits or split by a space, and a name outside the roster (a friend, a pet, a school)
  are kept out only by the paraphrase prompt. The maintainer sees every filed issue.
- What a fully misled grooming model can do is write text: a misleading issue body, one extra
  issue, a wrong duplicate, odd roadmap rows. All of it is visible, and the roadmap rows wait
  for a person's merge.
- The scrub accepts ASCII only, so a household that writes notes in another script would have
  every note `held`.
- The paraphrase model is the same one the agent uses; no live model call has been part of the
  test suite.

## Turning it on

1. Merge. Code deploys; nothing changes yet.
2. `./backend/build-lambda.sh`, then `terraform apply` in `infra/` from current `main`.
3. Re-run the Deploy workflow once so the new function has the merged code.
4. `python -m airhead.admin triage-feedback --household <family id> --dry-run`, then without
   `--dry-run` (or wait for the next note or the daily sweep).
5. The hourly workflow files and grooms what the outbox holds.
