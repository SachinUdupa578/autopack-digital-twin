"""Production Agents API routes — 3 AI Agents (Rule-Based, RL, Main), Twin Arbitration, Blocker & PPO Training."""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ...agents.coordinator import get_batch_planning_coordinator
from ...agents.error_log import get_error_log_service
from ...agents.rl_agent.inference import RLAgent
from ...agents.rl_agent.ppo_scheduler import (
    get_rl_registry_status,
    rollback_active_model,
    train_candidate_and_maybe_promote,
)
from ...agents.rule_based.agent import (
    AgentObservation,
    LineObservation,
    RuleBasedAgent,
)
from ...orchestrator.instance import get_orchestrator
from ...security import require_roles

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agents", tags=["agents"])

_rule_agent = RuleBasedAgent()
_rl_agent = RLAgent()
_rl_training_in_progress = False
_last_rl_training_result: Optional[Dict[str, Any]] = None


class UnblockPlanRequest(BaseModel):
    reason: str = Field(..., min_length=4, description="Explicit administrator audit justification")


class TriggerRLTrainRequest(BaseModel):
    n_episodes: int = Field(default=32, ge=8, le=200)
    seed: int = Field(default=42)
    include_experience_replay: bool = Field(default=True)


class RollbackRLRequest(BaseModel):
    target_version: str = Field(..., min_length=3)


class EvaluateBatchRequest(BaseModel):
    order_id: str
    product: str
    candidate_batch: int = 40
    is_rush: bool = False


@router.get("/overview")
async def get_agents_overview(
    user: dict = Depends(require_roles("viewer", "evaluator", "operator", "admin")),
) -> dict:
    """Comprehensive live feed of the 3 AI agents, 60s batch intake, FIFO queue, arbitration & blocks."""
    coord = get_batch_planning_coordinator()
    err = get_error_log_service()
    orch = get_orchestrator()
    if orch.db_path and not err.db_path:
        err.set_db_path(orch.db_path)

    live = coord.get_live_status()
    decisions = err.list_decision_history(limit=25)
    blocks = err.list_blocks(include_unblocked=True)
    actual_exp = err.list_rl_experience(experience_type="ACTUAL_PRODUCTION", limit=25)
    twin_exp = err.list_rl_experience(experience_type="COUNTERFACTUAL_TWIN", limit=25)

    return {
        **live,
        "training_in_progress": _rl_training_in_progress,
        "last_training_result": _last_rl_training_result,
        "recent_decisions": decisions,
        "blocks": blocks,
        "rl_experience_summary": {
            "actual_production_count": len(actual_exp),
            "counterfactual_twin_count": len(twin_exp),
            "recent_actual": actual_exp[:10],
            "recent_counterfactual": twin_exp[:10],
        },
    }


@router.get("/status")
async def get_agents_status(
    user: dict = Depends(require_roles("viewer", "evaluator", "operator", "admin")),
) -> dict:
    """Return status summary of all three system AI agents (Rule-Based, RL, Main)."""
    coord = get_batch_planning_coordinator()
    live = coord.get_live_status()
    return {
        "coordinator_state": live["coordinator_state"],
        "running": live["running"],
        "selected_agent": "main_arbiter",
        "available_agents": live["agents"],
    }


@router.get("/history")
async def get_decision_history(
    limit: int = Query(default=50, ge=1, le=200),
    user: dict = Depends(require_roles("viewer", "evaluator", "operator", "admin")),
) -> dict:
    """List Main Agent batch comparisons, scores, and predicted-vs-actual outcomes."""
    err = get_error_log_service()
    decisions = err.list_decision_history(limit=limit)
    return {"count": len(decisions), "decisions": decisions}


@router.get("/blocks")
async def list_plan_blocks(
    include_unblocked: bool = Query(default=True),
    user: dict = Depends(require_roles("viewer", "evaluator", "operator", "admin")),
) -> dict:
    """List permanent canonical plan blockers and audit records."""
    err = get_error_log_service()
    blocks = err.list_blocks(include_unblocked=include_unblocked)
    active_count = sum(1 for b in blocks if b.get("unblocked_at") is None)
    return {
        "total": len(blocks),
        "active_count": active_count,
        "blocks": blocks,
    }


