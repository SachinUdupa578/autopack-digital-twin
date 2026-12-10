"""Regression tests for AutoPack Digital Twin bug fixes (#1–#7)."""
from __future__ import annotations

import pytest

from backend.src.agents.plan_contracts import PlanningOrderSpec, capture_batch_baseline_snapshot
from backend.src.agents.rl_agent.inference import RLAgent
from backend.src.agents.rl_agent.ppo_scheduler import compute_baseline_action_mask
from backend.src.agents.rule_based.agent import RuleBasedAgent
from backend.src.alarms.service import AlarmService
from backend.src.assets.registry import CANONICAL_ASSET_IDS, get_asset_registry
from backend.src.orchestrator.engine import ProductionOrchestrator
from backend.src.scenarios.engine import SCENARIO_CATALOG, LiveScenarioController, WhatIfEngine
from backend.src.telemetry.ingestion import TelemetryIngestionService


def test_bug1_initial_hopper_state_exposed_in_sim_and_twin():
    """Bug #1: Initial stocked hoppers (294 balls each) are exposed for immediate rendering."""
    orch = ProductionOrchestrator()
    sim_state = orch.get_simulation_state()
    assert "hoppers" in sim_state
    assert len(sim_state["hoppers"]) == 12
    assert all(h["available_balls"] == 294 for h in sim_state["hoppers"])

    svc = TelemetryIngestionService()
    twin = svc.twin_state(orchestrator=orch, force=True)
    for ln in (1, 2, 3):
        for pos in (1, 2, 3, 4):
            aid = f"L{ln}_P{pos}_FEED"
            assert twin["assets"][aid]["hopper_level"] == 294
            assert twin["assets"][aid]["hopper_capacity"] == 294


def test_bug2_conveyor_ball_movement_hopper_to_box_monotonic():
    """Bug #2: Balls on conveyor move strictly from hopper (-60..60) toward box (+89.6), never reversed."""
    orch = ProductionOrchestrator()
    box = orch.boxes["BOX-01"]
    ball = orch.ledger.available_in_hopper("hopper-L1-P1")[0]
    ball.state = ball.state.RESERVED
    orch.ledger.dispatch_ball_to_transfer(
        ball_id=ball.ball_id,
        box_id=box.box_id,
        line=1,
        position=1,
        tick_us=0,
        transit_duration_us=3_000_000,
    )

    xs = []
    ys = []
    for t_us in range(0, 3_000_001, 200_000):
        vis = orch.ledger.get_active_balls_for_visualization(t_us)
        assert len(vis) == 1
        xs.append(vis[0]["x_mm"])
        ys.append(vis[0]["y_mm"])

    # X must stay non-decreasing from hopper (-60) to discharge (80.956) to box (89.6)
    assert xs[0] == -60.0
    assert xs[-1] == 89.6
    assert all(xs[i] <= xs[i + 1] for i in range(len(xs) - 1)), f"Reversed X motion detected: {xs}"
    # Y must drop from hopper (40.0) onto belt (1.5) and down into box (-29.0)
    assert ys[0] == 40.0
    assert ys[-1] == -29.0


