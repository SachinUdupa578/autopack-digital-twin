"""Unit tests for the strict 3-stage sequential Twin-to-Production execution gate."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Dict, List, Tuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.src.agents.coordinator import BatchPlanningCoordinator
from backend.src.agents.plan_contracts import PlanningOrderSpec
from backend.src.api.routes.twin import router as twin_router
from backend.src.db.database import init_db
from backend.src.orchestrator.engine import ProductionOrchestrator
from backend.src.scenarios.engine import LiveScenarioController
from backend.src.security import get_current_user
from backend.src.system.twin_gate import (
    CANDIDATE_RL_AGENT,
    CANDIDATE_RULE_BASED,
    MODEL_DIGITAL_TWIN,
    MODEL_NONE,
    MODEL_PRODUCTION,
    STAGE_AGENT_EVALUATING,
    STAGE_IDLE,
    STAGE_PRODUCTION_EXECUTING,
    STAGE_TWIN_SIMULATING,
    TwinExecutionGate,
)
from backend.src.telemetry.ingestion import TelemetryIngestionService


@pytest.mark.asyncio
async def test_strict_sequential_three_stage_gate_never_runs_simultaneously(tmp_path: Path):
    """Verify IDLE -> TWIN_SIMULATING -> AGENT_EVALUATING -> PRODUCTION_EXECUTING -> IDLE
    and assert Digital Twin and Production NEVER execute the same batch simultaneously.
    """
    db_path = str(tmp_path / "gate_seq.db")
    await init_db(db_path)

    orch = ProductionOrchestrator(db_path=db_path)
    svc = TelemetryIngestionService(seed=17)
    gate = TwinExecutionGate(twin_sim_duration_s=0.35, agent_eval_duration_s=0.25)
    coord = BatchPlanningCoordinator(twin_gate=gate)
    coord.error_log.set_db_path(db_path)
    coord.enable_sequential_twin_gate = True

    orders = [
        PlanningOrderSpec(
            order_id="ORD-GATE-1",
            customer_id="cust-1",
            items={"P1": 4, "P2": 4},
            order_type="rush",
            created_at_us=1_000_000,
            deadline_us=0,
        ),
        PlanningOrderSpec(
            order_id="ORD-GATE-2",
            customer_id="cust-2",
            items={"P3": 5, "P4": 5},
            order_type="standard",
            created_at_us=1_100_000,
            deadline_us=0,
        ),
    ]

    # Initial state must be IDLE
    init_snap = gate.build_dual_payload(svc.twin_state(orchestrator=orch, force=True))
    assert init_snap["execution_pipeline"]["stage"] == STAGE_IDLE
    assert init_snap["execution_pipeline"]["active_model"] == MODEL_NONE
    assert init_snap["digital_twin_state"]["observed_box_count"] == 0
    assert init_snap["production_state"]["observed_box_count"] == 0

    observed_transitions: List[Tuple[str, str]] = []
    observed_candidates: List[Tuple[str | None, int | None, int]] = []
    trial2_start_box_counts: List[int] = []
    stage1_violations: List[str] = []
    stage2_violations: List[str] = []
    stage3_violations: List[str] = []
    saw_twin_motion = False
    saw_rule_trial = False
    saw_rl_trial = False
    saw_eval_metrics = False
    saw_prod_motion = False

    async def _observer_and_driver():
        nonlocal saw_twin_motion, saw_rule_trial, saw_rl_trial, saw_eval_metrics, saw_prod_motion
        while True:
            prod_obs = svc.twin_state(orchestrator=orch, force=True)
            dual = gate.build_dual_payload(prod_obs)
            pipe = dual["execution_pipeline"]
            twin_obs = dual["digital_twin_state"]
            prod_state = dual["production_state"]

            sig = (pipe["stage"], pipe["active_model"])
            if not observed_transitions or observed_transitions[-1] != sig:
                observed_transitions.append(sig)

            if pipe["stage"] == STAGE_TWIN_SIMULATING:
                if pipe["active_model"] != MODEL_DIGITAL_TWIN:
                    stage1_violations.append(f"Expected DIGITAL_TWIN, got {pipe['active_model']}")
                if len(orch.orders) > 0:
                    stage1_violations.append(f"Production received orders early in Stage 1: {list(orch.orders)}")
                if prod_state["observed_box_count"] != 0:
                    stage1_violations.append(f"Production moved boxes in Stage 1: {prod_state['observed_box_count']}")
                if twin_obs["observed_box_count"] > 0 or len(twin_obs["observed_active_balls"]) > 0:
                    saw_twin_motion = True

                cand_sig = (pipe.get("active_candidate"), pipe.get("candidate_index"), pipe.get("candidate_total", 0))
                if not observed_candidates or observed_candidates[-1] != cand_sig:
                    observed_candidates.append(cand_sig)
                if pipe.get("active_candidate") == CANDIDATE_RULE_BASED:
                    saw_rule_trial = True
                elif pipe.get("active_candidate") == CANDIDATE_RL_AGENT:
                    saw_rl_trial = True
                    if pipe.get("candidate_progress_pct", 100) <= 25:
                        trial2_start_box_counts.append(int(twin_obs.get("observed_box_count", 0)))

                runs = pipe.get("candidate_runs") or []
                if len(runs) != 2:
                    stage1_violations.append(f"Expected 2 candidate_runs in Stage 1, got {len(runs)}")

            elif pipe["stage"] == STAGE_AGENT_EVALUATING:
                if pipe["active_model"] != MODEL_NONE:
                    stage2_violations.append(f"Expected NONE in Stage 2, got {pipe['active_model']}")
                if len(orch.orders) > 0:
                    stage2_violations.append(f"Production received orders early in Stage 2: {list(orch.orders)}")
                if twin_obs["observed_box_count"] != 0:
                    stage2_violations.append("Twin kept moving boxes in Stage 2")
                runs = pipe.get("candidate_runs") or []
                if not all(r.get("status") == "COMPLETED" for r in runs):
                    stage2_violations.append(f"Not all candidate_runs COMPLETED in Stage 2: {runs}")
                ev = pipe.get("evaluation")
                if ev and ev.get("selected_agent") in ("RL Agent", "Rule-Based Agent", "rl_agent", "rule_based") and ev.get("rl_score") is not None:
                    saw_eval_metrics = True

            elif pipe["stage"] == STAGE_PRODUCTION_EXECUTING:
                if pipe["active_model"] != MODEL_PRODUCTION:
                    stage3_violations.append(f"Expected PRODUCTION in Stage 3, got {pipe['active_model']}")
                # Crucial: Digital Twin MUST remain strictly idle/standby during Stage 3!
                if twin_obs["observed_box_count"] != 0:
                    stage3_violations.append(f"Digital Twin animated boxes simultaneously in Stage 3: {twin_obs['observed_box_count']}")
                if len(twin_obs["observed_active_balls"]) != 0:
                    stage3_violations.append("Digital Twin animated balls simultaneously in Stage 3")
                for ln in ("1", "2", "3"):
                    if twin_obs["lines"][ln]["conveyor_speed_mm_s"] != 0.0:
                        stage3_violations.append(f"Digital Twin line {ln} belt speed non-zero in Stage 3")

                # Advance Production orchestrator cleanly
                orch.advance(500_000)
                if prod_state["observed_box_count"] > 0 or len(orch.orders) > 0:
                    saw_prod_motion = True

            await asyncio.sleep(0.02)

    observer_task = asyncio.create_task(_observer_and_driver())
    try:
        summary = await asyncio.wait_for(
            coord.process_batch_gated(
                orchestrator=orch,
                batch_id="batch-gated-seq-1",
                orders=orders,
                ingestion_service=svc,
                twin_sim_duration_s=0.60,
                agent_eval_duration_s=0.25,
                wait_for_production_completion=True,
            ),
            timeout=10.0,
        )
        # Allow observer one tick to capture final IDLE transition
        await asyncio.sleep(0.05)
        final_snap = gate.build_dual_payload(svc.twin_state(orchestrator=orch, force=True))
        observed_transitions.append(
            (final_snap["execution_pipeline"]["stage"], final_snap["execution_pipeline"]["active_model"])
        )
    finally:
        observer_task.cancel()
        try:
            await observer_task
        except asyncio.CancelledError:
            pass

    assert summary["status"] == "WINNER_SELECTED"
    assert all(orch.orders[oid].state == "COMPLETED" for oid in ("ORD-GATE-1", "ORD-GATE-2"))

    assert not stage1_violations, f"Stage 1 violations: {stage1_violations}"
    assert not stage2_violations, f"Stage 2 violations: {stage2_violations}"
    assert not stage3_violations, f"Stage 3 violations: {stage3_violations}"
    assert saw_twin_motion, "Digital Twin never animated boxes/balls during Stage 1"
    assert saw_rule_trial, "Digital Twin never ran Trial 1/2 (RULE_BASED)"
    assert saw_rl_trial, "Digital Twin never ran Trial 2/2 (RL_AGENT)"
    assert observed_candidates[:2] == [
        (CANDIDATE_RULE_BASED, 1, 2),
        (CANDIDATE_RL_AGENT, 2, 2),
    ], f"Expected sequential 1/2 RULE_BASED -> 2/2 RL_AGENT, got {observed_candidates}"
    assert saw_eval_metrics, "Main Agent evaluation metadata was not populated in Stage 2"
    assert saw_prod_motion, "Production never executed orders in Stage 3"

    # Verify strict sequential stage progression
    stage_seq = [st for st, _ in observed_transitions]
    assert STAGE_TWIN_SIMULATING in stage_seq
    assert STAGE_AGENT_EVALUATING in stage_seq
    assert STAGE_PRODUCTION_EXECUTING in stage_seq
    idx1 = stage_seq.index(STAGE_TWIN_SIMULATING)
    idx2 = stage_seq.index(STAGE_AGENT_EVALUATING)
    idx3 = stage_seq.index(STAGE_PRODUCTION_EXECUTING)
    assert idx1 < idx2 < idx3
    assert stage_seq[-1] == STAGE_IDLE


def test_twin_state_endpoint_exposes_dual_model_payload_and_scenario_deferral():
    """Verify /twin/state includes digital_twin_state, production_state, execution_pipeline,
    and defer_demand_to_coordinator=True holds scenario demand orders off Production.
    """
    app = FastAPI()
    app.include_router(twin_router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: {"uid": "op-1", "role": "operator"}

    client = TestClient(app)
    resp = client.get("/api/v1/twin/state")
    assert resp.status_code == 200
    body = resp.json()
    assert "digital_twin_state" in body
    assert "production_state" in body
    assert "execution_pipeline" in body
    assert body["execution_pipeline"]["stage"] in (
        STAGE_IDLE,
        STAGE_TWIN_SIMULATING,
        STAGE_AGENT_EVALUATING,
        STAGE_PRODUCTION_EXECUTING,
    )

    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=5)
    ctrl = LiveScenarioController()
    res = ctrl.apply_live_scenario(
        "demand_rush_order_arrival",
        orch,
        svc,
        defer_demand_to_coordinator=True,
    )
    assert res["ok"] is True
    assert len(res.get("deferred_orders", [])) == 1
    assert len(orch.orders) == 0, "Deferred scenario order must NOT dispatch directly to Production"
