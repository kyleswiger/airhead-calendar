"""Injection seams.

Every route reaches storage and the acting member through these functions, so tests
swap in `tests/fakes.py` with `app.dependency_overrides` and production picks its
backend from the environment. Nothing here constructs a boto3 client at import time —
a cold Lambda that imports botocore before it knows whether it needs it pays for that
on every invocation, and pytest would need AWS credentials just to import the app.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, Header, Request

from airhead.api.errors import NotFound, Unauthorized
from airhead.domain import Member
from airhead.feedback import FeedbackChannel, FeedbackNotifier, SnsFeedbackNotifier
from airhead.imports.launch import LambdaLauncher, Launcher, LocalLauncher
from airhead.imports.service import ImportService
from airhead.imports.types import ImportStarter
from airhead.imports.uploads import FileStore, InMemoryFileStore, S3FileStore
from airhead.repo.base import EventRepo, MemberRepo, RoutineRepo, SourceRepo
from airhead.repo.feedback import FeedbackRepo
from airhead.repo.imports import ImportRepo
from airhead.repo.turns import TurnRepo

log = logging.getLogger("airhead.api.deps")

# Daily agent-turn caps (turns started per household per local day; one turn can make
# up to 8 model calls), enforced in
# `airhead.api.budget` before any Bedrock call. Baked in here rather than left to the
# environment because the env vars only exist once Terraform is applied, and a code
# deploy must be safe on its own. A turn costs roughly $0.02-0.05 on Sonnet 4.6 and at
# most ~$0.20 (the agent Lambda's 28s timeout bounds the loop, whatever MAX_ITERATIONS
# says), so:
# - the public demo is unauthenticated and shared by every visitor: 30/day is a handful
#   of people trying it, ~$1/day typical and ~$6/day worst case;
# - the family household is behind Cognito; the PRD budgets ~20 turns/day, so 200 is
#   10x headroom that still bounds a runaway client to ~$40/day.
DEFAULT_DEMO_DAILY_TURNS = 30
DEFAULT_FAMILY_DAILY_TURNS = 200


def _env_int(name: str, default: int) -> int:
    """A non-negative int from the environment; anything else falls back to `default`.

    A typo in a Lambda env var must not turn a spend cap into a crash on every request,
    or - worse - into no cap at all.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        log.warning("bad_env_int", extra={"env": name})
        return default
    if value < 0:
        log.warning("bad_env_int", extra={"env": name})
        return default
    return value


