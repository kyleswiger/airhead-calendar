"""Routine push reminders: the `/api/reminders` routes (docs/REMINDERS-CONTRACT.md)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/reminders", tags=["reminders"])
