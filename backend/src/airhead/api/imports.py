"""`/api/imports` (docs/IMPORT-CONTRACT.md § HTTP API).

A thin wrapper over `airhead.imports.service`, which the agent's `start_import` tool
shares. What this module owns is the realm: the demo is open to the internet and this
feature fetches links and runs a model on them, so the refusal is a *route* dependency -
FastAPI resolves those first, before the actor lookup touches the roster.

Every write is a POST because API Gateway's family routes are listed per method.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi import status as http_status
from fastapi.responses import JSONResponse

from airhead.api.deps import Actor, DemoRealm, HouseholdId, get_import_service, verified_claims
from airhead.api.errors import Forbidden, error_body
from airhead.api.schemas import (
    ErrorDetail,
    ImportApplied,
    ImportApplyIn,
    ImportConfigOut,
    ImportCounts,
    ImportCreated,
    ImportCreateIn,
    ImportDraftOut,
    ImportOut,
    ImportResponse,
    ImportSourceOut,
    ImportsResponse,
    ImportUndone,
    ImportUploadOut,
)
from airhead.domain import Member
from airhead.imports.service import FileSpec, ImportService
from airhead.imports.types import Confidence, DraftEvent, ImportJob, ImportRejected

_REJECTED_STATUS: dict[str, int] = {
    "forbidden": 403,
    "not_found": 404,
    "conflict": 409,
    "validation_error": 422,
    "rate_limited": 429,
    "not_configured": 503,
}


async def import_rejected(_: Request, exc: ImportRejected) -> JSONResponse:
    """The service's refusals in the API's one error shape. Installed by `airhead.api.app`."""
    return JSONResponse(
        status_code=_REJECTED_STATUS[exc.code], content=error_body(exc.code, exc.message)
    )


def _family_only(demo: DemoRealm) -> None:
    if demo:
        raise Forbidden("Calendar import is not available on the public demo.")


# Absent fields are left out rather than sent as null: the contract marks them `?`.
router = APIRouter(prefix="/api/imports", tags=["imports"], dependencies=[Depends(_family_only)])

Service = Annotated[ImportService, Depends(get_import_service)]


@router.get("/config", response_model=ImportConfigOut)
def get_config(_household: HouseholdId, service: Service) -> ImportConfigOut:
    return ImportConfigOut.model_validate(service.config(), from_attributes=True)


@router.post(
    "",
    response_model=ImportCreated,
    response_model_exclude_none=True,
    status_code=http_status.HTTP_201_CREATED,
)
def create_import(
    body: ImportCreateIn,
    request: Request,
    actor: Actor,
    household_id: HouseholdId,
    service: Service,
) -> ImportCreated:
    created = service.create(
        household_id=household_id,
        actor=actor,
        urls=body.urls,
        files=[FileSpec(f.name, f.content_type, f.size) for f in body.files],
        note=body.note,
        for_member_id=body.for_member_id,
        cognito_sub=(verified_claims(request) or {}).get("sub"),
    )
    return ImportCreated(
        import_=import_out(created.job, reader=actor),
        uploads=[
            ImportUploadOut(file_id=u.file_id, url=u.form.url, fields=u.form.fields)
            for u in created.uploads
        ],
    )


@router.get("", response_model=ImportsResponse, response_model_exclude_none=True)
def list_imports(
    actor: Actor,
    household_id: HouseholdId,
    service: Service,
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
) -> ImportsResponse:
    jobs = service.list(household_id=household_id, limit=limit)
    return ImportsResponse(imports=[import_out(j, reader=actor, drafts=False) for j in jobs])


@router.get("/{import_id}", response_model=ImportOut, response_model_exclude_none=True)
def get_import(
    import_id: str, actor: Actor, household_id: HouseholdId, service: Service
) -> ImportOut:
    return import_out(service.get(household_id=household_id, import_id=import_id), reader=actor)


@router.post(
    "/{import_id}/start",
    response_model=ImportResponse,
    response_model_exclude_none=True,
    status_code=http_status.HTTP_202_ACCEPTED,
)
def start_import(
    import_id: str, actor: Actor, household_id: HouseholdId, service: Service
) -> ImportResponse:
    job = service.start(household_id=household_id, actor=actor, import_id=import_id)
    return ImportResponse(import_=import_out(job, reader=actor))


@router.post("/{import_id}/apply", response_model=ImportApplied, response_model_exclude_none=True)
def apply_import(
    import_id: str,
    body: ImportApplyIn,
    actor: Actor,
    household_id: HouseholdId,
    service: Service,
) -> ImportApplied:
    applied = service.apply(
        household_id=household_id, actor=actor, import_id=import_id, draft_ids=body.draft_ids
    )
    return ImportApplied(
        import_=import_out(applied.job, reader=actor),
        created=len(applied.event_ids),
        skipped=applied.skipped,
        event_ids=applied.event_ids,
    )


@router.post("/{import_id}/undo", response_model=ImportUndone, response_model_exclude_none=True)
def undo_import(
    import_id: str, actor: Actor, household_id: HouseholdId, service: Service
) -> ImportUndone:
    undone = service.undo(household_id=household_id, actor=actor, import_id=import_id)
    return ImportUndone(
        import_=import_out(undone.job, reader=actor),
        removed=undone.removed,
        remaining=undone.remaining,
    )


@router.post(
    "/{import_id}/discard", response_model=ImportResponse, response_model_exclude_none=True
)
def discard_import(
    import_id: str, actor: Actor, household_id: HouseholdId, service: Service
) -> ImportResponse:
    job = service.discard(household_id=household_id, actor=actor, import_id=import_id)
    return ImportResponse(import_=import_out(job, reader=actor))


# --- serialization ------------------------------------------------------------


def import_out(job: ImportJob, *, reader: Member, drafts: bool = True) -> ImportOut:
    return ImportOut(
        import_id=job.import_id,
        status=job.status,
        created_at=job.created_at,
        updated_at=job.updated_at,
        created_by=job.created_by,
        for_member_id=job.for_member_id,
        note=job.note,
        sources=[
            ImportSourceOut(kind=s.kind, label=s.label, status=s.status, detail=s.detail)
            for s in job.sources
        ],
        summary=job.summary,
        error=(
            ErrorDetail(code=job.error_code, message=job.error_message or "")
            if job.error_code
            else None
        ),
        counts=ImportCounts(drafts=len(job.drafts), applied=job.applied_count),
        drafts=[_draft_out(d, reader) for d in job.drafts] if drafts else None,
    )


def _draft_out(draft: DraftEvent, reader: Member) -> ImportDraftOut:
    duplicate_of, selected = draft.duplicate_of_event_id, draft.selected_by_default
    if not reader.is_adult:
        # The match may be an adults-only event, and saying that a title is "already on the
        # calendar" would tell a minor it exists. They cannot apply the list either way.
        duplicate_of, selected = None, draft.confidence is not Confidence.LOW
    return ImportDraftOut(
        draft_id=draft.draft_id,
        title=draft.title,
        all_day=draft.all_day,
        start_date=draft.start_date,
        end_date=draft.end_date,
        start_time=draft.start_time.strftime("%H:%M") if draft.start_time else None,
        end_time=draft.end_time.strftime("%H:%M") if draft.end_time else None,
        location=draft.location,
        involves=draft.involves,
        tier=draft.tier,
        source_label=draft.source_label,
        confidence=draft.confidence,
        note=draft.note,
        duplicate_of_event_id=duplicate_of,
        event_id=draft.event_id,
        selected_by_default=selected,
    )