@pytest.mark.parametrize("fault_line", [1, 2, 3])
def test_bug4_single_faulted_line_routes_across_both_healthy_lines(fault_line: int):
    """Bug #4: When 1 of 3 lines is faulted, both RL Agent and Rule-Based Agent utilize BOTH remaining healthy lines."""
    healthy_lines = {1, 2, 3} - {fault_line}
    orch = ProductionOrchestrator()
    orch.asset_states[f"L{fault_line}_PRODUCT_CONVEYOR"].protected_stopped = True
    orch.asset_states[f"L{fault_line}_PRODUCT_CONVEYOR"].fault_state = "PROTECTED_STOP"
    orch.unavailable_lines.add(fault_line)

    orders = [
        PlanningOrderSpec(
            order_id=f"ORD-BL-{fault_line}-{i}",
            customer_id="cust-test",
            items={"P1": 10, "P2": 10},
            order_type="standard",
            created_at_us=i * 100_000,
            deadline_us=0,
        )
        for i in range(4)
    ]
    baseline = capture_batch_baseline_snapshot(orch, f"batch-fault-{fault_line}", orders)

    # 1. Action mask must disable ONLY the faulted line and keep both healthy lines valid
    mask = compute_baseline_action_mask(baseline)
    for ln in (1, 2, 3):
        ln_slice = mask[(ln - 1) * 4 : ln * 4]
        if ln == fault_line:
            assert not ln_slice.any()
        else:
            assert ln_slice.all()

    # 2. RL Agent batch planner must distribute across BOTH healthy lines (2 of 2)
    rl_plan = RLAgent().plan_batch(baseline)
    rl_used = {ln for alloc in rl_plan.allocations for ln in alloc.line_sequence}
    assert fault_line not in rl_used
    assert rl_used == healthy_lines, f"RL Agent starved a healthy line: used={rl_used}, expected={healthy_lines}"

    # 3. Rule-Based Agent batch planner must distribute across BOTH healthy lines (2 of 2)
    rb_plan = RuleBasedAgent().plan_batch(baseline)
    rb_used = {ln for alloc in rb_plan.allocations for ln in alloc.line_sequence}
    assert fault_line not in rb_used
    assert rb_used == healthy_lines, f"Rule-Based Agent starved a healthy line: used={rb_used}, expected={healthy_lines}"


def test_bug4_direct_orchestrator_rl_dispatch_and_shadow_use_both_healthy_lines():
    """Bug #4: Direct ProductionOrchestrator dispatch with RL Agent & shadow simulation use both healthy lines."""
    orch = ProductionOrchestrator()
    orch.active_agent_type = "rl_agent"
    orch.asset_states["L2_PRODUCT_CONVEYOR"].protected_stopped = True
    orch.unavailable_lines.add(2)

    for i in range(4):
        orch.submit_order(f"ord-direct-{i}", "cust-1", {"P1": 5, "P2": 5})

    orch.run_until_complete(max_ticks_us=90_000_000)
    used_lines = {
        ln
        for ord_obj in orch.orders.values()
        for b in ord_obj.batches
        for ln in b.lines_sequence
    }
    assert 2 not in used_lines
    assert used_lines == {1, 3}, f"Direct RL dispatch only used {used_lines}"

    # Shadow simulation with RL Agent under line2_failure
    res = WhatIfEngine().run_isolated_shadow(preset_id="line2_failure", agent_id="rl_agent", order_count=6)
    util = res["line_utilization"]
    assert util["Line 2"] == 0.0
    assert util["Line 1"] > 0.0 and util["Line 3"] > 0.0


