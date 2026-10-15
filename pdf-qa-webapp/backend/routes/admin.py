"""Admin routes for previewing and executing universal 'clear all chunks' maintenance."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, status

PIPELINE_ROOT = str(Path(__file__).resolve().parents[2] / "pdf-qa-pipeline")
if PIPELINE_ROOT not in sys.path:
    sys.path.insert(0, PIPELINE_ROOT)

from maintenance.clear_chunks import (
    IngestionInProgressError,
    clear_all_chunks,
    preview_clear_counts,
)

router = APIRouter()


@router.get("/clear-chunks/preview")
async def preview_clear_all_chunks() -> dict[str, Any]:
    """Returns real current counts per store before clearing chunks."""
    return preview_clear_counts()


@router.post("/clear-chunks")
async def execute_clear_all_chunks(
    payload: Optional[dict[str, Any]] = Body(default=None),
) -> dict[str, Any]:
    """Executes clear_all_chunks when confirm == 'CLEAR'.

    - Missing or wrong confirm token -> 400 Bad Request (nothing changes).
    - Active ingestion job running -> 409 Conflict (nothing changes).
    """
    body = payload or {}
    confirm = body.get("confirm")
    if confirm != "CLEAR":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Confirmation failed: body must include {\"confirm\": \"CLEAR\"}.",
        )

    reason = str(body.get("reason") or "ui_danger_zone_clear_all_chunks")
    backup = bool(body.get("backup", True))
    dry_run = bool(body.get("dry_run", False))

    try:
        report = clear_all_chunks(
            actor="ui",
            reason=reason,
            backup=backup,
            dry_run=dry_run,
        )
    except IngestionInProgressError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )

    return report
