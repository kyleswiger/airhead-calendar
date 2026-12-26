# Airhead Calendar

> Gets everything out of my airy head and into the calendar.

A family calendar for a wall-mounted kitchen touchscreen, built around two ideas that
off-the-shelf calendars don't do: **relevance tiers** (work noise collapses to one band,
household commitments stay legible) and an **agentic interface** (talk or type to add,
move, and query events).

Full spec: [`docs/PRD.md`](docs/PRD.md).

## Why

Combined family calendars become unreadable. One person's work calendar alone can carry five
meetings a day; a week view across three people is dense enough that nobody can answer the
only question that matters — *who is doing what, and does it affect me?*

Existing open-source calendars solve storage and sync well. None solve signal. That's the gap
this fills: every event is classified by household impact, and the default view shows only
what affects the household. Work blocks collapse into a single "busy 9:00–15:00 (5)" band
that expands on tap.

## Layout

| Path | What |
|---|---|
| `backend/` | Python 3.12+ · FastAPI · Mangum on Lambda. Domain model, API, agent loop, sync adapters |
| `frontend/` | Vite · React · TypeScript. Kitchen display + PWA |
| `infra/` | Terraform. Single stack, S3 + CloudFront now, API/data layer next |
| `kiosk/` | Display-device provisioning (Chromium kiosk, watchdog, power management) |
| `docs/` | PRD and ADRs |

## Development

```bash
# backend
cd backend
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest

# frontend
cd frontend
npm ci && npm run dev
npx playwright install chromium && npm run test:e2e   # phone + kiosk smoke suite, fixture mode
```

## Phone

The same bundle serves two shells. The kitchen display is the default; a phone gets a
chat-first shell (`frontend/src/phone/`): Ask is home, with today at a glance above the
composer, and Agenda and Routines are one tap away.

- **Which shell** is decided in `frontend/src/lib/surface.ts`: phone when the screen's short
  side is 500 CSS px or less, or the window is narrower than 900px. Height is never part of
  the rule, so an on-screen keyboard cannot flip the wall display. Pin a device with
  `?surface=kiosk` or `?surface=phone` (remembered on that device); `?surface=auto` clears it.
  A small wall panel (a 7" 800x480 screen, a cheap tablet in portrait) falls on the phone side
  of that rule: load it once with `?surface=kiosk`.
- **Phone CSS cannot reach the kiosk**: every selector in `frontend/src/phone/*.css` starts
  with `.phone` or `html[data-surface="phone"]`, and the smoke suite fails on one that does not.
- **Voice** is push-to-talk through the browser's own speech recognition, where the browser
  has one. The browser sends the audio to its vendor's speech service (Google for Chrome,
  Apple for Safari); Airhead never receives or stores audio, only the text, and the text
  lands in the composer to be sent or fixed. The mic is offered in the demo and, since the
  owner's decision of 2026-12-25, the family realm (`VOICE_REALMS` in
  `frontend/src/phone/voicePolicy.ts`). Where the browser has no speech recognition the mic does not
  appear (reported for Home Screen web apps on iOS and iPadOS; not checked on a device); the
  keyboard's own dictation key works everywhere.
- **Installable** from the browser menu (manifest and icons in `frontend/public/`; no
  service worker, so no offline mode). Files in `public/` are not content-hashed but are
  served with a one-year immutable cache, so every reference carries `?v=N`: bump it in
  `index.html` and `manifest.json` when an icon or the manifest changes.

## Deploying your own

This repo carries no deployment-specific values. You supply them in two gitignored files.

```bash
cd infra
cp backend.hcl.example backend.hcl              # your TF state bucket + lock table
cp terraform.tfvars.example terraform.tfvars    # your domain

terraform init -backend-config=backend.hcl
terraform plan
terraform apply
```

Then ship the site:

```bash
./deploy.sh
```

Prerequisites: an AWS account, a domain registered in Route 53 with its hosted zone already
present, and an S3 bucket + DynamoDB table for Terraform state.

### Family sign-in

The site opens on a launch screen: **Sign in to our calendar** (private) or **View the demo**
(public placeholder household `hh_1`). The family calendar is a separate DynamoDB partition
(`var.family_household_id`, default `hh_family`) served at `/family/api/*`, where API Gateway's
JWT authorizer checks a Cognito access token before the Lambda runs. Cognito signs in the
*household* (the kitchen screen is a shared device); the person acting is picked on screen
(tap the name chip beside the clock).