def test_bug5_conveyor_speed_strictly_zero_when_idle_and_after_completion():
    """Bug #5: Conveyor speed telemetry must be 0 when idle, >0 during active transport, and 0 once finished."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=7)

    # 1. Idle startup state -> 0 speed across all conveyors
    orch.advance(1_000_000)
    svc.refresh(orchestrator=orch, force=True)
    snap_idle = svc.snapshot()
    for cid in ("L1_PRODUCT_CONVEYOR", "L2_PRODUCT_CONVEYOR", "L3_PRODUCT_CONVEYOR", "MAIN_BOX_CONVEYOR", "L1_BOX_BRANCH"):
        assert snap_idle["assets"][cid]["signals"]["conveyor_speed"]["value"] == 0.0

    # 2. Submit order and advance until box is actively moving/filling -> positive conveyor speed
    orch.submit_order("ord-spd-1", "cust-spd", {"P1": 6})
    saw_main_pos = False
    saw_line_pos = False
    for _ in range(40):
        orch.advance(250_000)
        svc.refresh(orchestrator=orch, force=True)
        snap_run = svc.snapshot()
        if snap_run["assets"]["MAIN_BOX_CONVEYOR"]["signals"]["conveyor_speed"]["value"] > 0.0:
            saw_main_pos = True
        if any(
            snap_run["assets"][f"L{ln}_PRODUCT_CONVEYOR"]["signals"]["conveyor_speed"]["value"] > 0.0
            for ln in (1, 2, 3)
        ):
            saw_line_pos = True
        if orch.orders["ord-spd-1"].state == "COMPLETED":
            break

    assert saw_main_pos is True
    assert saw_line_pos is True

    # 3. Run to completion + idle ticks -> speed must return cleanly to 0.0
    orch.run_until_complete(max_ticks_us=90_000_000)
    orch.advance(500_000)
    svc.refresh(orchestrator=orch, force=True)
    snap_after = svc.snapshot()
    for cid in ("L1_PRODUCT_CONVEYOR", "L2_PRODUCT_CONVEYOR", "L3_PRODUCT_CONVEYOR", "MAIN_BOX_CONVEYOR"):
        assert snap_after["assets"][cid]["signals"]["conveyor_speed"]["value"] == 0.0


def test_bug3_bug6_bug7_all_whatif_scenarios_end_to_end_audit():
    """Bugs #3, #6, #7: Every predefined scenario works end-to-end, matches severity, highlights twin, and restores cleanly."""
    # Verify CAD registry maps all non-housing functional meshes (including duplicate storage & outer branch rollers)
    reg = get_asset_registry()
    mapped_cids = {cid for defn in reg.values() for cid in defn.cad_component_ids}
    assert "storage-50" in mapped_cids
    assert "roller-for-belt-142" in mapped_cids

    # Expected visual & alarm behavior for every non-recovery scenario in catalog
    expected_red_conditions = {"PROTECTED_STOP", "TRIPPED", "UNAVAILABLE", "CRITICAL"}
    expected_warn_conditions = {"WARNING", "DEGRADED", "ERROR", "STALE", "SENSOR_LOST", "UNCERTAIN"}

    for scen_id, defn in SCENARIO_CATALOG.items():
        if defn.category == "recovery":
            continue

        orch = ProductionOrchestrator()
        svc = TelemetryIngestionService(seed=11)
        ctrl = LiveScenarioController()
        alarms = AlarmService()

        res = ctrl.apply_live_scenario(scen_id, orch, svc)
        assert res["ok"] is True
        alarms.check_conditions(orch, ingestion_service=svc)

        # Advance 0.5s so delayed/stalled physics settle if needed
        orch.advance(500_000)
        twin = svc.twin_state(orchestrator=orch, force=True)
        alarms.check_conditions(orch, ingestion_service=svc)
        target = defn.default_target_asset
        target_cond = twin["assets"][target]["condition"]
        active_alarms = alarms.list_alarms(state="ACTIVE")

        if defn.severity == "CRITICAL":
            assert target_cond in expected_red_conditions, (
                f"CRITICAL scenario '{scen_id}' did not turn '{target}' red; got condition={target_cond}"
            )
            crit_alarms = [a for a in active_alarms if a["severity"] == "CRITICAL" and a["beep_audio_required"]]
            assert len(crit_alarms) >= 1, (
                f"CRITICAL scenario '{scen_id}' did not raise a CRITICAL audio alarm; alarms={active_alarms}"
            )
        elif scen_id in ("demand_rush_order_arrival", "demand_multiple_simultaneous"):
            assert len(orch.orders) >= defn.parameters["order_count"]
        elif scen_id == "sensor_noisy_measurement":
            ch_t = svc._channels[(target, "temperature_c")]
            assert ch_t.fault is not None and ch_t.fault.noise_multiplier == 4.0
        elif defn.severity in ("WARNING", "ERROR"):
            assert target_cond in expected_warn_conditions, (
                f"{defn.severity} scenario '{scen_id}' did not apply warning highlight on '{target}'; got {target_cond}"
            )

        if scen_id == "queue_congestion":
            assert len(orch.orders) == 4, "queue_congestion must inject 4 synthetic orders"
            assert orch.main_conveyor_speed_mm_s < 50.0

        # Restore scenario -> healthy twin condition & cleared alarms
        ctrl.restore_live_scenario(orch, svc)
        alarms.check_conditions(orch, ingestion_service=svc)
        twin_restored = svc.twin_state(orchestrator=orch, force=True)
        assert twin_restored["assets"][target]["condition"] == "HEALTHY", (
            f"Scenario '{scen_id}' failed to restore '{target}' to HEALTHY; got {twin_restored['assets'][target]['condition']}"
        )
        assert alarms.active_count == 0, (
            f"Scenario '{scen_id}' left un-cleared active alarms after restore: {alarms.list_alarms(state='ACTIVE')}"
        )


