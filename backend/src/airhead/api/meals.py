"""Meal planning: the `/api/meals` routes (docs/MEALS-CONTRACT.md)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/meals", tags=["meals"])
