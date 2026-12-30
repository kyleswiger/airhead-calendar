"""Personal task lists: the `/api/tasks` routes (docs/TASKS-CONTRACT.md)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/tasks", tags=["tasks"])
