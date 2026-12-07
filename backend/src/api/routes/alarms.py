"""Alarms & Automatic Protection Approval API routes."""
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query

from ...alarms.service import get_alarm_service
from ...orchestrator.instance import get_orchestrator
from ...security import require_roles
from ...telemetry.ingestion import get_ingestion_service

router = APIRouter(prefix="/alarms", tags=["alarms"])


@router.get("")
async def list_alarms(
    state: Optional[str] = Query(None, description="Filter by state: ACTIVE|ACKNOWLEDGED|CLEARED"),
    alarm_type: Optional[str] = Query(None, description="Filter by alarm type"),
    severity: Optional[str] = Query(None, description="Filter by severity: WARNING|ERROR|CRITICAL"),
    asset_id: Optional[str] = Query(None, description="Filter by asset ID"),
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> list:
    svc = get_alarm_service()
    return svc.list_alarms(state=state, alarm_type=alarm_type, severity=severity, asset_id=asset_id)


@router.get("/unread-count")
async def unread_alarm_count() -> dict:
    """Unacknowledged active alarm count for status bar display."""
    svc = get_alarm_service()
    active_alarms = svc.list_alarms(state="ACTIVE")
    critical_active = sum(1 for a in active_alarms if a.get("severity") == "CRITICAL")
    return {
        "active": svc.active_count,
        "unacknowledged": svc.unacknowledged_count,
        "critical_active": critical_active,
    }


@router.get("/protection")
async def list_protection_status(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """List protected/stopped assets, diagnoses, and audit history."""
    orch = get_orchestrator()
    svc = get_alarm_service()
    protected = [
        {
            "asset_id": gt.asset_id,
            "fault_state": gt.fault_state,
            "protected_stopped": gt.protected_stopped,
            "protection_reason": gt.protection_reason,
            "diagnosis": gt.diagnosis,
            "recommended_recovery": gt.recommended_recovery,
            "escalated_zone": gt.escalated_zone,
            "temperature_c": round(gt.temperature_c, 2),
            "vibration_mms": round(gt.vibration_mms, 2),
            "current_amps": round(gt.current_amps, 2),
        }
        for gt in orch.asset_states.values()
        if gt.protected_stopped or gt.fault_state in ("PROTECTED_STOP", "RESTORED_PENDING_APPROVAL", "UNAVAILABLE")
    ]
    return {
        "protected_assets": protected,
        "audit_history": svc.list_protective_actions(),
    }


@router.post("/assets/{asset_id}/approve-restart")
async def approve_asset_restart(
    asset_id: str,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    """Authorize restart of a protected-stopped asset after safety verification."""
    orch = get_orchestrator()
    alarm_svc = get_alarm_service()
    ing_svc = get_ingestion_service()

    try:
        res = orch.approve_asset_restart(
            asset_id,
            actor_id=user.get("uid", "operator"),
            actor_role=user.get("role", "operator"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    alarm_svc.mark_protection_approved(res["asset_id"], user.get("uid", "operator"), user.get("role", "operator"))
    ing_svc.refresh(orchestrator=orch, force=True)
    alarm_svc.check_conditions(orch, ingestion_service=ing_svc)
    return res


@router.post("/{alarm_id}/ack")
async def acknowledge_alarm(
    alarm_id: str,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    svc = get_alarm_service()
    result = svc.acknowledge(alarm_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Alarm {alarm_id} not found")
    return result


@router.post("/{alarm_id}/clear")
async def clear_alarm(
    alarm_id: str,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    svc = get_alarm_service()
    result = svc.clear(alarm_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Alarm {alarm_id} not found")
    return result
