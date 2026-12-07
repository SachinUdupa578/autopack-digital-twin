"""Part 4 Acceptance Test Suite — Intelligent 3-Agent Scheduling, Twin Sandbox Arbiter & RL Policy."""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Dict

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.src.agents.coordinator import BatchPlanningCoordinator
from backend.src.agents.error_log import SharedErrorLogService, get_error_log_service
from backend.src.agents.main_agent.agent import MainAgent, evaluate_plan_in_sandbox, score_evaluation_metrics
from backend.src.agents.plan_contracts import (
    AssetTrajectoryPrediction,
    PlanningOrderSpec,
    capture_batch_baseline_snapshot,
    compute_canonical_plan_signature,
)
from backend.src.agents.rl_agent.inference import RLAgent
from backend.src.agents.rl_agent.ppo_scheduler import (
    AutoPackBatchEnv,
    MaskableActorCriticPPO,
    compute_baseline_action_mask,
    get_rl_registry_status,
    rollback_active_model,
    train_candidate_and_maybe_promote,
)
from backend.src.agents.rule_based.agent import RuleBasedAgent
from backend.src.api.routes.agents import router as agents_router
from backend.src.db.database import init_db
from backend.src.orchestrator.engine import ProductionOrchestrator
from backend.src.security import get_current_user


def _make_sample_orders(batch_idx: int = 1) -> list[PlanningOrderSpec]:
    return [
        PlanningOrderSpec(
            order_id=f"ORD-P4-{batch_idx}-A",
            customer_id="cust-alpha",
            items={"P1": 6, "P2": 4, "P3": 5},
            order_type="rush",
            created_at_us=1_000_000,
            deadline_us=0,
        ),
        PlanningOrderSpec(
            order_id=f"ORD-P4-{batch_idx}-B",
            customer_id="cust-beta",
            items={"P2": 5, "P4": 8},
            order_type="standard",
            created_at_us=1_500_000,
            deadline_us=0,
        ),
    ]


def _init_temp_db(tmp_path: Path) -> str:
    db_path = str(tmp_path / "part4_test.db")
    asyncio.run(init_db(db_path))
    return db_path


def test_identical_baseline_and_complete_candidate_plan_specs(tmp_path: Path):
    """Both Rule-Based and RL Agents observe the exact same baseline and emit valid specs."""
    db_path = _init_temp_db(tmp_path)
    orch = ProductionOrchestrator(db_path=db_path)
    err = SharedErrorLogService(db_path=db_path)
    orders = _make_sample_orders(1)

    baseline = capture_batch_baseline_snapshot(
        orchestrator=orch,
        batch_id="batch-p4-1",
        orders=orders,
        window_start_ms=0,
        window_end_ms=60_000,
    )
    rule_agent = RuleBasedAgent()
    rl_agent = RLAgent()

    plan_a = rule_agent.plan_batch(baseline, error_log=err)
    plan_b = rl_agent.plan_batch(baseline, error_log=err)

    for plan in (plan_a, plan_b):
        assert plan.batch_id == "batch-p4-1"
        assert plan.baseline_version == baseline.baseline_version
        assert plan.baseline_tick_us == baseline.snapshot_tick_us
        assert plan.safety_valid is True
        assert len(plan.allocations) == 2
        for alloc in plan.allocations:
            assert alloc.box_id.startswith("BOX-0")
            assert len(alloc.line_sequence) >= 1
            assert len(alloc.route_edges) >= 1
            assert sum(fa.quantity for fa in alloc.feed_assignments) == sum(alloc.items.values())
        assert len(plan.asset_predictions) >= 3
        assert len(plan.plan_signature) == 32


