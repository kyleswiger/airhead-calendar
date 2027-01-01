# CLAUDE.md — airhead-calendar

Family calendar for a wall-mounted kitchen touchscreen: relevance tiers (work noise collapses to a
busy band) + an agentic chat interface (Claude via Bedrock). Public repo, no deployment values committed.
Spec: `docs/PRD.md`; queue: `docs/ROADMAP.md`; contracts: `docs/M1-CONTRACT.md`, `docs/M2-CONTRACT.md`, `docs/ROUTINES-CONTRACT.md`, `docs/FEEDBACK-CONTRACT.md`, `docs/FEEDBACK-TRIAGE-CONTRACT.md`, `docs/IMPORT-CONTRACT.md`,
`docs/THEMES-CONTRACT.md`, `docs/REMINDERS-CONTRACT.md`, `docs/TASKS-CONTRACT.md`, `docs/MEALS-CONTRACT.md`.

## Layout
- `backend/` — Python 3.12+, FastAPI + Mangum. `src/airhead/`: `api/` (routes, `deps.py` = env Settings),
  `agent/` (prompt, tool loop, tools), `repo/` (`sqlite.py` / `dynamo.py` behind `base.py`, `turns.py`),
  `routines/`, `imports/` (calendar import: service, fetcher, extractor, worker; shared types in `types.py`),
  `triage/` (feedback triage: worker, paraphrase, scrub, outbox, and the `intake` CLI that CI runs),
  `tasks/` (personal task lists), `meals/` (meal plan, `portions.py` arithmetic), `reminders/` (routine push
  reminders: `webpush.py`, schedule, worker `airhead.reminders.worker.handler`); each of the three keeps its
  repo in `repo/<name>.py`, its routes in `api/<name>.py` and (tasks, meals) its agent tools in `agent/<name>_tools.py`,
  `domain.py`, `recurrence.py`, `handler.py` (Lambda entry `airhead.handler.handler`; the import worker's is
  `airhead.imports.worker.handler`).
- `frontend/` — Vite + React 19 + TS. `src/api.ts` picks real API vs bundled fixtures.
  Two shells in one bundle: kiosk (`App.tsx` + `components/` + `index.css`) and phone (`src/phone/`),
  chosen by `lib/surface.ts`. `src/theme/` = the color themes, `src/meals/` = meal plan client shared by both shells.
  `public/` = manifest + icons + `sw.js` (push only). `e2e/` = Playwright smoke suite.
- `infra/` — Terraform, single stack (S3+CloudFront site, DynamoDB, 5 Lambdas, HTTP API, Cognito, SNS feedback topic,
  import upload bucket, the reminders schedule, GitHub OIDC role).
- `kiosk/` — placeholder README only (M5). `deploy.sh` — manual frontend ship from TF outputs.

## Commands (lint/test/typecheck/validate mirror ci.yml)
```bash
# backend (cd backend)
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest --cov=airhead            # hermetic: SQLite + moto, no AWS
.venv/bin/python dev_server.py            # :8000, seeded SQLite, localhost CORS
./build-lambda.sh                          # -> backend/build/api/ (arm64 wheels, py3.12)

# frontend (cd frontend)
npm ci && npm run typecheck && npm run build
npx playwright install chromium && npm run test:e2e   # fixture mode, agent stubbed; builds + previews on :4173
VITE_API_BASE=http://localhost:8000 npm run dev   # unset VITE_API_BASE = fixture mode

# infra (cd infra)
terraform fmt -check -recursive && terraform init -backend=false && terraform validate
```

## CI/CD (`.github/workflows/`)
- `ci.yml` (PR + push main): backend ruff/pytest on py3.13, frontend typecheck+build+Playwright smoke on node 22,
  terraform fmt/validate (TF 1.9.6, no creds).
- `deploy.yml` (push to main, or `workflow_dispatch` = ship both): paths-filtered. Backend → builds
  once, `update-function-code` on `airhead-api`, `airhead-agent` and (once applied) `airhead-import`, `airhead-feedback-triage` and `airhead-reminders`. Frontend → resolves API URL /
  bucket (`airhead-site-<account>`) / CloudFront id (by comment) from the live account, builds, syncs S3,
  invalidates. **Merge to main = prod deploy; no approval gate, no staging env.**
- `release.yml`: release-please (`simple`) on main → release PRs + `CHANGELOG.md`.
- `secret-scan.yml`: gitleaks (config `.gitleaks.toml`); false positives → `gitleaks:allow` or allowlist.
- `claude.yml` (@claude mentions) and `claude-code-review.yml` (auto review on every PR).
- `claude-implement.yml`: the owner adds `agent:claude` to a groomed issue, an agent builds it, and a PR opens only if the
  verify command passes on a clean runner. Shared code and docs: aws-reusable-workflows `docs/claude-implement.md`.
- `feedback.yml` (hourly, dispatch, or the `needs-grooming` label): files issues from the feedback outbox, then a
  Claude job grooms each one and updates the rolling PR `docs/roadmap-triage`. Its brief is `.github/prompts/feedback-groom.md`.