@dataclass(frozen=True, slots=True)
class Settings:
    household_id: str
    tz: str
    backend: str  # "dynamodb" | "sqlite"
    table_name: str
    sqlite_path: str
    agent_model: str
    # Depth, not length: Sonnet 4.6 deprecates `budget_tokens` in favor of `output_config.effort`.
    agent_effort: str
    # Caps thinking *plus* response text, so it is sized well above the visible answer.
    agent_max_tokens: int
    # The private household behind Cognito sign-in. None = family login not deployed yet,
    # so `/family/*` answers 404 and the public demo (`household_id`) is all there is.
    family_household_id: str | None = None
    # Public SPA client id (no secret); served to the login screen by /api/auth/config.
    cognito_client_id: str | None = None
    region: str = "us-east-1"
    # Agent turns per household per local day; 0 switches the agent off for that realm.
    demo_daily_turns: int = DEFAULT_DEMO_DAILY_TURNS
    family_daily_turns: int = DEFAULT_FAMILY_DAILY_TURNS
    # Both optional (docs/FEEDBACK-CONTRACT.md): no topic = notes are stored, not sent;
    # no owner = the agent refers to the maintainer without a name.
    feedback_topic_arn: str | None = None
    feedback_owner_member_id: str | None = None
    # Calendar import (docs/IMPORT-CONTRACT.md): off until both of these exist.
    import_bucket: str | None = None
    import_function: str | None = None
    # Canned drafts, no model, no network. Development only, see `get_settings`.
    import_fake: bool = False
    # Read by the import worker alone.
    import_model: str = "us.anthropic.claude-sonnet-4-6"
    import_effort: str = "medium"
    import_max_tokens: int = 32000
    # Routine reminders (docs/REMINDERS-CONTRACT.md): off until both of these exist.
    vapid_public_key: str | None = None
    reminders_function: str | None = None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    backend = os.environ.get("AIRHEAD_REPO_BACKEND", "dynamodb")
    agent_model = os.environ.get("AIRHEAD_AGENT_MODEL", "us.anthropic.claude-sonnet-4-6")
    return Settings(
        household_id=os.environ.get("AIRHEAD_HOUSEHOLD_ID", "hh_1"),
        tz=os.environ.get("AIRHEAD_TZ", "America/New_York"),
        backend=backend,
        table_name=os.environ.get("AIRHEAD_TABLE", "airhead"),
        sqlite_path=os.environ.get("AIRHEAD_SQLITE_PATH", ":memory:"),
        agent_model=agent_model,
        agent_effort=os.environ.get("AIRHEAD_AGENT_EFFORT", "medium"),
        agent_max_tokens=int(os.environ.get("AIRHEAD_AGENT_MAX_TOKENS", "16000")),
        family_household_id=os.environ.get("AIRHEAD_FAMILY_HOUSEHOLD_ID") or None,
        cognito_client_id=os.environ.get("AIRHEAD_COGNITO_CLIENT_ID") or None,
        region=os.environ.get("AWS_REGION", "us-east-1"),
        demo_daily_turns=_env_int("AIRHEAD_DEMO_DAILY_TURNS", DEFAULT_DEMO_DAILY_TURNS),
        family_daily_turns=_env_int("AIRHEAD_FAMILY_DAILY_TURNS", DEFAULT_FAMILY_DAILY_TURNS),
        feedback_topic_arn=os.environ.get("AIRHEAD_FEEDBACK_TOPIC_ARN") or None,
        feedback_owner_member_id=os.environ.get("AIRHEAD_FEEDBACK_OWNER_MEMBER_ID") or None,
        import_bucket=os.environ.get("AIRHEAD_IMPORT_BUCKET") or None,
        import_function=os.environ.get("AIRHEAD_IMPORT_FUNCTION") or None,
        # SQLite only, so a stray variable can never put made-up events in front of the
        # real household.
        import_fake=os.environ.get("AIRHEAD_IMPORT_FAKE") == "1" and backend == "sqlite",
        import_model=os.environ.get("AIRHEAD_IMPORT_MODEL") or agent_model,
        import_effort=os.environ.get("AIRHEAD_IMPORT_EFFORT") or "medium",
        import_max_tokens=_env_int("AIRHEAD_IMPORT_MAX_TOKENS", 32000),
        vapid_public_key=os.environ.get("AIRHEAD_VAPID_PUBLIC_KEY") or None,
        reminders_function=os.environ.get("AIRHEAD_REMINDERS_FUNCTION") or None,
    )


@lru_cache(maxsize=1)
def sqlite_conn() -> Any:
    """The one SQLite connection of this process (the `sqlite` backend only).

    Shared so a repository that lives in its own module (tasks, meals, reminders) sees
    the same database as the ones built in `_repos`; with `:memory:` a second connection
    would be a second, empty database.
    """
    from airhead.repo.sqlite import connect

    return connect(get_settings().sqlite_path)


@lru_cache(maxsize=1)
def _repos() -> tuple[
    EventRepo, MemberRepo, SourceRepo, TurnRepo, RoutineRepo, FeedbackRepo, ImportRepo
]:
    settings = get_settings()
    if settings.backend == "sqlite":
        from airhead.repo.feedback import SqliteFeedbackRepo
        from airhead.repo.imports import SqliteImportRepo
        from airhead.repo.sqlite import (
            SqliteEventRepo,
            SqliteMemberRepo,
            SqliteRoutineRepo,
            SqliteSourceRepo,
        )
        from airhead.repo.turns import SqliteTurnRepo

        conn = sqlite_conn()
        return (
            SqliteEventRepo(conn),
            SqliteMemberRepo(conn),
            SqliteSourceRepo(conn),
            SqliteTurnRepo(conn),
            SqliteRoutineRepo(conn),
            SqliteFeedbackRepo(conn),
            SqliteImportRepo(conn),
        )

    # Imported lazily: this is the only line in the API package that pulls in boto3.
    from airhead.repo.dynamo import (
        DynamoEventRepo,
        DynamoMemberRepo,
        DynamoRoutineRepo,
        DynamoSourceRepo,
    )
    from airhead.repo.feedback import DynamoFeedbackRepo
    from airhead.repo.imports import DynamoImportRepo
    from airhead.repo.turns import DynamoTurnRepo

    table = settings.table_name
    return (
        DynamoEventRepo(table),
        DynamoMemberRepo(table),
        DynamoSourceRepo(table),
        DynamoTurnRepo(table),
        DynamoRoutineRepo(table),
        DynamoFeedbackRepo(table),
        DynamoImportRepo(table),
    )