def test_sequential_isolated_sandboxes_never_disturb_live_production(tmp_path: Path):
    """Running Candidate A then Candidate B sequentially never leaks or alters live Production."""
    db_path = _init_temp_db(tmp_path)
    orch = ProductionOrchestrator(db_path=db_path)
    err = SharedErrorLogService(db_path=db_path)
    baseline = capture_batch_baseline_snapshot(orch, "batch-p4-iso", _make_sample_orders(2))

    live_tick_before = orch.sim.sim_tick_us
    live_health_before = {aid: st.health_score for aid, st in orch.asset_states.items()}
    live_hopper_before = len(orch.ledger.available_in_hopper("hopper-L1-P1"))
    live_orders_before = dict(orch.orders)

    rule_plan = RuleBasedAgent().plan_batch(baseline, error_log=err)
    rl_plan = RLAgent().plan_batch(baseline, error_log=err)

    rep_a = evaluate_plan_in_sandbox(orch, baseline, rule_plan)
    rep_b = evaluate_plan_in_sandbox(orch, baseline, rl_plan)

    assert rep_a.is_safe is True and rep_a.predicted_completion_pct == 100.0
    assert rep_b.is_safe is True and rep_b.predicted_completion_pct == 100.0
    assert rep_a.sandbox_steps_executed > 0
    assert rep_b.sandbox_steps_executed > 0

    # Live orchestrator must be bit-for-bit untouched
    assert orch.sim.sim_tick_us == live_tick_before
    assert orch.orders == live_orders_before
    assert len(orch.ledger.available_in_hopper("hopper-L1-P1")) == live_hopper_before
    for aid, st in orch.asset_states.items():
        assert st.health_score == live_health_before[aid]


def test_transparent_scoring_tiebreaker_and_safety_rejection(tmp_path: Path):
    """Verify exact 50/50 composite formula, faster-time tie-breaker, and unsafe rejection."""
    db_path = _init_temp_db(tmp_path)
    orch = ProductionOrchestrator(db_path=db_path)
    baseline = capture_batch_baseline_snapshot(orch, "batch-p4-score", _make_sample_orders(3))

    preds = {
        "L1_PRODUCT_CONVEYOR": AssetTrajectoryPrediction(
            asset_id="L1_PRODUCT_CONVEYOR",
            asset_type="production_conveyor",
            model_version="health-model-v1.0.0",
            expected_run_s=20.0,
            expected_load_ratio=0.6,
            start_health=100.0,
            predicted_end_health=99.97,
            predicted_degradation=0.03,
            peak_temp_c=31.0,
            peak_vibration_mms=0.9,
            peak_current_amps=1.6,
            violates_hard_limit=False,
        )
    }
    sb = score_evaluation_metrics(
        baseline=baseline,
        predicted_completion_pct=100.0,
        predicted_makespan_s=30.0,
        predicted_orders_per_s=2.0 / 30.0,
        asset_predictions=preds,
    )
    expected_final = round(0.5 * sb.order_completion_score + 0.5 * sb.health_preservation_score, 3)
    assert sb.final_score == expected_final
    assert 0.0 <= sb.order_completion_score <= 100.0
    assert 0.0 <= sb.health_preservation_score <= 100.0

    # Fault Line 1 completely and make all lines unavailable -> Main Agent must REFUSE unsafe execution
    for ln in (1, 2, 3):
        orch.asset_states[f"L{ln}_PRODUCT_CONVEYOR"].protected_stopped = True
    bad_baseline = capture_batch_baseline_snapshot(orch, "batch-p4-unsafe", _make_sample_orders(4))
    main_agent = MainAgent(error_log=SharedErrorLogService(db_path=db_path), max_retries=2)
    res = main_agent.evaluate_batch(orch, bad_baseline, RuleBasedAgent(), RLAgent())
    assert res["status"] == "SAFE_DEFER_NO_EXECUTABLE_PLAN"
    assert res["winning_plan"] is None
    assert len(res["attempts"]) == 2