- Terraform is **never** run by CI. Infra changes = manual `terraform apply` in `infra/` by the owner.

## Environments / config
- One env (prod), us-east-1. Site: `https://<subdomain>.<root_domain>`; API: raw `execute-api` URL.
- Gitignored local files: `infra/backend.hcl` (state bucket/lock table), `infra/terraform.tfvars`
  (`root_domain`, optional `create_github_oidc_provider=false`). Copy from the `.example` files.
- GitHub secrets: `AWS_GITHUB_ACTIONS_ROLE_ARN` (OIDC role, from `terraform output`),
  `CLAUDE_CODE_OAUTH_TOKEN` (Claude workflows).
- Lambda env (set only by `infra/lambda.tf`; names are the contract with `api/deps.py`):
  `AIRHEAD_TABLE`, `AIRHEAD_HOUSEHOLD_ID`, `AIRHEAD_TZ`, `AIRHEAD_LOG_LEVEL`, `AIRHEAD_REPO_BACKEND`,
  `AIRHEAD_AGENT_MODEL`, `AIRHEAD_AGENT_EFFORT`, `AIRHEAD_AGENT_MAX_TOKENS`,
  `AIRHEAD_FAMILY_HOUSEHOLD_ID`, `AIRHEAD_COGNITO_CLIENT_ID`, `AIRHEAD_FEEDBACK_TOPIC_ARN`,
  `AIRHEAD_FEEDBACK_OWNER_MEMBER_ID` (both optional to the code), `AIRHEAD_IMPORT_BUCKET`,
  `AIRHEAD_IMPORT_FUNCTION` (both optional: unset = import off), and on the import function
  `AIRHEAD_IMPORT_MODEL`, `AIRHEAD_IMPORT_EFFORT`, `AIRHEAD_IMPORT_MAX_TOKENS`; on the triage function
  `AIRHEAD_TRIAGE_MODEL`, `AIRHEAD_TRIAGE_MAX_TOKENS`; and `AIRHEAD_TRIAGE_FUNCTION` on the api function, which no
  code reads (it records that `infra/triage.tf` is applied, for `deploy.yml` and `feedback.yml`).
  Reminders: `AIRHEAD_VAPID_PUBLIC_KEY` and `AIRHEAD_REMINDERS_FUNCTION` on the api function (both unset =
  reminders off), and on the reminders function `AIRHEAD_VAPID_PUBLIC_KEY`, `AIRHEAD_VAPID_PRIVATE_KEY_PARAM`,
  `AIRHEAD_VAPID_SUBJECT` plus the table, timezone, log level, backend and family household id.
  Local-only: `AIRHEAD_SQLITE_PATH`, `AIRHEAD_IMPORT_FAKE=1` (canned import drafts, no model or network).
- Two realms, one app: `/api/*` = public demo (`hh_1`), `/family/api/*` = private household behind
  the Cognito JWT authorizer (`infra/cognito.tf`, `api.tf`). `deps.get_household_id` picks the realm
  and trusts only `requestContext.authorizer` claims, never a header. Family roster/users are data:
  `python -m airhead.admin` + `aws cognito-idp`, see README "Family sign-in".
- Frontend build-time: `VITE_API_BASE`, `VITE_MEMBER_ID`.
- No model API key: agent uses Bedrock via the Lambda role (`bedrock:InvokeModel*` in `iam.tf`).
  Future OAuth/CalDAV secrets go in SSM SecureString, never tfvars.

## Gotchas
- Never change `var.project`, `var.household_id` or `var.family_household_id` after apply
  (resource names / DynamoDB PK prefix).
- Family routes are explicit GET/POST/PATCH/DELETE, never ANY: an ANY route would send the
  token-less CORS preflight through the JWT authorizer and 401 it.
- `dns.tf` looks up the hosted zone via data source; never create one.
- No VPC on any Lambda (NAT/endpoint cost). Don't add one.
- Run `build-lambda.sh` before `terraform plan/apply` — `archive_file` needs `backend/build/api/`.
  `LAMBDA_ARCH`/`PYTHON_VERSION` in the script must match the Lambda's `architectures`/runtime.
- `lambda.tf` ignores `filename`/`source_code_hash`: CI owns code, Terraform owns config. The CI role
  cannot change Lambda config/env — env var changes need an apply.
- Vite inlines `VITE_API_BASE` at build; if unset the build succeeds and silently ships fixtures.
- Deployed CORS allows only the site origin; for local frontend dev use `dev_server.py`, not the real API.
- `agent_model` change also requires updating the ARN pair in `iam.tf`'s bedrock policy. Opus 5 /
  Mantle are gated on this account — stay on legacy `AnthropicBedrock` + `us.anthropic.claude-sonnet-4-6`.
- The api and agent Lambda timeouts must stay < 30s (API Gateway integration cap; validated in `variables.tf`).
  The import Lambda is invoked asynchronously and runs up to 900s; never route it through API Gateway.
- `agent_reserved_concurrency` (default 3) is a spend cap, not a perf knob.
- OIDC trust uses the immutable `sub` claim (`repo:kyleswiger@<id>/airhead-calendar@<id>:...`);
  see comments in `infra/github-actions.tf` before touching subject claims.
