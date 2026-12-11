"""Digital Twin observed state & audited command API routes."""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ...agents.coordinator import get_batch_planning_coordinator
from ...orchestrator.instance import get_orchestrator
from ...security import require_roles
from ...system.lifecycle import get_lifecycle_manager
from ...system.twin_gate import get_twin_execution_gate
from ...telemetry.ingestion import get_ingestion_service

router = APIRouter(prefix="/twin", tags=["twin"])

_TWIN_COMMAND_LOG: List[Dict[str, Any]] = []


class TwinCommandRequest(BaseModel):
    command_type: str  # START_SYSTEM | STOP_SYSTEM | PAUSE_SYSTEM | RESUME_SYSTEM | PAUSE_LINE | RESUME_LINE
    target: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None


@router.get("/state")
async def get_twin_state(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Return observed twin state estimated strictly from virtual telemetry."""
    svc = get_ingestion_service()
    try:
        orch = get_orchestrator()
        state = svc.twin_state(orchestrator=orch)
    except Exception:
        state = svc.twin_state(orchestrator=None)

    try:
        gate = get_twin_execution_gate()
        coord = get_batch_planning_coordinator()
        dual = gate.build_dual_payload(
            base_production_state=state,
            queued_batches_count=len(coord._queue),
        )
        state["digital_twin_state"] = dual["digital_twin_state"]
        state["production_state"] = dual["production_state"]
        state["execution_pipeline"] = dual["execution_pipeline"]
    except Exception:
        pass
    return state


@router.post("/command")
async def submit_twin_command(
    req: TwinCommandRequest,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    """Audited Bidirectional Twin Command Endpoint.

    Enforces role gates: START_SYSTEM, STOP_SYSTEM, PAUSE_SYSTEM, RESUME_SYSTEM require ADMIN.
    Manual EMERGENCY_STOP is disallowed per automatic protection policy.
    """
    cmd_id = f"cmd-{uuid.uuid4().hex[:8]}"
    ts = time.time()
    orch = get_orchestrator()
    lifecycle = get_lifecycle_manager()
    role = user.get("role", "operator")

    if req.command_type == "EMERGENCY_STOP":
        raise HTTPException(
            status_code=400,
            detail="Manual Emergency Stop is disabled. Use admin PAUSE_SYSTEM/STOP_SYSTEM or automatic fault protection.",
        )

    if req.command_type in ("START_SYSTEM", "STOP_SYSTEM", "PAUSE_SYSTEM", "RESUME_SYSTEM") and role != "admin":
        raise HTTPException(
            status_code=403,
            detail=f"Command '{req.command_type}' is restricted to administrators.",
        )

    resulting_state: Dict[str, Any] = {}
    if req.command_type == "START_SYSTEM":
        res = await lifecycle.start()
        if not res["ok"]:
            raise HTTPException(status_code=503, detail=res["detail"])
        resulting_state = {"system_state": lifecycle.state.value}

    elif req.command_type == "STOP_SYSTEM":
        await lifecycle.stop()
        resulting_state = {"system_state": lifecycle.state.value}

    elif req.command_type == "PAUSE_SYSTEM":
        res = await lifecycle.pause()
        if not res["ok"]:
            raise HTTPException(status_code=400, detail=res["detail"])
        resulting_state = {"system_state": lifecycle.state.value}

    elif req.command_type == "RESUME_SYSTEM":
        res = await lifecycle.resume()
        if not res["ok"]:
            raise HTTPException(status_code=400, detail=res["detail"])
        resulting_state = {"system_state": lifecycle.state.value}

    elif req.command_type == "RESUME":
        orch.resume()
        resulting_state = {"paused": False}

    elif req.command_type == "PAUSE_LINE":
        target_line = req.target or "line-1"
        try:
            ln = int(target_line.replace("line-", "").replace("L", ""))
            orch.unavailable_lines.add(ln)
            resulting_state = {"line": target_line, "state": "PAUSED"}
        except Exception:
            raise HTTPException(status_code=400, detail=f"Invalid target line '{target_line}'")

    elif req.command_type == "RESUME_LINE":
        target_line = req.target or "line-1"
        try:
            ln = int(target_line.replace("line-", "").replace("L", ""))
            pc = orch.asset_states.get(f"L{ln}_PRODUCT_CONVEYOR")
            br = orch.asset_states.get(f"L{ln}_BOX_BRANCH")
            if (pc and pc.protected_stopped) or (br and br.protected_stopped):
                raise HTTPException(
                    status_code=400,
                    detail=f"Line {ln} has a protected-stopped asset; approve restart via /alarms/assets/.../approve-restart first.",
                )
            orch.unavailable_lines.discard(ln)
            resulting_state = {"line": target_line, "state": "RUNNING"}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=400, detail=f"Invalid target line '{target_line}'")

    else:
        raise HTTPException(status_code=400, detail=f"Unsupported twin command: {req.command_type}")

    audit_entry = {
        "command_id": cmd_id,
        "command_type": req.command_type,
        "target": req.target,
        "user_id": user.get("uid"),
        "role": role,
        "timestamp": ts,
        "status": "ACCEPTED",
        "reason": "Command executed successfully",
        "resulting_state": resulting_state,
    }
    _TWIN_COMMAND_LOG.append(audit_entry)
    return audit_entry


@router.get("/commands")
async def list_twin_commands(
    limit: int = 50,
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> List[dict]:
    return list(reversed(_TWIN_COMMAND_LOG[-limit:]))
