"""What-If & Live Scenario Library API routes."""
from __future__ import annotations

import time
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from ...agents.coordinator import get_batch_planning_coordinator
from ...alarms.service import get_alarm_service
from ...orchestrator.instance import get_orchestrator
from ...scenarios.engine import (
    SCENARIO_CATALOG,
    get_live_scenario_controller,
    get_whatif_engine,
)
from ...security import require_roles
from ...system.lifecycle import get_lifecycle_manager
from ...telemetry.ingestion import get_ingestion_service

router = APIRouter(prefix="/scenarios", tags=["scenarios"])


@router.get("/presets")
async def list_presets(
    category: Optional[str] = None,
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> list[dict]:
    items = [s.to_dict() for s in SCENARIO_CATALOG.values()]
    if category and category != "all":
        items = [s for s in items if s["category"] == category]
    return items


@router.get("/live")
async def get_live_scenario_status(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    ctrl = get_live_scenario_controller()
    return ctrl.get_status()


class ApplyLiveScenarioRequest(BaseModel):
    scenario_id: str
    target_asset_id: Optional[str] = None


@router.post("/live/apply")
async def apply_live_scenario(
    req: ApplyLiveScenarioRequest,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    """Apply a predefined scenario at the next safe production boundary (non-stacking)."""
    ctrl = get_live_scenario_controller()
    orch = get_orchestrator()
    ing = get_ingestion_service()
    alarm_svc = get_alarm_service()
    lifecycle = get_lifecycle_manager()
    coord = get_batch_planning_coordinator()
    use_gate = bool(lifecycle.is_running and lifecycle.enable_sequential_twin_gate and coord._running)

    try:
        res = ctrl.apply_live_scenario(
            scenario_id=req.scenario_id,
            orchestrator=orch,
            ingestion_service=ing,
            target_asset_id=req.target_asset_id,
            actor_id=user.get("uid", "operator"),
            actor_role=user.get("role", "operator"),
            defer_demand_to_coordinator=use_gate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    deferred = res.pop("deferred_orders", None)
    if deferred:
        now_ms = int(time.time() * 1000)
        batch_id = f"scen_batch_{now_ms % 1000000}"
        coord.enqueue_frozen_batch(
            batch_id=batch_id,
            window_start_ms=now_ms,
            window_end_ms=now_ms,
            orders=deferred,
        )
        res["gated_batch_id"] = batch_id

    alarm_svc.check_conditions(orch, ingestion_service=ing)
    return res


@router.post("/live/restore")
async def restore_live_scenario(
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    """Safely end active live scenario and restore saved pre-scenario baseline."""
    ctrl = get_live_scenario_controller()
    orch = get_orchestrator()
    ing = get_ingestion_service()
    alarm_svc = get_alarm_service()

    res = ctrl.restore_live_scenario(
        orchestrator=orch,
        ingestion_service=ing,
        actor_id=user.get("uid", "operator"),
        actor_role=user.get("role", "operator"),
    )
    alarm_svc.check_conditions(orch, ingestion_service=ing)
    return res


class RunScenarioRequest(BaseModel):
    preset_id: Optional[str] = None
    agent_id: str = "rule_based"
    ambient_temp_c: float = 25.0
    injected_fault_line: Optional[int] = None
    order_count: int = 10
    use_live_baseline: bool = False


@router.post("/run")
async def run_scenario(
    req: RunScenarioRequest,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    """Run an isolated shadow execution scenario without mutating live production."""
    engine = get_whatif_engine()
    base_orch = get_orchestrator() if req.use_live_baseline else None
    result = engine.run_isolated_shadow(
        preset_id=req.preset_id,
        agent_id=req.agent_id,
        ambient_temp_c=req.ambient_temp_c,
        injected_fault_line=req.injected_fault_line,
        order_count=req.order_count,
        base_orchestrator=base_orch,
    )
    return result


@router.get("/history")
async def list_scenario_history(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> list[dict]:
    engine = get_whatif_engine()
    return engine.history


@router.get("/export/csv")
async def export_scenarios_csv(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
):
    engine = get_whatif_engine()
    csv_data = engine.export_csv()
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=autopack_scenarios.csv"},
    )


@router.get("/snapshots/{snapshot_id}")
async def get_snapshot(
    snapshot_id: str,
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    engine = get_whatif_engine()
    data = engine.load_snapshot(snapshot_id)
    if not data:
        raise HTTPException(status_code=404, detail="Snapshot not found")
    return data