def test_bug7_recovery_clears_unavailable_lines():
    """Bug #7: Recovery scenarios clear unavailable_lines when line is not protected_stopped."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService()
    ctrl = LiveScenarioController()

    ctrl.apply_live_scenario("scheduling_line_unavailable", orch, svc, target_asset_id="L2_PRODUCT_CONVEYOR")
    assert 2 in orch.unavailable_lines

    ctrl.apply_live_scenario("recovery_machine_restored_pending_approval", orch, svc, target_asset_id="L2_PRODUCT_CONVEYOR")
    assert 2 not in orch.unavailable_lines
    assert orch.asset_states["L2_PRODUCT_CONVEYOR"].fault_state == "NORMAL"


@pytest.mark.asyncio
async def test_live_orders_snapshot_and_simulation_pacing(tmp_path, monkeypatch):
    """Verify normal 1:1 live simulation pacing (1.0) and dynamic waiting/in-progress/completed counts."""
    import aiosqlite
    from backend.src.system.lifecycle import LIVE_SIM_PACING_SCALE
    from backend.src.db.database import init_db
    from backend.src.api.routes.orders import get_live_orders_snapshot
    from backend.src.config.settings import get_settings

    assert LIVE_SIM_PACING_SCALE == 1.0

    db_path = str(tmp_path / "orders_live_test.db")
    await init_db(db_path)
    monkeypatch.setattr(get_settings(), "db_path", db_path)

    # Seed one ACCEPTED order in SQLite waiting for batch freeze
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute(
            """
            INSERT INTO orders (
                id, idempotency_key, customer_id, firebase_uid, order_type, state, customer_status,
                items_json, total_qty, base_price_paise, surcharge_paise, total_paise,
                deadline_us, created_at, updated_at
            ) VALUES ('ord-db-wait', 'ik-1', 'cust-1', 'cust-1', 'standard', 'ACCEPTED', 'Order Placed',
                      '{"P1": 3}', 3, 30000, 0, 30000, 0, 1000, 1000)
            """
        )
        await conn.commit()

    orch = ProductionOrchestrator()
    # Add a scenario-injected order directly in orchestrator while box is idle -> enters IN_PRODUCTION once dispatched
    orch.submit_order("ord-scen-1", "scenario-load", {"P1": 2})

    snap_before_dispatch = await get_live_orders_snapshot(orchestrator=orch)
    assert snap_before_dispatch["orders_summary"]["waiting"] == 2
    assert snap_before_dispatch["orders_summary"]["in_progress"] == 0

    orch.advance(100_000)
    snap_running = await get_live_orders_snapshot(orchestrator=orch)
    assert snap_running["orders_summary"]["waiting"] == 1
    assert snap_running["orders_summary"]["in_progress"] == 1

    orch.run_until_complete(max_ticks_us=60_000_000)
    snap_done = await get_live_orders_snapshot(orchestrator=orch)
    assert snap_done["orders_summary"]["waiting"] == 1
    assert snap_done["orders_summary"]["in_progress"] == 0
    assert snap_done["orders_summary"]["completed"] == 1


def test_simultaneous_multi_line_order_execution(tmp_path):
    """Verify 3 concurrent orders dispatch and execute simultaneously across all 3 healthy lines."""
    import asyncio
    from backend.src.agents.coordinator import BatchPlanningCoordinator
    from backend.src.db.database import init_db
    from backend.src.orchestrator.models import BoxState

    # 1. Coordinator batch planning spreads 3 orders across Lines 1, 2, 3 even with mild temp/health differences
    db_path = str(tmp_path / "sim_parallel.db")
    asyncio.run(init_db(db_path))
    orch = ProductionOrchestrator(db_path=db_path)
    for ln in (2, 3):
        orch.asset_states[f"L{ln}_PRODUCT_CONVEYOR"].health_score = 92.0
        orch.asset_states[f"L{ln}_PRODUCT_CONVEYOR"].temperature_c = 36.0
        orch.thermal_states[ln].t_motor_mdeg = 36_000

    coord = BatchPlanningCoordinator()
    coord.error_log.set_db_path(db_path)
    orders = [
        PlanningOrderSpec(
            order_id=f"ord-par-{i}",
            customer_id=f"cust-{i}",
            items={"P1": 5, "P2": 5},
            order_type="standard",
            created_at_us=i * 1000,
            deadline_us=0,
        )
        for i in range(1, 4)
    ]
    res = coord.process_batch_sync(orch, "batch-parallel-3", orders=orders)
    assert res["status"] == "WINNER_SELECTED"

    max_concurrent_in_prod = 0
    max_concurrent_filling = 0
    for _ in range(80):
        orch.advance(250_000)
        in_prod = [o for o in orch.orders.values() if o.state == "IN_PRODUCTION"]
        filling = [b for b in orch.boxes.values() if b.state == BoxState.FILLING]
        max_concurrent_in_prod = max(max_concurrent_in_prod, len(in_prod))
        max_concurrent_filling = max(max_concurrent_filling, len(filling))
        if all(o.state == "COMPLETED" for o in orch.orders.values()):
            break

    assert all(o.state == "COMPLETED" for o in orch.orders.values())
    assert max_concurrent_in_prod == 3, f"Expected 3 orders active simultaneously, got max={max_concurrent_in_prod}"
    assert max_concurrent_filling >= 2, f"Expected overlapping multi-line filling, got max={max_concurrent_filling}"
    used_lines = {ln for o in orch.orders.values() for b in o.batches for ln in b.lines_sequence}
    assert used_lines == {1, 2, 3}, f"Expected all 3 healthy lines used concurrently, got {used_lines}"

    # 2. Direct orchestrator submit_order & HoL-blocking prevention
    orch_hol = ProductionOrchestrator()
    orch_hol._planned_allocations["hol-1"] = {
        "box_id": "BOX-01",
        "line_sequence": [1],
        "feed_assignments": [{"line": 1, "product": "P1", "quantity": 10}],
    }
    orch_hol._planned_allocations["hol-2"] = {
        "box_id": "BOX-02",
        "line_sequence": [1],
        "feed_assignments": [{"line": 1, "product": "P1", "quantity": 10}],
    }
    orch_hol._planned_allocations["hol-3"] = {
        "box_id": "BOX-03",
        "line_sequence": [2],
        "feed_assignments": [{"line": 2, "product": "P1", "quantity": 10}],
    }
    for i in range(1, 4):
        orch_hol.submit_order(f"hol-{i}", "cust-hol", {"P1": 10})

    orch_hol.advance(2_000_000)
    # hol-3 (Line 2) must dispatch concurrently while hol-2 waits on busy Line 1
    assert orch_hol.orders["hol-1"].state == "IN_PRODUCTION"
    assert orch_hol.orders["hol-3"].state == "IN_PRODUCTION"
    orch_hol.run_until_complete(max_ticks_us=60_000_000)
    assert all(o.state == "COMPLETED" for o in orch_hol.orders.values())
