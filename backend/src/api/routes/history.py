"""Historical telemetry API routes.

GET /api/v1/history          — query 1 Hz time-series telemetry history with filters & aggregation
GET /api/v1/history/signals  — list available (asset_id, signal, entity_id) combinations
"""
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Depends, Query

from ...config.settings import get_settings
from ...security import require_roles
from ...telemetry.history import available_signals, query_history

router = APIRouter(prefix="/history", tags=["history"])


@router.get("")
async def get_history(
    signal: Optional[str] = Query(None, description="Signal name, e.g. vibration_mms, temperature_c, current_amps"),
    entity_id: Optional[str] = Query(None, description="Legacy entity filter"),
    asset_id: Optional[str] = Query(None, description="Canonical asset ID filter, e.g. L1_P1_FEED, MAIN_BOX_CONVEYOR"),
    line: Optional[str] = Query(None, description="Line filter: all, 1, 2, 3, or shared"),
    from_ts: Optional[float] = Query(None, description="Start Unix timestamp"),
    to_ts: Optional[float] = Query(None, description="End Unix timestamp"),
    range: Optional[str] = Query(None, description="Relative window: 1m, 5m, 15m, 30m"),
    aggregation: str = Query("raw", description="Bucket aggregation: raw, 1s, 10s, 1m"),
    limit: int = Query(2000, ge=1, le=20000),
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> list:
    return await query_history(
        signal=signal,
        entity_id=entity_id,
        asset_id=asset_id,
        line=line,
        from_ts=from_ts,
        to_ts=to_ts,
        range_str=range,
        aggregation=aggregation,
        limit=limit,
    )


@router.get("/signals")
async def list_history_signals(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> list:
    settings = get_settings()
    return await available_signals(settings.db_path)
