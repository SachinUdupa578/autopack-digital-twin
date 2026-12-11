"""Regression tests for scenario safety classification, faulted-line masking, and multi-line routing."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import List

import pytest

from backend.src.agents.coordinator import BatchPlanningCoordinator
from backend.src.agents.error_log import SharedErrorLogService
from backend.src.agents.main_agent.agent import MainAgent, evaluate_plan_in_sandbox
from backend.src.agents.plan_builder import assemble_candidate_plan, is_line_unavailable_in_baseline
from backend.src.agents.plan_contracts import PlanningOrderSpec, capture_batch_baseline_snapshot
from backend.src.agents.rl_agent.inference import RLAgent
from backend.src.agents.rl_agent.ppo_scheduler import (
    compute_baseline_action_mask,
    extract_batch_state_vector,
)
from backend.src.agents.rule_based.agent import RuleBasedAgent
from backend.src.db.database import init_db
from backend.src.orchestrator.engine import ProductionOrchestrator
from backend.src.scenarios.engine import LiveScenarioController
from backend.src.system.twin_gate import (
    CANDIDATE_RL_AGENT,
    CANDIDATE_RULE_BASED,
    STAGE_AGENT_EVALUATING,
    STAGE_IDLE,
    STAGE_PRODUCTION_EXECUTING,
    STAGE_TWIN_SIMULATING,
    TwinExecutionGate,
)
from backend.src.telemetry.ingestion import TelemetryIngestionService


def _make_orders(n: int = 4) -> List[PlanningOrderSpec]:
    return [
        PlanningOrderSpec(
            order_id=f"ORD-SCEN-{i}",
            customer_id=f"cust-{i}",
            items={"P1": 6, "P2": 6, "P3": 4, "P4": 4},
            order_type="rush" if i == 0 else "standard",
            created_at_us=1_000_000 + i * 1000,
            deadline_us=0,
        )
        for i in range(n)
    ]


@pytest.mark.parametrize(
    "scenario_id,target_asset,faulted_line",
    [
        ("machine_rapid_overheating", "L1_PRODUCT_CONVEYOR", 1),
        ("machine_high_vibration", "L2_PRODUCT_CONVEYOR", 2),
        ("conveyor_belt_jam", "L2_PRODUCT_CONVEYOR", 2),
        ("branch_obstruction", "L2_BOX_BRANCH", 2),
        ("machine_motor_unavailable", "L2_PRODUCT_CONVEYOR", 2),
        ("conveyor_unexpected_stop", "L2_PRODUCT_CONVEYOR", 2),
        ("scheduling_line_unavailable", "L2_PRODUCT_CONVEYOR", 2),
    ],
)
def test_critical_line_scenarios_mark_healthy_bypass_safe_and_use_both_healthy_lines(
    scenario_id: str,
    target_asset: str,
    faulted_line: int,
):
    """Pre-existing critical/latched faults on an avoided line must NOT mark bypass plans UNSAFE,
    and both Rule-Based and RL Agent must distribute 2+ orders across BOTH remaining healthy lines.
    """
    healthy_lines = {1, 2, 3} - {faulted_line}
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=11)
    ctrl = LiveScenarioController()

    ctrl.apply_live_scenario(scenario_id, orch, svc, target_asset_id=target_asset)
    assert faulted_line in orch._get_unavailable_lines()

    for n_orders in (2, 4):
        orders = _make_orders(n_orders)
        baseline = capture_batch_baseline_snapshot(
            orch,
            f"batch-{scenario_id}-{n_orders}",
            orders,
            ingestion_service=svc,
        )
        assert faulted_line in baseline.unavailable_lines
        assert is_line_unavailable_in_baseline(baseline, faulted_line) is True

        # RL observation & action masking must mask out faulted line and keep healthy lines enabled
        obs_vec = extract_batch_state_vector(baseline)
        assert obs_vec[15 + (faulted_line - 1)] == 0.0
        for h_ln in healthy_lines:
            assert obs_vec[15 + (h_ln - 1)] == 1.0

        mask = compute_baseline_action_mask(baseline)
        assert not mask[(faulted_line - 1) * 4 : faulted_line * 4].any()
        for h_ln in healthy_lines:
            assert mask[(h_ln - 1) * 4 : h_ln * 4].all()

        # MainAgent evaluation must mark BOTH Rule-Based and RL Agent plans SAFE and select a winner
        ma = MainAgent(error_log=SharedErrorLogService())
        ev = ma.evaluate_batch(orch, baseline, RuleBasedAgent(), RLAgent())
        assert ev["status"] == "WINNER_SELECTED", f"{scenario_id} deferred: {ev['decision_reason']}"
        assert ev["rule_report"].is_safe is True, f"{scenario_id} Rule unsafe: {ev['rule_report'].safety_violations}"
        assert ev["rl_report"].is_safe is True, f"{scenario_id} RL unsafe: {ev['rl_report'].safety_violations}"
        assert target_asset not in ev["rule_report"].asset_predictions
        assert target_asset not in ev["rl_report"].asset_predictions

        rb_used = {ln for al in ev["rule_plan"].allocations for ln in al.line_sequence}
        rl_used = {ln for al in ev["rl_plan"].allocations for ln in al.line_sequence}
        assert faulted_line not in rb_used
        assert faulted_line not in rl_used
        assert rb_used == healthy_lines, f"{scenario_id} ({n_orders} orders) Rule used {rb_used}, expected {healthy_lines}"
        assert rl_used == healthy_lines, f"{scenario_id} ({n_orders} orders) RL used {rl_used}, expected {healthy_lines}"


def test_latched_critical_or_critical_fault_state_masks_line_consistently():
    """Lines with latched_critical_metrics or CRITICAL fault_state are masked even before protected_stopped."""
    orch = ProductionOrchestrator()
    orch.asset_states["L3_PRODUCT_CONVEYOR"].latched_critical_metrics["temperature_c"] = 98.0
    orch.asset_states["L1_BOX_BRANCH"].fault_state = "CRITICAL"

    unavail = orch._get_unavailable_lines()
    assert 3 in unavail
    assert 1 in unavail
    assert 2 not in unavail

    orders = _make_orders(2)
    baseline = capture_batch_baseline_snapshot(orch, "batch-latch-only", orders)
    assert baseline.unavailable_lines == [1, 3]
    assert is_line_unavailable_in_baseline(baseline, 1) is True
    assert is_line_unavailable_in_baseline(baseline, 2) is False
    assert is_line_unavailable_in_baseline(baseline, 3) is True


def test_two_orders_use_both_healthy_lines_even_when_one_healthy_line_is_warmer():
    """With 1 line faulted and 2 remaining healthy lines (one warmer/worn), 2 orders still use both healthy lines."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=5)
    ctrl = LiveScenarioController()
    ctrl.apply_live_scenario("machine_rapid_overheating", orch, svc, target_asset_id="L1_PRODUCT_CONVEYOR")

    # Degrade/warm Line 3 without faulting it
    orch.asset_states["L3_PRODUCT_CONVEYOR"].health_score = 55.0
    orch.asset_states["L3_PRODUCT_CONVEYOR"].temperature_c = 70.0
    orch.thermal_states[3].t_motor_mdeg = 70_000

    baseline = capture_batch_baseline_snapshot(orch, "batch-warm-h", _make_orders(2), ingestion_service=svc)
    rb_plan = RuleBasedAgent().plan_batch(baseline)
    rl_plan = RLAgent().plan_batch(baseline)

    rb_used = {ln for al in rb_plan.allocations for ln in al.line_sequence}
    rl_used = {ln for al in rl_plan.allocations for ln in al.line_sequence}
    assert rb_used == {2, 3}
    assert rl_used == {2, 3}