FAMILY_SCOPE_KEY = "airhead.family"


def verified_claims(request: Request) -> dict[str, Any] | None:
    """The Cognito claims API Gateway's JWT authorizer verified, or None.

    Read off the Lambda event Mangum keeps in the ASGI scope, never off a header: a
    client can send any header it likes, but `requestContext.authorizer` is written by
    API Gateway and only on routes that carry the authorizer (the `/family/*` routes in
    infra/api.tf). Signature, expiry, issuer and client id are all checked there.
    """
    node: Any = request.scope.get("aws.event")
    for key in ("requestContext", "authorizer", "jwt", "claims"):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node if isinstance(node, dict) and node.get("sub") else None


def get_household_id(request: Request) -> str:
    """Which household this request reads and writes - the realm boundary.

    `/family/*` (prefix stripped by `FamilyPrefixMiddleware`) is the private household
    and requires verified claims; everything else is the public demo. The prefix only
    *selects* the realm - the claims check is the gate - so a `/family` request that
    reaches the unauthorized `$default` route (an unlisted method, say) is a 401, not a
    read of the private calendar.
    """
    settings = get_settings()
    if not request.scope.get(FAMILY_SCOPE_KEY):
        return settings.household_id
    if settings.family_household_id is None:
        raise NotFound("Family calendar is not configured.")
    if verified_claims(request) is None:
        raise Unauthorized("Sign in to view the family calendar.")
    return settings.family_household_id


def is_demo_realm(request: Request) -> bool:
    """True on the public, unauthenticated demo; False on `/family/*`.

    Keyed off the same scope flag `get_household_id` uses to pick the realm, so the two
    cannot disagree about which household a request is in.
    """
    return not request.scope.get(FAMILY_SCOPE_KEY)


def get_turn_budget(demo: Annotated[bool, Depends(is_demo_realm)]) -> int:
    """Today's agent-turn cap for the realm this request is in."""
    settings = get_settings()
    return settings.demo_daily_turns if demo else settings.family_daily_turns


def _utc_now() -> datetime:
    return datetime.now(UTC)


def get_clock() -> Callable[[], datetime]:
    """Server time, as a seam: tests pin it rather than racing the wall clock."""
    return _utc_now


def get_tz() -> str:
    return get_settings().tz


def get_event_repo() -> EventRepo:
    return _repos()[0]


def get_member_repo() -> MemberRepo:
    return _repos()[1]


def get_source_repo() -> SourceRepo:
    return _repos()[2]


def get_turn_repo() -> TurnRepo:
    return _repos()[3]


def get_routine_repo() -> RoutineRepo:
    return _repos()[4]


def get_feedback_repo() -> FeedbackRepo:
    return _repos()[5]


def get_import_repo() -> ImportRepo:
    return _repos()[6]


@lru_cache(maxsize=1)
def _sns_notifier(topic_arn: str) -> FeedbackNotifier:
    # Cached for its client, which warm invocations reuse.
    return SnsFeedbackNotifier(topic_arn)


def get_feedback_notifier() -> FeedbackNotifier | None:
    topic_arn = get_settings().feedback_topic_arn
    return _sns_notifier(topic_arn) if topic_arn else None


def get_feedback_channel(
    request: Request,
    household_id: Annotated[str, Depends(get_household_id)],
    demo: Annotated[bool, Depends(is_demo_realm)],
    repo: Annotated[FeedbackRepo, Depends(get_feedback_repo)],
    notifier: Annotated[FeedbackNotifier | None, Depends(get_feedback_notifier)],
    clock: Annotated[Callable[[], datetime], Depends(get_clock)],
    tz: Annotated[str, Depends(get_tz)],
) -> FeedbackChannel | None:
    """How this request may reach the maintainer, or None on the public demo.

    None is what keeps `send_feedback` out of the demo agent's tool list altogether; the
    HTTP route refuses the demo before it gets here.
    """
    if demo:
        return None
    claims = verified_claims(request) or {}
    return FeedbackChannel(
        household_id=household_id,
        repo=repo,
        clock=clock,
        tz=tz or "UTC",
        notifier=notifier,
        user_agent=request.headers.get("user-agent"),
        cognito_sub=claims.get("sub"),
        owner_member_id=get_settings().feedback_owner_member_id,
    )


