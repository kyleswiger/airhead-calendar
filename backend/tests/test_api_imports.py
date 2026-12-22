"""`/api/imports` through the real Lambda entry point.

As in `test_api_family.py`: the realm and the verified `sub` hang off the API Gateway
event, which a TestClient never builds.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest

from airhead.api import deps
from airhead.api.app import app
from airhead.domain import Member, MemberRole
from airhead.imports.launch import LambdaLauncher, LocalLauncher
from airhead.imports.service import ImportService
from airhead.imports.types import (
    IMPORTS_DAILY_CAP,
    STALE_AFTER_SECONDS,
    Confidence,
    DraftEvent,
    ImportErrorCode,
    ImportJob,
    ImportSource,
    ImportStatus,
    SourceKindIn,
    SourceStatus,
)
from airhead.imports.uploads import InMemoryFileStore, S3FileStore
from airhead.repo.imports import SqliteImportRepo, new_import_id
from airhead.repo.sqlite import connect
from fakes import HOUSEHOLD, ROSTER, TZ, InMemoryEventRepo, InMemoryMemberRepo
from test_api_family import invoke
from test_feedback import Clock

FAMILY = "hh_family_test"
NOW = datetime(2026, 8, 4, 20, 15, 30, tzinfo=UTC)
STAMP = "2026-08-04T20:15:30Z"
CLAIMS = {"sub": "0f6e-test-sub", "token_use": "access"}
URL = "https://example.org/calendar"
BASE = "/family/api/imports"
PARENT, TEEN = (
    Member(
        member_id=f"mem_{name.lower()}",
        household_id=FAMILY,
        display_name=name,
        role=role,
        color="#7aa2f7",
    )
    for name, role in (("Parent", MemberRole.ADULT), ("Teen", MemberRole.MINOR))
)
DRAFTS = [
    DraftEvent(
        draft_id="d_1",
        title="Fall break",
        all_day=True,
        start_date=date(2026, 10, 12),
        end_date=date(2026, 10, 16),
        duplicate_of_event_id="evt_adults_only",
        selected_by_default=False,
    ),
    DraftEvent(
        draft_id="d_2",
        title="Orchestra concert",
        all_day=False,
        start_date=date(2026, 12, 10),
        start_time=time(18, 30),
        end_time=time(20, 0),
        location="Auditorium",
        involves=["mem_teen"],
        tier="T1",
        source_label="example.org/calendar",
        confidence=Confidence.LOW,
        note="Hard to read.",
        selected_by_default=False,
    ),
]


class SpyMembers(InMemoryMemberRepo):
    reads = 0

    def get(self, household_id: str, member_id: str) -> Member | None:
        self.reads += 1
        return super().get(household_id, member_id)


@dataclass
class World:
    repo: SqliteImportRepo
    events: InMemoryEventRepo
    members: SpyMembers
    files: InMemoryFileStore
    launched: list[tuple[str, str]]
    clock: Clock

    def seed(self, status: ImportStatus = ImportStatus.READY, **kw: Any) -> str:
        now = self.clock()
        fields: dict[str, Any] = {
            "import_id": new_import_id(now),
            "household_id": FAMILY,
            "created_at": now,
            "updated_at": now,
            "created_by": "mem_parent",
            "drafts": [replace(d) for d in DRAFTS],
        }
        job = ImportJob(status=status, **{**fields, **kw})
        self.repo.create(job)
        return job.import_id


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setenv("AIRHEAD_HOUSEHOLD_ID", HOUSEHOLD)
    monkeypatch.setenv("AIRHEAD_FAMILY_HOUSEHOLD_ID", FAMILY)
    for name in ("BUCKET", "FUNCTION", "FAKE"):
        monkeypatch.delenv(f"AIRHEAD_IMPORT_{name}", raising=False)
    deps.get_settings.cache_clear()

    conn = connect(":memory:")
    clock = Clock(NOW)
    built = World(
        repo=SqliteImportRepo(conn, clock=clock),
        events=InMemoryEventRepo(),
        members=SpyMembers([*ROSTER, PARENT, TEEN]),
        files=InMemoryFileStore(),
        launched=[],
        clock=clock,
    )
    launcher = LocalLauncher(lambda hh, i: built.launched.append((hh, i)))
    app.dependency_overrides.clear()
    app.dependency_overrides.update(
        {
            deps.get_import_repo: lambda: built.repo,
            deps.get_event_repo: lambda: built.events,
            deps.get_member_repo: lambda: built.members,
            deps.get_import_files: lambda: built.files,
            deps.get_import_launcher: lambda: launcher,
            deps.get_clock: lambda: clock,
            deps.get_tz: lambda: TZ,
        }
    )
    yield built
    app.dependency_overrides.clear()
    deps.get_settings.cache_clear()
    conn.close()


def call(
    method: str,
    path: str = "",
    body: dict[str, Any] | None = None,
    *,
    member: str | None = "mem_parent",
    claims: dict[str, Any] | None = CLAIMS,
    query: str = "",
    base: str = BASE,
) -> tuple[int, Any]:
    return invoke(method, f"{base}{path}", member=member, claims=claims, body=body, query=query)


def error(result: tuple[int, Any]) -> tuple[int, str]:
    status, payload = result
    assert set(payload) == {"error"} and payload["error"]["message"]
    return status, payload["error"]["code"]


# --- each route --------------------------------------------------------------


def test_config(world: World) -> None:
    assert call("GET", "/config") == (
        200,
        {
            "enabled": True,
            "maxUrls": 5,
            "maxFiles": 5,
            "maxPdfBytes": 8 * 1024 * 1024,
            "maxImageBytes": 3_500_000,
            "accept": ["application/pdf", "image/jpeg", "image/png", "image/webp", "image/gif"],
            "dailyCap": 10,
        },
    )


def test_create_from_links(world: World) -> None:
    status, payload = call(
        "POST", body={"urls": [f"{URL}?key=x"], "note": "Orchestra only", "forMemberId": "mem_teen"}
    )
    assert status == 201
    ((household, import_id),) = world.launched
    assert household == FAMILY
    assert payload == {
        "import": {
            "importId": import_id,
            "status": "queued",
            "createdAt": STAMP,
            "updatedAt": STAMP,
            "createdBy": "mem_parent",
            "forMemberId": "mem_teen",
            "note": "Orchestra only",
            "sources": [{"kind": "url", "label": "example.org/calendar", "status": "pending"}],
            "counts": {"drafts": 0, "applied": 0},
            "drafts": [],
        },
        "uploads": [],
    }
    stored = world.repo.get(FAMILY, import_id)
    assert stored is not None and stored.cognito_sub == CLAIMS["sub"]


def test_create_with_files_then_start(world: World) -> None:
    status, payload = call(
        "POST",
        body={"files": [{"name": "fridge.jpg", "contentType": "image/jpeg", "size": 2000}]},
    )
    assert status == 201
    assert payload["import"]["status"] == "awaiting_upload"
    (upload,) = payload["uploads"]
    assert set(upload) == {"fileId", "url", "fields"} and upload["fileId"] == 0
    path = f"/{payload['import']['importId']}/start"

    assert error(call("POST", path)) == (422, "validation_error")
    world.files.put(upload["fields"]["key"], b"x" * 3_500_001)
    assert error(call("POST", path)) == (422, "validation_error")
    assert world.launched == []

    world.files.put(upload["fields"]["key"], b"x" * 2000)
    status, payload = call("POST", path)
    assert (status, payload["import"]["status"]) == (202, "queued")
    assert set(payload) == {"import"}
    assert len(world.launched) == 1
    assert error(call("POST", path)) == (409, "conflict")


def test_get_carries_the_drafts(world: World) -> None:
    import_id = world.seed(
        summary="Kept the music.",
        sources=[
            ImportSource(
                kind=SourceKindIn.URL,
                label="example.org/calendar",
                status=SourceStatus.SKIPPED,
                detail="Too many pages.",
                url=f"{URL}?key=s3cret",
            )
        ],
    )
    status, payload = call("GET", f"/{import_id}")
    assert status == 200
    assert payload["summary"] == "Kept the music."
    assert payload["sources"] == [
        {
            "kind": "url",
            "label": "example.org/calendar",
            "status": "skipped",
            "detail": "Too many pages.",
        }
    ]
    assert "error" not in payload and "s3cret" not in str(payload)
    assert payload["counts"] == {"drafts": 2, "applied": 0}
    assert payload["drafts"] == [
        {
            "draftId": "d_1",
            "title": "Fall break",
            "allDay": True,
            "startDate": "2026-10-12",
            "endDate": "2026-10-16",
            "involves": [],
            "tier": "T2",
            "confidence": "high",
            "duplicateOfEventId": "evt_adults_only",
            "selectedByDefault": False,
        },
        {
            "draftId": "d_2",
            "title": "Orchestra concert",
            "allDay": False,
            "startDate": "2026-12-10",
            "startTime": "18:30",
            "endTime": "20:00",
            "location": "Auditorium",
            "involves": ["mem_teen"],
            "tier": "T1",
            "sourceLabel": "example.org/calendar",
            "confidence": "low",
            "note": "Hard to read.",
            "selectedByDefault": False,
        },
    ]


def test_a_minor_reads_the_import_but_not_what_it_matched(world: World) -> None:
    status, payload = call("GET", f"/{world.seed()}", member="mem_teen")
    assert status == 200
    assert "evt_adults_only" not in str(payload)
    assert [d["selectedByDefault"] for d in payload["drafts"]] == [True, False]


def test_a_silent_job_reads_as_a_timeout(world: World) -> None:
    import_id = world.seed(ImportStatus.READING, drafts=[])
    world.clock.at += timedelta(seconds=STALE_AFTER_SECONDS + 1)
    status, payload = call("GET", f"/{import_id}")
    assert (status, payload["status"], payload["error"]["code"]) == (200, "failed", "timeout")
    assert payload["error"]["message"]


def test_list_is_newest_first_without_drafts(world: World) -> None:
    ids = []
    for _ in range(12):
        ids.append(world.seed())
        world.clock.at += timedelta(seconds=1)
    status, payload = call("GET")
    assert status == 200
    assert [i["importId"] for i in payload["imports"]] == ids[:1:-1]
    assert all("drafts" not in i for i in payload["imports"])
    assert payload["imports"][0]["counts"] == {"drafts": 2, "applied": 0}
    assert len(call("GET", query="limit=1")[1]["imports"]) == 1
    for bad in ("limit=0", "limit=21", "limit=x"):
        assert error(call("GET", query=bad)) == (422, "validation_error")


def test_apply_undo_and_discard(world: World) -> None:
    import_id = world.seed(for_member_id="mem_teen")
    status, payload = call("POST", f"/{import_id}/apply", {"draftIds": ["d_1"]})
    assert status == 200
    (event,) = world.events.list_by_source(FAMILY, import_id)
    assert (event.owner_member_id, event.created_by) == ("mem_teen", "mem_parent")
    assert (payload["created"], payload["skipped"]) == (1, 0)
    assert payload["eventIds"] == [event.event_id]
    assert payload["import"]["status"] == "applied"
    assert payload["import"]["counts"] == {"drafts": 2, "applied": 1}
    assert payload["import"]["drafts"][0]["eventId"] == event.event_id

    status, payload = call("POST", f"/{import_id}/apply", {"draftIds": ["d_1", "d_2"]})
    assert (status, payload["created"], payload["skipped"]) == (200, 1, 1)

    status, payload = call("POST", f"/{import_id}/undo")
    assert (status, payload["removed"], payload["remaining"]) == (200, 2, 0)
    assert payload["import"]["status"] == "ready"
    assert all(e.is_deleted for e in world.events.list_by_source(FAMILY, import_id))

    status, payload = call("POST", f"/{import_id}/discard")
    assert (status, payload["import"]["status"]) == (200, "discarded")


# --- refusals ----------------------------------------------------------------

WRITES = [
    ("", {"urls": [URL]}),
    ("/{id}/start", None),
    ("/{id}/apply", {"draftIds": ["d_1"]}),
    ("/{id}/undo", None),
    ("/{id}/discard", None),
]
READS = ["", "/config", "/{id}"]
ROUTES = [("POST", path, body) for path, body in WRITES] + [("GET", p, None) for p in READS]


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
@pytest.mark.parametrize("member", ["mem_alex", None])
def test_the_demo_is_refused_before_anything_is_read(
    world: World, method: str, path: str, body: Any, member: str | None
) -> None:
    path = path.format(id=world.seed(household_id=HOUSEHOLD))
    result = call(method, path, body, member=member, claims=None, base="/api/imports")
    assert error(result) == (403, "forbidden")
    assert world.members.reads == 0 and world.launched == []


@pytest.mark.parametrize(("path", "body"), WRITES)
def test_a_minor_may_not_write(world: World, path: str, body: Any) -> None:
    import_id = world.seed()
    result = call("POST", path.format(id=import_id), body, member="mem_teen")
    assert error(result) == (403, "forbidden")
    stored = world.repo.get(FAMILY, import_id)
    assert stored is not None and stored.status is ImportStatus.READY


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_no_verified_claims_is_401(world: World, method: str, path: str, body: Any) -> None:
    result = call(method, path.format(id=world.seed()), body, claims=None)
    assert error(result) == (401, "unauthorized")


@pytest.mark.parametrize(("path", "body"), WRITES[1:])
def test_unknown_imports_are_404(world: World, path: str, body: Any) -> None:
    result = call("POST", path.format(id="imp_" + "0" * 20), body)
    assert error(result) == (404, "not_found")
    assert error(call("GET", "/imp_nope")) == (404, "not_found")


@pytest.mark.parametrize(("path", "body"), WRITES[1:])
def test_the_wrong_status_is_409(world: World, path: str, body: Any) -> None:
    import_id = world.seed(ImportStatus.DISCARDED)
    assert error(call("POST", path.format(id=import_id), body)) == (409, "conflict")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"note": "nothing to read"},
        {"urls": ["http://example.org"]},
        {"urls": [URL] * 6},
        {"urls": URL},
        {"urls": [URL], "note": "x" * 1001},
        {"urls": [URL], "forMemberId": "mem_alex"},  # the demo household's
        {"urls": [URL], "status": "ready"},
        {"files": [{"name": "a.html", "contentType": "text/html", "size": 1}]},
        {"files": [{"name": "a.pdf", "contentType": "application/pdf"}]},
        {"files": [{"name": "a.pdf", "contentType": "application/pdf", "size": 9_000_000}]},
    ],
)
def test_bad_create_bodies_are_422(world: World, body: dict[str, Any]) -> None:
    assert error(call("POST", body=body)) == (422, "validation_error")
    assert world.launched == []


@pytest.mark.parametrize(
    "body", [{}, {"draftIds": []}, {"draftIds": ["d_1"] * 61}, {"draftIds": ["d_x"]}]
)
def test_bad_apply_bodies_are_422(world: World, body: dict[str, Any]) -> None:
    result = call("POST", f"/{world.seed()}/apply", body)
    assert error(result) == (422, "validation_error")


def test_the_daily_cap_is_429(world: World) -> None:
    for _ in range(IMPORTS_DAILY_CAP):
        assert call("POST", body={"urls": [URL]})[0] == 201
    assert error(call("POST", body={"urls": [URL]})) == (429, "rate_limited")
    assert len(world.launched) == IMPORTS_DAILY_CAP


# --- configuration -----------------------------------------------------------


@pytest.fixture
def from_env(world: World, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The store and launcher as `deps` picks them, instead of the overrides."""
    del app.dependency_overrides[deps.get_import_files]
    del app.dependency_overrides[deps.get_import_launcher]

    def configure(**env: str) -> None:
        for key, value in env.items():
            monkeypatch.setenv(f"AIRHEAD_IMPORT_{key}", value)
        deps.get_settings.cache_clear()

    return configure