def test_routing_onto_faulted_line_or_main_conveyor_jam_is_classified_unsafe():
    """Plans routing onto a faulted line, causing a new fault, or hitting MAIN_BOX_CONVEYOR jam must be UNSAFE."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=9)
    ctrl = LiveScenarioController()
    ctrl.apply_live_scenario("machine_rapid_overheating", orch, svc, target_asset_id="L1_PRODUCT_CONVEYOR")

    orders = _make_orders(2)
    baseline = capture_batch_baseline_snapshot(orch, "batch-bad-route", orders, ingestion_service=svc)

    # Adversarial plan explicitly forcing Line 1 (which is faulted)
    bad_choices = {
        o.order_id: [(1, sku, qty) for sku, qty in o.items.items()]
        for o in orders
    }
    bad_plan = assemble_candidate_plan(
        baseline=baseline,
        agent_type="Rule-Based Agent",
        agent_version="test",
        order_feed_choices=bad_choices,
        dispense_rate_balls_per_s=10.0,
        line_speeds_mm_s={1: 50.0, 2: 50.0, 3: 50.0},
        main_speed_mm_s=60.0,
        reasoning="forced faulted line test",
    )
    rep = evaluate_plan_in_sandbox(orch, baseline, bad_plan)
    assert rep.is_safe is False

    # Hard jam on MAIN_BOX_CONVEYOR must classify both plans UNSAFE and defer execution
    orch_main = ProductionOrchestrator()
    svc_main = TelemetryIngestionService(seed=10)
    ctrl_main = LiveScenarioController()
    ctrl_main.apply_live_scenario("conveyor_belt_jam", orch_main, svc_main, target_asset_id="MAIN_BOX_CONVEYOR")
    base_main = capture_batch_baseline_snapshot(orch_main, "batch-main-jam", orders, ingestion_service=svc_main)
    ev_main = MainAgent(error_log=SharedErrorLogService()).evaluate_batch(
        orch_main, base_main, RuleBasedAgent(), RLAgent()
    )
    assert ev_main["status"] == "SAFE_DEFER_NO_EXECUTABLE_PLAN"
    assert ev_main["winning_plan"] is None
    assert ev_main["rule_report"].is_safe is False
    assert ev_main["rl_report"].is_safe is False


def test_new_fault_induced_on_used_healthy_line_during_sandbox_is_marked_unsafe():
    """If a plan pushes a previously healthy used line past its safety envelope, it must be marked UNSAFE."""
    orch = ProductionOrchestrator()
    # Set Line 2 conveyor just below thermal trip with low cooling & high ambient/drag so running it trips in sandbox
    pc2 = orch.asset_states["L2_PRODUCT_CONVEYOR"]
    pc2.ambient_temp_c = 70.0
    pc2.temperature_c = 94.5
    pc2.cooling_factor = 0.20
    pc2.mechanical_resistance = 2.2

    orders = [
        PlanningOrderSpec(
            order_id="ORD-NEW-TRIP",
            customer_id="c-trip",
            items={"P1": 20, "P2": 20, "P3": 20, "P4": 20},
            order_type="rush",
            created_at_us=1000,
        )
    ]
    baseline = capture_batch_baseline_snapshot(orch, "batch-new-trip", orders)
    plan = assemble_candidate_plan(
        baseline=baseline,
        agent_type="Rule-Based Agent",
        agent_version="test",
        order_feed_choices={"ORD-NEW-TRIP": [(2, "P1", 20), (2, "P2", 20), (2, "P3", 20), (2, "P4", 20)]},
        dispense_rate_balls_per_s=10.0,
        line_speeds_mm_s={1: 50.0, 2: 50.0, 3: 50.0},
        main_speed_mm_s=60.0,
        reasoning="push warm L2",
    )
    rep = evaluate_plan_in_sandbox(orch, baseline, plan)
    assert rep.is_safe is False


@pytest.mark.parametrize("scenario_id", ["demand_spike", "demand_multiple_simultaneous", "queue_congestion"])
def test_demand_scenarios_defer_full_batch_and_distribute_across_all_3_healthy_lines(scenario_id: str):
    """Multi-order demand scenarios defer as one batch (no 1-order fragmentation) and use all 3 lines."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=13)
    ctrl = LiveScenarioController()

    res = ctrl.apply_live_scenario(scenario_id, orch, svc, defer_demand_to_coordinator=True)
    orders = res["deferred_orders"]
    assert len(orders) >= 4
    assert len(orch.orders) == 0

    baseline = capture_batch_baseline_snapshot(orch, f"batch-{scenario_id}", orders, ingestion_service=svc)
    ev = MainAgent(error_log=SharedErrorLogService()).evaluate_batch(
        orch, baseline, RuleBasedAgent(), RLAgent()
    )
    assert ev["status"] == "WINNER_SELECTED"
    assert ev["rule_report"].is_safe is True
    assert ev["rl_report"].is_safe is True

    rb_lines = {ln for al in ev["rule_plan"].allocations for ln in al.line_sequence}
    rl_lines = {ln for al in ev["rl_plan"].allocations for ln in al.line_sequence}
    assert rb_lines == {1, 2, 3}
    assert rl_lines == {1, 2, 3}