After `terraform apply`, create the login and the roster. Real names are arguments, never
committed:

```bash
POOL=$(terraform -chdir=infra output -raw cognito_user_pool_id)
HH=$(terraform -chdir=infra output -raw family_household_id)

aws cognito-idp admin-create-user --user-pool-id "$POOL" --username kitchen \
  --message-action SUPPRESS
aws cognito-idp admin-set-user-password --user-pool-id "$POOL" --username kitchen \
  --password '<12+ chars, with a number>' --permanent

cd backend
.venv/bin/python -m airhead.admin add-member --household "$HH" \
  --id mem_<name> --name '<Name>' --role adult --color '#7aa2f7'   # repeat per person
.venv/bin/python -m airhead.admin list-members --household "$HH"
```

Without `--permanent` the first sign-in asks for a new password. The screen stays signed in
for `family_session_days` (default 365). It only signs out when Cognito rejects the refresh
token; a network outage keeps the session. To sign out a lost or stolen device:
`aws cognito-idp admin-user-global-sign-out --user-pool-id "$POOL" --username kitchen`.

### Feedback

Someone signed in to the family calendar can send a note to whoever looks after the
deployment: from the **Feedback** form in the phone shell, or by asking the agent from the
phone or the kitchen screen ("tell <name> the week view is too small", "ask <name> my
questions from tonight"). The public demo has neither. Contract: `docs/FEEDBACK-CONTRACT.md`.

Every note is saved in the family partition for a year and, once the infra is applied, emailed
through an SNS topic. The household can send 20 a day. Set the recipient in the gitignored
`infra/terraform.tfvars`, never in the repo:

```hcl
feedback_email           = "you@example.com"   # where notes are emailed
feedback_owner_member_id = "mem_<name>"        # the recipient's roster id, so the agent knows them by name
```

Then `terraform apply` and click the confirmation link SNS mails to that address; nothing is
delivered until you do. The email is plain text and names the family member who sent it, so
use an inbox you are happy to see that in. The code works before the apply and without either
variable: notes are stored and nothing is emailed. Read what is stored with:

```bash
cd backend
.venv/bin/python -m airhead.admin list-feedback --household "$HH"   # newest first; shows whether each was emailed
```

### Calendar import

Someone signed in to the family calendar can show Airhead a shared calendar and have the
events pre-filled: a school-year calendar, a team schedule, a concert list. On the phone,
attach photos or PDFs in the chat and say who it is for ("<name> is in 4th grade at the
elementary school, orchestra and chess club, this year and next"); or paste a link in chat on the phone or the
kitchen screen. A background job reads it, usually in a minute or two, and the phone shows the
proposed events to tick or untick. Nothing reaches the calendar until an adult approves the
list, and a whole import can be undone afterwards. The public demo has none of this.
Contract: `docs/IMPORT-CONTRACT.md`.

What it reads: web pages, PDFs, images, public Google Drive / Docs / Sheets files and public
calendar feeds. It fetches only `https` addresses on the public internet, and it does not try
to get around a site that refuses automated readers: it says so and asks for the document's own
link, a PDF or a screenshot instead. Uploaded files sit in a private bucket for at most a day
and are deleted when the job finishes. The household can run 10 imports a day.

It needs infrastructure the other features do not: an upload bucket and a third Lambda for the
long-running read (`infra/imports.tf`). Until `terraform apply` has created them the feature is
simply off: no attach button, no agent tool. After the apply, re-run the Deploy workflow once so
the new function gets the current code; every later merge updates it with the others.

```bash
./backend/build-lambda.sh
cd infra && terraform apply      # adds the bucket, the import function and their grants
gh workflow run deploy.yml       # ships the code to the new function
```

## M1: the control plane

M1 adds the DynamoDB table, the `api` Lambda, and an API Gateway HTTP API. The Lambda ships
as a zip built from source, so **build before you apply** — Terraform reads the package with
`data "archive_file"`, which needs the build directory to exist at plan time.

```bash
./backend/build-lambda.sh     # → backend/build/api/  (gitignored)

cd infra
terraform init -backend-config=backend.hcl
terraform apply
```

The build cross-compiles for `arm64` via pip's `--platform`, so it works from any machine —
but if you change `architectures` on the Lambda, change `LAMBDA_ARCH` in the script to match
or `pydantic-core` fails to import on the first request.

The frontend reads the API host at **build** time, not runtime, so it needs the output baked
in before `deploy.sh` runs:

```bash
export VITE_API_BASE=$(terraform -chdir=infra output -raw api_base_url)
./deploy.sh
```

M1 uses the raw `execute-api` URL; a custom domain is a later milestone. CORS allows exactly
`https://<subdomain>.<root_domain>`, so the API is not reachable from a page served anywhere
else — including `localhost` during frontend development. Run the backend locally
(`cd backend && .venv/bin/python dev_server.py` — seeded in-memory SQLite plus localhost-only
CORS) rather than pointing a dev server at the deployed API.

## M2: the agent

M2 adds a second Lambda (`airhead-agent`) and the `POST /api/agent/turn` route in front
of it. The agent calls Claude Sonnet 4.6 through **AWS Bedrock** (legacy
`AnthropicBedrock` client in the `anthropic` SDK — the bedrock-runtime InvokeModel
path — model id `us.anthropic.claude-sonnet-4-6`), authenticated with the Lambda
role's own SigV4 credentials. Not the Mantle endpoint and not Opus 5: this AWS
account is not onboarded to bedrock-mantle, and Opus 5 / Sonnet 5 are access-gated
on this account even on the legacy path (unlocking them means contacting AWS Sales).
The model stays env-configurable (`AIRHEAD_AGENT_MODEL` / `var.agent_model`) for a
future upgrade.

**There is no API key.** No SSM parameter, no KMS key, no out-of-band `put-parameter`
step — access is the `bedrock:InvokeModel*` grant on the agent role in `iam.tf`, and
model spend appears on the AWS bill. The one prerequisite outside Terraform: the
account must have **Bedrock model access for the configured Claude model enabled in
us-east-1** (Bedrock console → Model access). Without it, the first turn fails with an
AccessDenied from Bedrock even though IAM is correct.

The agent Lambda ships from the **same build as the api Lambda** — same `airhead` package,
same `airhead.handler.handler`, same zip. `./backend/build-lambda.sh` still builds one
artifact; M2 adds a second function over it, with its own role, timeout, and log group.
It exists separately so that the role serving CRUD can never invoke the model, and so
that a 25-second model turn and a 15-second timeout on a DynamoDB query can coexist.

Tuning lives in `variables.tf` under the M2 divider — `agent_effort` (`low`/`medium`/`high`)
is the cost and latency lever worth sweeping first; `agent_max_tokens` caps thinking *plus*
reply on Opus 5, so it is not a reply-length setting.

`agent_reserved_concurrency` defaults to 3. It is a spend cap, not a performance setting:
a retry loop on the kitchen display costs real money per minute at Opus pricing, and past
three simultaneous turns in a three-person household something is wrong.

## Things that will bite you

- **`project` must never change after the first apply.** It prefixes every resource name;
  changing it is a full teardown and rebuild.
- **`dns.tf` must never create a hosted zone.** The registrar creates one at domain
  registration and delegates to it. A second zone for the same name resolves for nobody —
  so this uses `data "aws_route53_zone"`. Keep it that way, including in any future module.
- **No Lambda gets a VPC attachment.** Nothing here needs to be inside a VPC, and VPC
  endpoints are an expensive way to find that out.
- **Secrets live in SSM Parameter Store as SecureString** — OAuth refresh tokens, CalDAV
  app passwords. Never in the repo, never in `.tfvars`. (The model needs no secret at
  all — Bedrock access is IAM.)
- **`deploy.sh` uses `npm ci`, not `npm install`.** A stale `node_modules` beside an updated
  `package.json` fails at build time with an unresolvable-import error that looks like broken
  source.
- **Branch from `main`, and delete the base branch when merging a stack.** GitHub only
  auto-retargets a stacked PR when its base is deleted; otherwise the stacked PR merges into
  a dead branch, reports MERGED, and the code is nowhere.

## Status

M0 to M2 are done and released; the phone surface, routines, family sign-in, feedback and
calendar import have shipped since (see `CHANGELOG.md`). What is next, and what it is waiting
on, is in [`docs/ROADMAP.md`](docs/ROADMAP.md).

## License

MIT
