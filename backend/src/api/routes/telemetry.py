"""Virtual Telemetry, 19-Asset Health, Calibration & Degradation Prediction routes."""
from __future__ import annotations

from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...assets.registry import list_asset_definitions, resolve_asset_id
from ...orchestrator.instance import get_orchestrator
from ...security import require_roles
from ...simulation.health.degradation import (
    get_health_calibration,
    predict_asset_degradation,
    update_health_calibration,
)
from ...telemetry.ingestion import get_ingestion_service
from ...telemetry.models import SIGNAL_REGISTRY

router = APIRouter(prefix="/telemetry", tags=["telemetry"])


@router.get("/signals")
async def get_signals(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> list[dict]:
    return [
        {
            "signal_id": s.signal_id,
            "entity_type": s.entity_type,
            "description": s.description,
            "unit": s.unit,
            "sampling_interval_s": s.sampling_interval_us / 1_000_000,
            "provenance": s.provenance,
        }
        for s in SIGNAL_REGISTRY.values()
    ]


@router.get("/snapshot")
async def get_telemetry_snapshot(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Return unified virtual telemetry across all 19 assets, labeled SIMULATED."""
    svc = get_ingestion_service()
    try:
        orch = get_orchestrator()
        svc.refresh(orchestrator=orch)
    except Exception:
        svc.refresh(orchestrator=None)
    return svc.snapshot()


@router.get("/assets")
async def list_monitored_assets(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Return all 19 monitored asset definitions paired with live observed telemetry."""
    svc = get_ingestion_service()
    try:
        orch = get_orchestrator()
        svc.refresh(orchestrator=orch)
    except Exception:
        svc.refresh(orchestrator=None)
    snap = svc.snapshot()
    defs = {d.asset_id: d.to_dict() for d in list_asset_definitions()}
    return {
        "count": len(defs),
        "model_version": snap["model_version"],
        "label": "SIMULATED",
        "fleet_health": snap["fleet_health"],
        "definitions": defs,
        "assets": snap["assets"],
    }


@router.get("/calibration")
async def get_calibration(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Return explicit, versioned simulation health/sensor calibration parameters."""
    return get_health_calibration().to_dict()


class CalibrationUpdateRequest(BaseModel):
    updates: Dict[str, float]


@router.put("/calibration/{asset_class}")
async def put_calibration(
    asset_class: str,
    req: CalibrationUpdateRequest,
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Admin-only update of explicit health calibration parameters."""
    try:
        cal = update_health_calibration(asset_class, req.updates)
        return {"ok": True, "calibration": cal.to_dict()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class PredictDegradationRequest(BaseModel):
    asset_id: str
    duration_s: float = Field(gt=0.0, le=86400.0)
    speed_factor: float = Field(default=1.0, ge=0.0, le=2.0)
    load_ratio: float = Field(default=1.0, ge=0.0, le=3.0)
    duty_cycle: float = Field(default=1.0, ge=0.0, le=1.0)


@router.post("/predict")
async def predict_degradation_endpoint(
    req: PredictDegradationRequest,
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Predict counterfactual degradation using the exact same calibrated physics model."""
    aid = resolve_asset_id(req.asset_id) or req.asset_id
    orch = get_orchestrator()
    gt = orch.asset_states.get(aid)
    if not gt:
        raise HTTPException(status_code=404, detail=f"Asset '{req.asset_id}' not found")
    pred = predict_asset_degradation(
        gt,
        duration_s=req.duration_s,
        speed_factor=req.speed_factor,
        load_ratio=req.load_ratio,
        duty_cycle=req.duty_cycle,
    )
    return {"provenance": "counterfactual", "label": "SIMULATED_PREDICTION", **pred.to_dict()}