# The import worker's own settings carry the bucket but not the function name, so each of
# these answers for its variable alone and `ImportService.enabled` asks for both.
@lru_cache(maxsize=1)
def _s3_files(bucket: str, region: str) -> FileStore:
    return S3FileStore(bucket, region=region)


@lru_cache(maxsize=1)
def _fake_files() -> FileStore:
    return InMemoryFileStore()


@lru_cache(maxsize=1)
def _lambda_launcher(function_name: str) -> Launcher:
    return LambdaLauncher(function_name)


def get_import_files() -> FileStore | None:
    settings = get_settings()
    if settings.import_fake:
        return _fake_files()
    return _s3_files(settings.import_bucket, settings.region) if settings.import_bucket else None


def get_import_launcher(
    imports: Annotated[ImportRepo, Depends(get_import_repo)],
    events: Annotated[EventRepo, Depends(get_event_repo)],
    members: Annotated[MemberRepo, Depends(get_member_repo)],
    files: Annotated[FileStore | None, Depends(get_import_files)],
    clock: Annotated[Callable[[], datetime], Depends(get_clock)],
    tz: Annotated[str, Depends(get_tz)],
) -> Launcher | None:
    settings = get_settings()
    if not settings.import_fake:
        return _lambda_launcher(settings.import_function) if settings.import_function else None

    def run(household_id: str, import_id: str) -> None:
        from airhead.imports.fake import FakeExtractor
        from airhead.imports.worker import run_job

        run_job(
            household_id,
            import_id,
            imports=imports,
            events=events,
            members=members,
            files=files or _fake_files(),
            extractor=FakeExtractor(delay_seconds=2),
            clock=clock,
            tz=tz,
        )

    return LocalLauncher(run, background=True)


def get_import_service(
    imports: Annotated[ImportRepo, Depends(get_import_repo)],
    events: Annotated[EventRepo, Depends(get_event_repo)],
    members: Annotated[MemberRepo, Depends(get_member_repo)],
    files: Annotated[FileStore | None, Depends(get_import_files)],
    launcher: Annotated[Launcher | None, Depends(get_import_launcher)],
    clock: Annotated[Callable[[], datetime], Depends(get_clock)],
    tz: Annotated[str, Depends(get_tz)],
) -> ImportService:
    return ImportService(
        repo=imports,
        events=events,
        members=members,
        clock=clock,
        tz=tz,
        files=files,
        launcher=launcher,
    )


def get_import_starter(
    demo: Annotated[bool, Depends(is_demo_realm)],
    service: Annotated[ImportService, Depends(get_import_service)],
) -> ImportStarter | None:
    """How the agent may start an import, or None on the public demo and before setup.

    None is what keeps `start_import` out of the tool list altogether; whether the acting
    member is an adult is the service's to check.
    """
    return None if demo or not service.enabled else service


@lru_cache(maxsize=1)
def _anthropic_client() -> Any:
    """The Bedrock client (legacy InvokeModel path), built on first use and reused
    across warm invocations.

    Legacy `AnthropicBedrock` rather than `AnthropicBedrockMantle` on purpose: this
    AWS account is not onboarded to the bedrock-mantle endpoint (every model 403s
    there), while the bedrock-runtime InvokeModel path works today with the
    `us.anthropic.claude-sonnet-4-6` inference profile.

    No API key anywhere: the client SigV4-signs requests with the Lambda role's own
    credentials, so auth is the IAM policy in infra/iam.tf (bedrock:InvokeModel* on the
    Claude inference profile) and billing lands on the AWS account. Locally, the same
    default credential chain applies - any profile with Bedrock access works.

    Never at import time: pytest would need AWS credentials just to import the app, and
    a cold Lambda that imports the SDK before it knows it needs to pays for that on
    every invocation, including the routes that never touch the model.
    """
    from anthropic import AnthropicBedrock

    return AnthropicBedrock(aws_region=os.environ.get("AWS_REGION", "us-east-1"))


def get_runner() -> Any:
    """The agent's model loop (`airhead.agent.runner`).

    Injected as a whole module rather than a bare function so the route can build a
    `TurnRequest` and a `Confirmation` without importing the agent package at module
    scope — that import pulls in the Anthropic SDK, and the HTTP surface is tested
    with a stub of this seam so the routes stay independent of the model loop.
    """
    from airhead.agent import runner

    return runner


