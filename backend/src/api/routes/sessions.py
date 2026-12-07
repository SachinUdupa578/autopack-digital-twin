"""Sessions and Operating Conditions API routes."""
from __future__ import annotations

import time
from typing import Dict, Any
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ...security import require_roles
from ...config.operating_conditions import build_initial_conditions

router = APIRouter(prefix="/sessions", tags=["sessions"])

_ACTIVE_SESSION: Dict[str, Any] = {
    "session_id": "session-default-01",
    "state": "ACTIVE",
    "version": 1,
    "started_at": time.time(),
    "locked": False,
    "emergency_stop": False,
}

_CONDITIONS = build_initial_conditions()


def get_current_conditions_dict() -> Dict[str, float]:
    return {k: float(v.value) for k, v in _CONDITIONS.items()}


@router.get("/active")
async def get_active_session(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    from ...system.lifecycle import get_lifecycle_manager, SystemState
    lifecycle = get_lifecycle_manager()
    is_locked = lifecycle.state == SystemState.RUNNING
    return {
        "session": {**_ACTIVE_SESSION, "locked": is_locked},
        "conditions": {k: {**v.to_dict(), "locked": is_locked} for k, v in _CONDITIONS.items()},
    }


@router.post("/emergency-stop")
async def trigger_emergency_stop(
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    _ACTIVE_SESSION["emergency_stop"] = True
    _ACTIVE_SESSION["state"] = "EMERGENCY_STOPPED"
    try:
        from ...orchestrator.instance import get_orchestrator
        get_orchestrator().pause()
    except Exception:
        pass
    return {"status": "ok", "state": _ACTIVE_SESSION["state"]}


@router.post("/resume")
async def resume_session(
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    _ACTIVE_SESSION["emergency_stop"] = False
    _ACTIVE_SESSION["state"] = "ACTIVE"
    try:
        from ...orchestrator.instance import get_orchestrator
        get_orchestrator().resume()
    except Exception:
        pass
    return {"status": "ok", "state": _ACTIVE_SESSION["state"]}


class UpdateConditionRequest(BaseModel):
    name: str
    value: float


@router.post("/conditions")
async def update_condition(
    req: UpdateConditionRequest,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    from ...system.lifecycle import get_lifecycle_manager, SystemState
    lifecycle = get_lifecycle_manager()
    if lifecycle.state == SystemState.RUNNING:
        raise HTTPException(
            status_code=400,
            detail="Conditions are locked while production system is RUNNING. Pause or stop the system to modify.",
        )
    if req.name not in _CONDITIONS:
        raise HTTPException(status_code=404, detail="Condition not found.")
    cond = _CONDITIONS[req.name]
    if cond.min_value is not None and req.value < cond.min_value:
        raise HTTPException(status_code=400, detail=f"Value {req.value} below minimum {cond.min_value}")
    if cond.max_value is not None and req.value > cond.max_value:
        raise HTTPException(status_code=400, detail=f"Value {req.value} exceeds maximum {cond.max_value}")
    cond.value = req.value

    # Apply updated operating conditions directly to simulation orchestrator
    try:
        from ...orchestrator.instance import get_orchestrator
        get_orchestrator().apply_operating_conditions({req.name: float(req.value)})
    except Exception:
        pass

    return {"status": "ok", "condition": cond.to_dict(), "applied_to_simulation": True}