def test_scheduling_feed_unavailable_executes_without_branch_deadlock():
    """Multi-line orders when L1_P3_FEED is unavailable must complete cleanly without junction deadlock."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=21)
    ctrl = LiveScenarioController()
    ctrl.apply_live_scenario("scheduling_feed_unavailable", orch, svc, target_asset_id="L1_P3_FEED")

    orders = _make_orders(4)
    baseline = capture_batch_baseline_snapshot(orch, "batch-feed-unavail", orders, ingestion_service=svc)
    ev = MainAgent(error_log=SharedErrorLogService()).evaluate_batch(
        orch, baseline, RuleBasedAgent(), RLAgent()
    )
    assert ev["status"] == "WINNER_SELECTED"
    assert ev["rule_report"].is_safe is True
    assert ev["rl_report"].is_safe is True
    assert ev["rule_report"].predicted_completion_pct == 100.0
    assert ev["rl_report"].predicted_completion_pct == 100.0


@pytest.mark.asyncio
async def test_sequential_twin_gate_executes_on_production_under_critical_line_scenario(tmp_path: Path):
    """Under active critical scenario on Line 1, sequential 2-trial Twin gate evaluates safely
    and executes the batch on Production using both healthy Lines 2 and 3.
    """
    db_path = str(tmp_path / "gate_scen_l1.db")
    await init_db(db_path)

    orch = ProductionOrchestrator(db_path=db_path)
    svc = TelemetryIngestionService(seed=31)
    ctrl = LiveScenarioController()
    ctrl.apply_live_scenario("machine_rapid_overheating", orch, svc, target_asset_id="L1_PRODUCT_CONVEYOR")

    gate = TwinExecutionGate(twin_sim_duration_s=0.30, agent_eval_duration_s=0.15)
    coord = BatchPlanningCoordinator(twin_gate=gate)
    coord.error_log.set_db_path(db_path)
    coord.enable_sequential_twin_gate = True

    stages_seen: list[str] = []
    candidates_seen: list[str] = []

    async def _driver():
        while True:
            dual = gate.build_dual_payload(svc.twin_state(orchestrator=orch, force=True))
            pipe = dual["execution_pipeline"]
            st = pipe["stage"]
            if not stages_seen or stages_seen[-1] != st:
                stages_seen.append(st)
            cand = pipe.get("active_candidate")
            if cand and (not candidates_seen or candidates_seen[-1] != cand):
                candidates_seen.append(cand)
            if st == STAGE_PRODUCTION_EXECUTING:
                orch.advance(500_000)
            await asyncio.sleep(0.02)

    drv = asyncio.create_task(_driver())
    try:
        summary = await asyncio.wait_for(
            coord.process_batch_gated(
                orchestrator=orch,
                batch_id="batch-gated-l1-crit",
                orders=_make_orders(2),
                ingestion_service=svc,
                twin_sim_duration_s=0.30,
                agent_eval_duration_s=0.15,
                wait_for_production_completion=True,
            ),
            timeout=15.0,
        )
        await asyncio.sleep(0.05)
        stages_seen.append(gate.get_pipeline_snapshot()["stage"])
    finally:
        drv.cancel()
        try:
            await drv
        except asyncio.CancelledError:
            pass

    assert summary["status"] == "WINNER_SELECTED"
    assert summary["rule_report"]["is_safe"] is True
    assert summary["rl_report"]["is_safe"] is True
    assert candidates_seen == [CANDIDATE_RULE_BASED, CANDIDATE_RL_AGENT]
    assert STAGE_TWIN_SIMULATING in stages_seen
    assert STAGE_AGENT_EVALUATING in stages_seen
    assert STAGE_PRODUCTION_EXECUTING in stages_seen
    assert stages_seen[-1] == STAGE_IDLE

    # Production executed across both healthy lines 2 and 3 while Line 1 stayed latched/stopped
    used = {ln for o in orch.orders.values() for b in o.batches for ln in b.lines_sequence}
    assert used == {2, 3}
    assert all(o.state == "COMPLETED" for o in orch.orders.values())
    assert orch.asset_states["L1_PRODUCT_CONVEYOR"].protected_stopped is True
    assert "temperature_c" in orch.asset_states["L1_PRODUCT_CONVEYOR"].latched_critical_metrics