def test_permanent_blocker_persists_across_restart_and_admin_unblock(tmp_path: Path):
    """Rejected canonical signatures persist across restarts, don't blanket-block lines, and require admin unblock."""
    db_path = _init_temp_db(tmp_path)
    orch = ProductionOrchestrator(db_path=db_path)
    err1 = SharedErrorLogService(db_path=db_path)
    baseline = capture_batch_baseline_snapshot(orch, "batch-p4-blk", _make_sample_orders(5))

    main_agent = MainAgent(error_log=err1)
    res = main_agent.evaluate_batch(orch, baseline, RuleBasedAgent(), RLAgent())
    assert res["status"] == "WINNER_SELECTED"

    # If the two agents produced distinct canonical plans, rejected_plan is permanently blocked
    rule_sig = res["rule_plan"].plan_signature
    rl_sig = res["rl_plan"].plan_signature
    win_sig = res["winning_plan"].plan_signature
    rej_sig = res["rejected_plan"].plan_signature

    if rej_sig != win_sig:
        # Simulate restart with fresh service instance pointed at same SQLite file
        err_restarted = SharedErrorLogService(db_path=db_path)
        assert err_restarted.is_plan_blocked(rej_sig) is not None
        assert err_restarted.is_plan_blocked(win_sig) is None

        # Agents on same baseline must NOT resubmit the permanently blocked signature
        alt_rule = RuleBasedAgent().plan_batch(baseline, error_log=err_restarted)
        alt_rl = RLAgent().plan_batch(baseline, error_log=err_restarted)
        assert alt_rule.plan_signature != rej_sig
        assert alt_rl.plan_signature != rej_sig

        # Empty reason rejected
        with pytest.raises(ValueError):
            err_restarted.admin_unblock_plan(rej_sig, "admin-1", "admin", "   ")

        # Admin unblock succeeds and records audit trail
        unblocked = err_restarted.admin_unblock_plan(
            rej_sig,
            admin_uid="admin-root",
            admin_role="admin",
            reason="Line recalibrated and cleared by maintenance",
        )
        assert unblocked["unblocked_by"] == "admin-root"
        assert err_restarted.is_plan_blocked(rej_sig) is None
    else:
        assert rule_sig == rl_sig