@router.post("/blocks/{plan_signature}/unblock")
async def unblock_plan_signature(
    plan_signature: str,
    req: UnblockPlanRequest,
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Administrator-only explicit unblock of a permanently blocked plan signature."""
    err = get_error_log_service()
    admin_uid = str(user.get("uid") or user.get("email") or "admin")
    admin_role = str(user.get("role") or "admin")
    try:
        updated = err.admin_unblock_plan(
            plan_signature=plan_signature,
            admin_uid=admin_uid,
            admin_role=admin_role,
            reason=req.reason,
        )
        return {"ok": True, "block": updated}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/rl/status")
async def get_rl_status(
    user: dict = Depends(require_roles("viewer", "evaluator", "operator", "admin")),
) -> dict:
    """Return active Masked Actor-Critic PPO batch model metadata & experience breakdown."""
    reg = get_rl_registry_status()
    err = get_error_log_service()
    actual = err.list_rl_experience(experience_type="ACTUAL_PRODUCTION", limit=200)
    twin = err.list_rl_experience(experience_type="COUNTERFACTUAL_TWIN", limit=200)
    return {
        "status": "TRAINING" if _rl_training_in_progress else "TRAINED",
        "checkpoint": reg.get("active_checkpoint"),
        **reg,
        "last_training_result": _last_rl_training_result,
        "experience_counts": {
            "actual_production": len(actual),
            "counterfactual_twin": len(twin),
        },
    }


def _run_ppo_training_job(n_episodes: int, seed: int, include_replay: bool) -> None:
    global _rl_training_in_progress, _last_rl_training_result
    _rl_training_in_progress = True
    try:
        err = get_error_log_service()
        replay = []
        if include_replay:
            replay.extend(err.list_rl_experience(experience_type="ACTUAL_PRODUCTION", limit=40))
            replay.extend(err.list_rl_experience(experience_type="COUNTERFACTUAL_TWIN", limit=40))
        res = train_candidate_and_maybe_promote(
            n_episodes=n_episodes,
            seed=seed,
            replay_experiences=replay or None,
        )
        _last_rl_training_result = res
        if res.get("promoted"):
            coord = get_batch_planning_coordinator()
            coord.rl_agent.reload_batch_policy()
            coord.agent_statuses["RL Agent"]["version"] = res["active_version"]
    except Exception as exc:
        logger.error(f"PPO candidate training job failed: {exc}")
        _last_rl_training_result = {"status": "failed", "error": str(exc)}
    finally:
        _rl_training_in_progress = False


@router.post("/rl/train")
async def trigger_rl_train(
    background_tasks: BackgroundTasks,
    req: Optional[TriggerRLTrainRequest] = None,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    """Train a candidate Masked PPO batch policy safely in background & gate promotion."""
    global _rl_training_in_progress
    if _rl_training_in_progress:
        return {"status": "already_training"}
    cfg = req or TriggerRLTrainRequest()
    background_tasks.add_task(
        _run_ppo_training_job,
        cfg.n_episodes,
        cfg.seed,
        cfg.include_experience_replay,
    )
    return {
        "status": "training_started",
        "algorithm": "Masked Actor-Critic PPO (NumPy + Gymnasium)",
        "n_episodes": cfg.n_episodes,
        "include_experience_replay": cfg.include_experience_replay,
    }


@router.post("/rl/rollback")
async def rollback_rl_policy(
    req: RollbackRLRequest,
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Administrator rollback to an earlier validated PPO checkpoint."""
    try:
        res = rollback_active_model(req.target_version)
        coord = get_batch_planning_coordinator()
        coord.rl_agent.reload_batch_policy()
        coord.agent_statuses["RL Agent"]["version"] = res["active_version"]
        return {"ok": True, **res}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/rl/experience")
async def get_rl_experience(
    experience_type: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    user: dict = Depends(require_roles("viewer", "evaluator", "operator", "admin")),
) -> dict:
    """Return RL experience records distinctly labeled ACTUAL_PRODUCTION vs COUNTERFACTUAL_TWIN."""
    err = get_error_log_service()
    items = err.list_rl_experience(experience_type=experience_type, limit=limit)
    return {"count": len(items), "items": items}


@router.post("/evaluate")
async def evaluate_allocation(
    req: EvaluateBatchRequest,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    """Live single-order diagnostic inspection against current orchestrator line telemetry."""
    orch = get_orchestrator()
    line_obs = orch._build_line_observations()
    unavail = orch._get_unavailable_lines()
    mask = {ln: (ln not in unavail and not orch.thermal_states[ln].tripped) for ln in (1, 2, 3)}
    obs = AgentObservation(
        order_id=req.order_id,
        product=req.product,
        candidate_batch=req.candidate_batch,
        reservation_count=req.candidate_batch,
        deadline_remaining_us=3_600_000_000,
        is_rush=req.is_rush,
        line_observations=line_obs,
        eligibility_mask=mask,
        observation_tick_us=orch.sim.sim_tick_us,
    )
    rule_dec = _rule_agent.decide(obs, tick_us=orch.sim.sim_tick_us)
    rl_dec = _rl_agent.decide(obs, tick_us=orch.sim.sim_tick_us)
    return {
        "agent": orch.active_agent_type,
        "rule_based_decision": {
            "action": rule_dec.action.value,
            "selected_line": rule_dec.selected_line,
            "scores": rule_dec.scores,
            "explanation": rule_dec.explanation,
        },
        "rl_agent_decision": {
            "action": rl_dec.action.value,
            "selected_line": rl_dec.selected_line,
            "scores": rl_dec.scores,
            "explanation": rl_dec.explanation,
        },
        "action": rule_dec.action.value,
        "selected_line": rule_dec.selected_line,
        "scores": rule_dec.scores,
        "explanation": rule_dec.explanation,
    }
