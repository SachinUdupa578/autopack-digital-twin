"""System lifecycle and status API routes.

Gated by single global START SYSTEM button (ADMIN only).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ...security import require_roles
from ...system.lifecycle import get_lifecycle_manager

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/status")
async def get_system_status() -> dict:
    """Return current system state."""
    mgr = get_lifecycle_manager()
    return {
        "state": mgr.state.value,
        "is_running": mgr.is_running,
        "state_changed_at": mgr._state_changed_at,
    }


@router.get("/simulation/state")
async def get_simulation_state(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Return authoritative simulation state (6 boxes, active balls, inventory)."""
    from ...orchestrator.instance import get_orchestrator
    try:
        orch = get_orchestrator()
        return orch.get_simulation_state()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Simulation state unavailable: {e}")


@router.get("/simulation/events")
async def get_simulation_events(
    limit: int = 100,
    order_id: str | None = None,
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Return authoritative production event stream."""
    from ...orchestrator.instance import get_orchestrator
    orch = get_orchestrator()
    events = orch.event_log
    if order_id:
        events = [e for e in events if e.get("order_id") == order_id]
    return {"total": len(events), "events": list(reversed(events[-limit:]))}


@router.get("/simulation/checkpoint")
async def get_simulation_checkpoint(
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    """Return current simulation checkpoint (positions, reservations, conservation)."""
    from ...orchestrator.instance import get_orchestrator
    orch = get_orchestrator()
    return orch.checkpoint()


@router.post("/simulation/checkpoint")
async def persist_simulation_checkpoint(
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    """Persist current simulation checkpoint to SQLite WAL."""
    from ...orchestrator.instance import get_orchestrator
    orch = get_orchestrator()
    ckpt_id = orch.save_checkpoint_to_db()
    return {"status": "ok", "checkpoint_id": ckpt_id, "sim_tick_us": orch.sim.sim_tick_us}


@router.get("/readiness")
async def get_readiness(
    user: dict = Depends(require_roles("evaluator", "operator", "admin")),
) -> dict:
    """Return full readiness check list."""
    mgr = get_lifecycle_manager()
    return mgr.to_dict()


@router.post("/start")
async def start_system(
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Transition STOPPED -> STARTING -> RUNNING. Admin only."""
    mgr = get_lifecycle_manager()
    result = await mgr.start()
    if not result["ok"]:
        raise HTTPException(status_code=503, detail=result["detail"])
    return result


@router.post("/pause")
async def pause_system(
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Transition RUNNING -> PAUSED. Admin only."""
    mgr = get_lifecycle_manager()
    result = await mgr.pause()
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["detail"])
    return result


@router.post("/resume")
async def resume_system(
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Transition PAUSED -> RUNNING. Admin only."""
    mgr = get_lifecycle_manager()
    result = await mgr.resume()
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["detail"])
    return result


@router.post("/stop")
async def stop_system(
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Gracefully stop the production system. Admin only."""
    mgr = get_lifecycle_manager()
    result = await mgr.stop()
    if not result["ok"]:
        raise HTTPException(status_code=500, detail=result.get("detail", "Stop failed"))
    return result