def get_agent_tasks(request: Request) -> Any | None:
    """The task service for this agent turn, or None on the public demo.

    Delegates to `airhead.api.tasks.agent_tasks(request)` when that module defines it
    (docs/TASKS-CONTRACT.md). Looked up at call time so this module never imports a
    feature's routes.
    """
    from airhead.api import tasks as tasks_api

    factory = getattr(tasks_api, "agent_tasks", None)
    return factory(request) if factory is not None else None


def get_agent_meals(request: Request) -> Any | None:
    """The meal service for this agent turn, or None on the public demo.

    Delegates to `airhead.api.meals.agent_meals(request)` (docs/MEALS-CONTRACT.md).
    """
    from airhead.api import meals as meals_api

    factory = getattr(meals_api, "agent_meals", None)
    return factory(request) if factory is not None else None


def get_agent_deps(
    runner: Annotated[Any, Depends(get_runner)],
    events: Annotated[EventRepo, Depends(get_event_repo)],
    members: Annotated[MemberRepo, Depends(get_member_repo)],
    routines: Annotated[RoutineRepo, Depends(get_routine_repo)],
    feedback: Annotated[FeedbackChannel | None, Depends(get_feedback_channel)],
    imports: Annotated[ImportStarter | None, Depends(get_import_starter)],
    tasks: Annotated[Any | None, Depends(get_agent_tasks)],
    meals: Annotated[Any | None, Depends(get_agent_meals)],
) -> Any:
    settings = get_settings()
    return runner.AgentDeps(
        events=events,
        members=members,
        routines=routines,
        client=_anthropic_client(),
        model=settings.agent_model,
        effort=settings.agent_effort,
        max_tokens=settings.agent_max_tokens,
        feedback=feedback,
        imports=imports,
        tasks=tasks,
        meals=meals,
    )


def get_actor(
    members: Annotated[MemberRepo, Depends(get_member_repo)],
    household_id: Annotated[str, Depends(get_household_id)],
    x_airhead_member: Annotated[str | None, Header(alias="X-Airhead-Member")] = None,
) -> Member:
    """Resolve the acting member from the `X-Airhead-Member` header.

    Cognito authenticates the *household*, not the person (PRD §13): the kitchen
    screen is a shared device signed in once, and the header picks who is acting from
    that household's roster - the member-selection step. The lookup is scoped by
    `household_id`, which `get_household_id` only resolves to the private household
    after verifying the JWT, so a demo visitor cannot name a family member.
    """
    if not x_airhead_member:
        raise Unauthorized("Missing X-Airhead-Member header.")
    member = members.get(household_id, x_airhead_member)
    if member is None:
        raise Unauthorized("Unknown member.")
    return member


Actor = Annotated[Member, Depends(get_actor)]
Events = Annotated[EventRepo, Depends(get_event_repo)]
Members = Annotated[MemberRepo, Depends(get_member_repo)]
Sources = Annotated[SourceRepo, Depends(get_source_repo)]
Turns = Annotated[TurnRepo, Depends(get_turn_repo)]
Routines = Annotated[RoutineRepo, Depends(get_routine_repo)]
Runner = Annotated[Any, Depends(get_runner)]
AgentRuntime = Annotated[Any, Depends(get_agent_deps)]
HouseholdId = Annotated[str, Depends(get_household_id)]
DemoRealm = Annotated[bool, Depends(is_demo_realm)]
TurnBudget = Annotated[int, Depends(get_turn_budget)]
Clock = Annotated[Callable[[], datetime], Depends(get_clock)]
Tz = Annotated[str, Depends(get_tz)]


def get_estimator() -> Callable[[str, str | None], Any]:
    """`POST /api/routines/estimate`'s model step, as a `(name, context) -> Resolution`.

    A callable rather than a client so the tests fake the whole step. The Bedrock
    client is built lazily *inside* the callable: a catalog hit never invokes it, and
    resolving this dependency must stay free of boto3 for that path.
    """

    def estimate(name: str, context: str | None) -> Any:
        from airhead.routines.estimate import estimate_interval

        return estimate_interval(
            _anthropic_client(), model=get_settings().agent_model, name=name, context=context
        )

    return estimate


Estimator = Annotated[Callable[[str, str | None], Any], Depends(get_estimator)]