def test_ppo_rl_masking_training_validation_gate_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Genuine Masked Actor-Critic PPO trains on Gymnasium env, checks validation, and rolls back cleanly."""
    import backend.src.agents.rl_agent.ppo_scheduler as ppo_mod

    monkeypatch.setattr(ppo_mod, "CHECKPOINT_DIR", tmp_path / "ckpt")
    monkeypatch.setattr(ppo_mod, "ACTIVE_POINTER_PATH", tmp_path / "ckpt" / "active_ppo_model.json")
    monkeypatch.setattr(ppo_mod, "DEFAULT_CHECKPOINT_PATH", tmp_path / "ckpt" / "ppo_batch_v1.json")

    env = AutoPackBatchEnv(seed=7, horizon=4)
    obs, _ = env.reset()
    mask = env.action_masks()
    assert obs.shape == (24,)
    assert mask.shape == (12,) and bool(mask.any())

    # Bootstrap v1 checkpoint
    boot = train_candidate_and_maybe_promote(
        n_episodes=8,
        seed=7,
        candidate_version="ppo-batch-v1.0.0",
        force_bootstrap=True,
    )
    assert boot["promoted"] is True

    # Candidate training with replay experience
    cand = train_candidate_and_maybe_promote(
        n_episodes=8,
        seed=9,
        candidate_version="ppo-batch-v1.0.1",
        replay_experiences=[
            {
                "experience_type": "ACTUAL_PRODUCTION",
                "state_vector": obs.tolist(),
                "action_idx": int(np.argmax(mask)),
                "reward": 0.91,
            },
            {
                "experience_type": "COUNTERFACTUAL_TWIN",
                "state_vector": obs.tolist(),
                "action_idx": int(np.argmax(mask)),
                "reward": 0.85,
            },
        ],
    )
    assert cand["replayed_transitions"] == 2
    assert "candidate_validation" in cand

    # Rollback to v1.0.0 works deterministically
    rb = rollback_active_model("ppo-batch-v1.0.0")
    assert rb["active_version"] == "ppo-batch-v1.0.0"
    assert get_rl_registry_status()["active_version"] == "ppo-batch-v1.0.0"


def test_end_to_end_batch_coordinator_commit_actuals_and_experience_labels(tmp_path: Path):
    """Full coordinator cycle: empty wait, FIFO arbitration, revalidation, execution, and actual outcomes."""
    db_path = _init_temp_db(tmp_path)
    orch = ProductionOrchestrator(db_path=db_path)
    coord = BatchPlanningCoordinator()
    coord.error_log.set_db_path(db_path)

    # 1. Empty batch never invents fake orders
    empty_res = coord.process_batch_sync(orch, "batch-empty", orders=[])
    assert empty_res["status"] == "EMPTY_WAITING"
    assert len(orch.orders) == 0

    # 2. FIFO queue ordering preserved cleanly
    coord.enqueue_frozen_batch("batch-q1", orders=_make_sample_orders(10))
    coord.enqueue_frozen_batch("batch-q2", orders=_make_sample_orders(11))
    assert coord.get_live_status()["queued_batches"] == ["batch-q1", "batch-q2"]
    coord._queue.clear()

    # 3. Real frozen batch arbitration -> live commit -> complete in 1:1 sim -> actual outcome appended!
    orders = _make_sample_orders(20)
    res = coord.process_batch_sync(orch, "batch-e2e-20", orders=orders, window_start_ms=0, window_end_ms=60_000)
    assert res["status"] == "WINNER_SELECTED"
    assert res["commit_info"] is not None
    assert len(orch.orders) == 2

    # Advance live production until completion
    orch.run_until_complete(max_ticks_us=orch.sim.sim_tick_us + 240_000_000)
    assert all(o.state == "COMPLETED" for o in orch.orders.values())
    assert orch.ledger.verify_conservation() is True

    # Decision history must now have actual Production metrics populated!
    history = coord.error_log.list_decision_history(limit=10)
    rec = next(d for d in history if d["batch_id"] == "batch-e2e-20")
    assert rec["actual_makespan_s"] is not None and rec["actual_makespan_s"] > 0.0
    assert rec["actual_completion_pct"] == 100.0
    assert rec["actual_orders_per_s"] > 0.0
    assert rec["actual_health_delta"] is not None

    # Counterfactual Twin experience is logged separately from ACTUAL_PRODUCTION
    twin_exp = coord.error_log.list_rl_experience(experience_type="COUNTERFACTUAL_TWIN", limit=20)
    assert any(e["batch_id"] == "batch-e2e-20" for e in twin_exp)


def test_agents_api_router_overview_and_admin_only_unblock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """FastAPI router exposes 3 agents cleanly and enforces admin-only unblock."""
    db_path = _init_temp_db(tmp_path)
    err = get_error_log_service()
    old_db_path = err.db_path
    err.set_db_path(db_path)

    from types import SimpleNamespace
    dummy_orch = SimpleNamespace(db_path=str(db_path))
    monkeypatch.setattr("backend.src.api.routes.agents.get_orchestrator", lambda: dummy_orch)

    # Seed one active block cleanly
    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT OR REPLACE INTO plan_blocks
           (plan_signature, reason, original_plan_id, batch_id, rejection_category, blocked_at)
           VALUES ('sig_test_block_1', 'Test thermal overload', 'plan-orig-1', 'b-api-1', 'SAFETY_REJECTED', 1000)"""
    )
    conn.commit()
    conn.close()

    app = FastAPI()
    app.include_router(agents_router, prefix="/api/v1")

    role_holder = {"role": "operator", "uid": "op-1"}
    app.dependency_overrides[get_current_user] = lambda: dict(role_holder)
    client = TestClient(app)

    try:
        r_over = client.get("/api/v1/agents/overview")
        assert r_over.status_code == 200
        body = r_over.json()
        agent_names = [a["name"] for a in body["agents"]]
        assert agent_names == ["Rule-Based Agent", "RL Agent", "Main Agent"]

        # Operator CANNOT unblock permanently blocked plan
        r_forbid = client.post(
            "/api/v1/agents/blocks/sig_test_block_1/unblock",
            json={"reason": "operator override attempt"},
        )
        assert r_forbid.status_code == 403

        # Admin CAN unblock with explicit audit reason
        role_holder["role"] = "admin"
        role_holder["uid"] = "admin-uid"
        r_ok = client.post(
            "/api/v1/agents/blocks/sig_test_block_1/unblock",
            json={"reason": "Root maintenance completed cleanly"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["block"]["unblocked_by"] == "admin-uid"
    finally:
        err.set_db_path(old_db_path)