- `.gitignore` ignores `.claude/` and `build/`; `deploy.sh` and CI both use `npm ci` — keep it that way.
- The kiosk and the phone share one deployed bundle. Phone CSS lives only in `frontend/src/phone/*.css`
  and every selector must start with `.phone` or `html[data-surface="phone"]` (e2e lints it); never
  put phone rules in `index.css`. On the phone 1rem = 10px (root 62.5%), so inputs use `max(16px, …)`.
- `lib/surface.ts` must never use viewport height (an on-screen keyboard would flip the wall display).
  `?surface=kiosk` pins a device.
- `frontend/public/` files are unhashed but deployed `immutable` for a year: bump `?v=N` in `index.html`
  and `manifest.json` when one changes.
- Voice realms: `frontend/src/phone/voicePolicy.ts` (demo and family; the owner approved
  `family` on 2026-12-25). The audio goes to the browser vendor's speech service, never to Airhead.
- Feedback (form + agent `send_feedback` tool) is family-realm only: the demo is public and the
  feature sends email. It stores first and emails best-effort, so a missing topic or a failed
  publish is silent by design; check `notified` with `python -m airhead.admin list-feedback`.
  The recipient (`feedback_email`, `feedback_owner_member_id`) lives in tfvars, never in the repo.
  Where the phone form shows: `frontend/src/phone/feedbackPolicy.ts` (family + fixture, never the public demo).
- Calendar import (`docs/IMPORT-CONTRACT.md`) is family-realm and adults only, and review-before-write:
  the worker only stores drafts, `apply` creates events. It is off until `infra/imports.tf` is applied
  (both env vars unset), and `deploy.yml` skips the import function until `AIRHEAD_IMPORT_FUNCTION`
  appears on `airhead-api`; after that a failed update fails the deploy. Fetching is `https`, public
  addresses only, and never works around a site that blocks automated readers (`imports/fetch.py`).
  Fetched pages, PDFs and images are untrusted data: the extraction model has no calendar tools.
  Where the phone shows it: `frontend/src/phone/importPolicy.ts` (family + fixture, never the public demo).
- Feedback triage (`docs/FEEDBACK-TRIAGE-CONTRACT.md`): a note's own wording never leaves AWS. The triage
  function writes a name-free paraphrase to the outbox partition (`PK = OUTBOX#FEEDBACK`), and that partition
  is all CI can read (`dynamodb:LeadingKeys` condition in `github-actions.tf`). Never widen that statement, never
  log or copy note text into an issue, PR, commit or workflow log, and never weaken `triage/scrub.py` without
  its tests. Statuses and hand overrides: `python -m airhead.admin list-feedback | triage-feedback | mark-feedback`.
- The deploy role trusts any job on `main` that can mint an OIDC token. A job that runs a model over issue,
  PR or comment text must not have `id-token: write`; `feedback.yml`'s `groom` job has none on purpose and
  uses `GITHUB_TOKEN`, so its roadmap PR needs a close and reopen before its required checks run.
- Stacked PRs: delete the base branch on merge so GitHub retargets the child PR.
- Task lists, meals and reminders are family-realm only, like feedback: a route dependency answers `403` on
  the demo, and the agent's task and meal tools and prompt sections are absent there (not refused), which also
  keeps the demo's cached prompt prefix unchanged. Where the phone shows them: `tasksPolicy.ts`,
  `mealsPolicy.ts`, `remindersPolicy.ts` (family + fixture, never the public demo).
- Task lists (`docs/TASKS-CONTRACT.md`): access is checked in `tasks/service.py` before anything is returned and
  no access looks like no list (`404`). Never add a route or tool that reads a list around the service, and
  never log a task title.
- Meal portions (`docs/MEALS-CONTRACT.md`): the numbers in a reply come from `meals/portions.py` through the
  `portion_plan` tool, never from the model. No recipe text is stored or committed.
- Reminders (`docs/REMINDERS-CONTRACT.md`) are off until `infra/reminders.tf` is applied with `vapid_public_key`
  set. The private key is an SSM SecureString created by hand (`aws ssm put-parameter`), never a Terraform
  resource, and only the reminders role can read it. The job posts only to the push-service hosts on the
  allow-list in `reminders/webpush.py`; never widen it for a test. One reminder per routine per due date: the
  marker is written before the send.
- `frontend/public/sw.js` is the one `public/` file that is not `immutable`: `deploy.yml` and `deploy.sh` ship it
  `no-cache`, and it is registered with `updateViaCache: "none"`. It has no `fetch` handler; keep it that way.
- Themes (`docs/THEMES-CONTRACT.md`): a new theme needs a block in `src/theme/themes.css`, a line in
  `themes.ts` and its id in the inline script in `index.html`. That script repeats the phone-or-kiosk rule of
  `lib/surface.ts`; change both together. New CSS takes every color from the theme variables, never a hex value.
- Playwright uses port 4173 and reuses a running server locally. With several worktrees, run it as
  `flock /tmp/airhead-e2e.lock env CI=1 npm run test:e2e` so one tree never tests another's build.