@pytest.mark.parametrize("env", [{}, {"BUCKET": "b"}, {"FUNCTION": "f"}])
def test_not_set_up_is_off(world: World, from_env: Any, env: dict[str, str]) -> None:
    from_env(**env)
    assert call("GET", "/config")[1]["enabled"] is False
    assert error(call("POST", body={"urls": [URL]})) == (503, "not_configured")
    waiting = world.seed(ImportStatus.AWAITING_UPLOAD)
    assert error(call("POST", f"/{waiting}/start")) == (503, "not_configured")
    # What was already read can still be reviewed.
    assert call("GET", f"/{world.seed()}")[0] == 200


def test_the_environment_selects_the_aws_halves(world: World, from_env: Any) -> None:
    from_env(BUCKET="uploads-test", FUNCTION="import-fn")
    assert call("GET", "/config")[1]["enabled"] is True
    files = deps.get_import_files()
    assert isinstance(files, S3FileStore)
    assert deps.get_import_files() is files  # warm invocations reuse the client
    assert isinstance(deps._lambda_launcher("import-fn"), LambdaLauncher)


def test_the_fake_is_ignored_outside_sqlite(
    world: World, from_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AIRHEAD_REPO_BACKEND", "dynamodb")
    from_env(FAKE="1")
    assert call("GET", "/config")[1]["enabled"] is False


def test_the_fake_runs_the_whole_flow(
    world: World, from_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AIRHEAD_REPO_BACKEND", "sqlite")
    from_env(FAKE="1")
    # In this thread and without the pause, or the test would have to poll.
    monkeypatch.setattr(deps, "LocalLauncher", lambda run, background: LocalLauncher(run))
    monkeypatch.setattr("airhead.imports.fake.clock.sleep", lambda _seconds: None)
    status, payload = call("POST", body={"urls": [URL]})
    assert status == 201
    import_id = payload["import"]["importId"]
    status, payload = call("GET", f"/{import_id}")
    assert (status, payload["status"]) == (200, "ready")
    ids = [d["draftId"] for d in payload["drafts"]]
    assert call("POST", f"/{import_id}/apply", {"draftIds": ids})[1]["created"] == len(ids)


def test_the_agent_gets_a_starter_only_in_the_family_realm_and_when_set_up(world: World) -> None:
    service = ImportService(
        repo=world.repo,
        events=world.events,
        members=world.members,
        clock=world.clock,
        tz=TZ,
        files=world.files,
        launcher=LocalLauncher(lambda *_: None),
    )
    assert deps.get_import_starter(demo=False, service=service) is service
    assert deps.get_import_starter(demo=True, service=service) is None
    assert deps.get_import_starter(demo=False, service=replace(service, files=None)) is None


def test_a_failed_import_says_why(world: World) -> None:
    import_id = world.seed(
        ImportStatus.FAILED,
        drafts=[],
        error_code=ImportErrorCode.FETCH_BLOCKED,
        error_message="Send a PDF instead.",
    )
    _, payload = call("GET", f"/{import_id}")
    assert payload["error"] == {"code": "fetch_blocked", "message": "Send a PDF instead."}
