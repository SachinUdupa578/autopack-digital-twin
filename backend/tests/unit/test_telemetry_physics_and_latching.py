"""Regression tests for realistic telemetry physics and critical scenario latching."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.src.alarms.service import AlarmService
from backend.src.assets.registry import CANONICAL_ASSET_IDS
from backend.src.orchestrator.engine import ProductionOrchestrator
from backend.src.scenarios.engine import LiveScenarioController
from backend.src.simulation.health.degradation import (
    create_initial_asset_states,
    get_health_calibration,
    step_asset_physics,
)
from backend.src.telemetry.ingestion import TelemetryIngestionService


def test_normal_idle_telemetry_smooth_and_bounded():
    """Normal idle operation has zero unprovoked spikes and stays tightly in Healthy band."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=42)
    cal = get_health_calibration()

    prev_temps = {}
    prev_vibs = {}

    for step in range(120):  # 60 seconds at 0.5s ticks
        orch.advance(500_000)
        svc.refresh(orchestrator=orch, force=True)
        snap = svc.snapshot()

        for aid in CANONICAL_ASSET_IDS:
            adata = snap["assets"][aid]
            sigs = adata["signals"]
            ac = cal.asset_classes[adata["asset_type"]]

            temp = sigs["temperature_c"]["value"]
            vib = sigs["vibration_mms"]["value"]
            curr = sigs["current_amps"]["value"]

            assert adata["fault_state"] == "NORMAL"
            assert adata["protected_stopped"] is False
            assert curr == 0.0
            assert 0.0 <= vib < 0.15, f"Idle vibration spike on {aid}: {vib}"
            assert 24.0 <= temp <= 26.0, f"Idle temperature drift on {aid}: {temp}"
            assert temp < ac.thresholds["temperature_c"].warning
            assert vib < ac.thresholds["vibration_mms"].warning

            if aid in prev_temps:
                assert abs(temp - prev_temps[aid]) < 0.5, f"Unprovoked temp jump on {aid}"
                assert abs(vib - prev_vibs[aid]) < 0.08, f"Unprovoked vib jump on {aid}"
            prev_temps[aid] = temp
            prev_vibs[aid] = vib


def test_normal_short_and_parallel_runs_stay_healthy_and_cool_down():
    """Normal intermittent & parallel orders stay well below Warning and decay smoothly afterward."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=7)
    cal = get_health_calibration()

    for i in range(3):
        orch.submit_order(f"ord-norm-{i}", "cust-norm", {"P1": 10, "P2": 10, "P3": 10, "P4": 10})

    peak_temps = {aid: 25.0 for aid in CANONICAL_ASSET_IDS}
    peak_vibs = {aid: 0.05 for aid in CANONICAL_ASSET_IDS}
    peak_currs = {aid: 0.0 for aid in CANONICAL_ASSET_IDS}

    for _ in range(200):  # up to 50s at 0.25s steps
        orch.advance(250_000)
        svc.refresh(orchestrator=orch, force=True)
        snap = svc.snapshot()

        for aid in CANONICAL_ASSET_IDS:
            adata = snap["assets"][aid]
            sigs = adata["signals"]
            ac = cal.asset_classes[adata["asset_type"]]

            t = sigs["temperature_c"]["value"]
            v = sigs["vibration_mms"]["value"]
            c = sigs["current_amps"]["value"]

            peak_temps[aid] = max(peak_temps[aid], t)
            peak_vibs[aid] = max(peak_vibs[aid], v)
            peak_currs[aid] = max(peak_currs[aid], c)

            assert t < ac.thresholds["temperature_c"].warning, f"{aid} temp {t} hit Warning during normal run"
            assert v < ac.thresholds["vibration_mms"].warning, f"{aid} vib {v} hit Warning during normal run"
            assert c < ac.thresholds["current_amps"].warning, f"{aid} curr {c} hit Warning during normal run"
            assert adata["protected_stopped"] is False

        if all(o.state == "COMPLETED" for o in orch.orders.values()):
            break

    assert all(o.state == "COMPLETED" for o in orch.orders.values())
    assert any(peak_currs[aid] > 1.0 for aid in CANONICAL_ASSET_IDS)

    # Cooldown period: elevated values decay smoothly back toward idle/ambient baselines
    for _ in range(60):  # 30s idle cooldown
        orch.advance(500_000)
        svc.refresh(orchestrator=orch, force=True)

    snap_after = svc.snapshot()
    for aid in CANONICAL_ASSET_IDS:
        sigs = snap_after["assets"][aid]["signals"]
        assert sigs["current_amps"]["value"] == 0.0
        assert sigs["vibration_mms"]["value"] < 0.15
        assert sigs["temperature_c"]["value"] <= peak_temps[aid] + 0.3


def test_prolonged_continuous_operation_climbs_gradually():
    """Prolonged uninterrupted high-duty operation gradually climbs toward Warning without sudden jumps."""
    cal = get_health_calibration()
    state = create_initial_asset_states()["L1_PRODUCT_CONVEYOR"]
    ac = cal.asset_classes["production_conveyor"]

    state.target_speed = ac.nominal_speed_or_rate
    state.duty_cycle = 1.0
    state.load_ratio = 1.0

    # Short 30s run stays well below Warning
    for _ in range(30):
        step_asset_physics(state, 1.0, cal_bundle=cal)
    assert state.temperature_c < ac.thresholds["temperature_c"].warning - 15.0
    assert state.vibration_mms < ac.thresholds["vibration_mms"].warning - 0.5
    assert state.current_amps < ac.thresholds["current_amps"].warning - 0.3

    # Prolonged 35-minute uninterrupted run drifts gradually upward into Warning
    prev_temp = state.temperature_c
    max_step_delta_t = 0.0
    for _ in range(2100):
        step_asset_physics(state, 1.0, cal_bundle=cal)
        max_step_delta_t = max(max_step_delta_t, abs(state.temperature_c - prev_temp))
        prev_temp = state.temperature_c

    assert max_step_delta_t < 0.5, f"Thermal climb had sudden jump: {max_step_delta_t}"
    assert state.temperature_c >= ac.thresholds["temperature_c"].warning
    assert state.current_amps >= ac.thresholds["current_amps"].warning
    assert state.health_score < 100.0


@pytest.mark.parametrize(
    "scenario_id,target_asset,expected_metrics",
    [
        ("machine_rapid_overheating", "L1_PRODUCT_CONVEYOR", ["temperature_c"]),
        ("machine_high_vibration", "L2_PRODUCT_CONVEYOR", ["vibration_mms"]),
        ("machine_overcurrent", "L1_P1_FEED", ["current_amps"]),
        ("conveyor_belt_jam", "L2_PRODUCT_CONVEYOR", ["current_amps", "vibration_mms"]),
        ("material_chute_blockage", "L1_P1_FEED", ["current_amps"]),
        ("branch_obstruction", "L2_BOX_BRANCH", ["current_amps", "vibration_mms"]),
    ],
)
def test_critical_scenario_latches_above_critical_until_ended_and_recovers(
    scenario_id: str,
    target_asset: str,
    expected_metrics: list[str],
):
    """Critical what-if scenarios stay strictly above Critical across extended ticks even after protected stop."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=19)
    ctrl = LiveScenarioController()
    alarms = AlarmService()
    cal = get_health_calibration()

    gt = orch.asset_states[target_asset]
    ac = cal.asset_classes[gt.asset_type]

    # Activate critical scenario
    res = ctrl.apply_live_scenario(scenario_id, orch, svc, target_asset_id=target_asset)
    assert res["ok"] is True
    alarms.check_conditions(orch, ingestion_service=svc)

    assert gt.protected_stopped is True
    assert gt.fault_state == "PROTECTED_STOP"

    # Advance 60 seconds (120 ticks of 0.5s) while scenario remains active:
    # neither auto-cooldown nor protected_stopped motor shutdown may pull metric below Critical.
    for tick_idx in range(120):
        orch.advance(500_000)
        svc.refresh(orchestrator=orch, force=True)
        alarms.check_conditions(orch, ingestion_service=svc)
        snap = svc.snapshot()

        assert gt.protected_stopped is True
        assert gt.actual_speed == 0.0
        for metric in expected_metrics:
            crit_thr = ac.thresholds[metric].critical
            gt_val = float(getattr(gt, metric))
            obs_val = float(snap["assets"][target_asset]["signals"][metric]["value"])
            assert gt_val > crit_thr, (
                f"{scenario_id} tick {tick_idx}: GT {metric}={gt_val} dropped to/below critical {crit_thr}"
            )
            assert obs_val > crit_thr, (
                f"{scenario_id} tick {tick_idx}: observed {metric}={obs_val} dropped to/below critical {crit_thr}"
            )

    # Restart approval must remain blocked while critical scenario is active
    with pytest.raises(ValueError, match="still active"):
        orch.approve_asset_restart(target_asset, actor_id="admin-1", actor_role="admin")

    # End / restore scenario -> latch releases, alarms clear, metrics drop below Critical and cool smoothly
    rest = ctrl.restore_live_scenario(orch, svc)
    assert rest["ok"] is True
    alarms.check_conditions(orch, ingestion_service=svc)
    snap_restored = svc.snapshot()
    twin_restored = svc.twin_state(orchestrator=orch, force=True)

    assert gt.protected_stopped is False
    assert gt.latched_critical_metrics == {}
    assert twin_restored["assets"][target_asset]["condition"] == "HEALTHY"
    assert alarms.active_count == 0

    for metric in expected_metrics:
        crit_thr = ac.thresholds[metric].critical
        obs_after = float(snap_restored["assets"][target_asset]["signals"][metric]["value"])
        assert obs_after < crit_thr, f"{scenario_id} {metric}={obs_after} stayed >= critical {crit_thr} after restore"

    # Continue advancing idle ticks -> smooth cooldown back toward baseline
    for _ in range(120):  # 60s
        orch.advance(500_000)
        svc.refresh(orchestrator=orch, force=True)

    snap_cooled = svc.snapshot()
    sigs_cooled = snap_cooled["assets"][target_asset]["signals"]
    assert sigs_cooled["current_amps"]["value"] == 0.0
    assert sigs_cooled["vibration_mms"]["value"] < 0.15
    assert sigs_cooled["temperature_c"]["value"] < 42.0


def test_api_critical_scenario_latch_and_restore_contract():
    """FastAPI /scenarios/live/apply -> /telemetry/snapshot -> /scenarios/live/restore holds critical until ended."""
    from backend.src.api.routes import scenarios as scenarios_r
    from backend.src.api.routes import telemetry as telemetry_r
    from backend.src.orchestrator.instance import get_orchestrator
    from backend.src.scenarios.engine import get_live_scenario_controller
    from backend.src.security import get_current_user
    from backend.src.telemetry.ingestion import get_ingestion_service

    app = FastAPI()
    app.include_router(scenarios_r.router, prefix="/api/v1")
    app.include_router(telemetry_r.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: {"uid": "test-op", "role": "admin", "email": "op@test"}

    orch = get_orchestrator()
    svc = get_ingestion_service()
    ctrl = get_live_scenario_controller()
    if ctrl.active_scenario is not None:
        ctrl.restore_live_scenario(orch, svc)
    was_paused = orch.sim.is_paused
    orch.resume()

    try:
        with TestClient(app) as client:
            r_apply = client.post(
                "/api/v1/scenarios/live/apply",
                json={"scenario_id": "machine_high_vibration", "target_asset_id": "L2_PRODUCT_CONVEYOR"},
            )
            assert r_apply.status_code == 200

            for _ in range(10):
                orch.advance(1_000_000)
                svc.refresh(orchestrator=orch, force=True)

            r_snap = client.get("/api/v1/telemetry/snapshot")
            assert r_snap.status_code == 200
            vib_sig = r_snap.json()["assets"]["L2_PRODUCT_CONVEYOR"]["signals"]["vibration_mms"]
            assert vib_sig["value"] > vib_sig["thresholds"]["critical"]

            r_rest = client.post("/api/v1/scenarios/live/restore")
            assert r_rest.status_code == 200

            r_snap_after = client.get("/api/v1/telemetry/snapshot")
            assert r_snap_after.status_code == 200
            vib_after = r_snap_after.json()["assets"]["L2_PRODUCT_CONVEYOR"]["signals"]["vibration_mms"]
            assert vib_after["value"] < vib_after["thresholds"]["critical"]
    finally:
        if ctrl.active_scenario is not None:
            ctrl.restore_live_scenario(orch, svc)
        if was_paused:
            orch.pause()


def test_combined_system_temperature_bounded_and_matches_idle_baseline():
    """Combined fleet temperature matches true mean across all 19 assets (including MAIN_BOX_CONVEYOR) in 20-30°C."""
    from backend.src.simulation.health.degradation import summarize_fleet_health

    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=11)

    for _ in range(10):
        orch.advance(500_000)
        svc.refresh(orchestrator=orch, force=True)

    snap = svc.snapshot()
    fh = snap["fleet_health"]
    temps = [
        float(snap["assets"][aid]["signals"]["temperature_c"]["value"])
        for aid in CANONICAL_ASSET_IDS
    ]
    assert 20.0 <= snap["assets"]["MAIN_BOX_CONVEYOR"]["signals"]["temperature_c"]["value"] <= 30.0
    assert 20.0 <= fh["mean_temperature_c"] <= 30.0
    assert fh["min_temperature_c"] <= fh["mean_temperature_c"] <= fh["max_temperature_c"]
    assert abs(fh["mean_temperature_c"] - (sum(temps) / len(temps))) <= 0.02

    # Ground-truth summarize_fleet_health remains bounded too
    gt_fh = summarize_fleet_health(orch.asset_states)
    assert gt_fh["min_temperature_c"] <= gt_fh["mean_temperature_c"] <= gt_fh["max_temperature_c"]


def test_overheat_restore_and_restart_reset_cooling_factor():
    """Restore (even without backup) and approve_asset_restart must reset cooling_factor so idle cools back to 20-30°C."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=23)
    ctrl = LiveScenarioController()

    ctrl.apply_live_scenario("machine_rapid_overheating", orch, svc, target_asset_id="L1_PRODUCT_CONVEYOR")
    assert orch.asset_states["L1_PRODUCT_CONVEYOR"].cooling_factor < 0.5

    # Simulate lost in-memory backup (e.g. after backend restart) before restore
    ctrl._baseline_backup = None
    ctrl.restore_live_scenario(orch, svc)
    assert orch.asset_states["L1_PRODUCT_CONVEYOR"].cooling_factor == 1.0

    # Also verify approve_asset_restart clears degraded cooling_factor
    gt = orch.asset_states["L1_PRODUCT_CONVEYOR"]
    gt.protected_stopped = True
    gt.cooling_factor = 0.22
    gt.temperature_c = 45.0
    orch.approve_asset_restart("L1_PRODUCT_CONVEYOR", actor_id="admin-1", actor_role="admin")
    assert gt.cooling_factor == 1.0

    # Idle cooldown converges back into normal 20-30°C range (180s at tau=60s -> ~26.0°C)
    for _ in range(360):
        orch.advance(500_000)
    assert 24.0 <= gt.temperature_c <= 26.5


@pytest.mark.asyncio
async def test_orphaned_line1_fault_latches_cleared_on_restart_and_line1_executes_parallel(tmp_path):
    """Orphaned Line 1 latches/protected_stopped in DB checkpoint clear on restart when no scenario is active,
    allowing Line 1 to participate normally in 3-line parallel execution."""
    from backend.src.db.database import init_db
    from backend.src.agents.coordinator import BatchPlanningCoordinator
    from backend.src.agents.plan_contracts import PlanningOrderSpec

    db_path = str(tmp_path / "orphan_l1.db")
    await init_db(db_path)

    # Simulate persisted crashed/restarted state with orphaned Line 1 critical overheat latch
    orch1 = ProductionOrchestrator(db_path=db_path)
    l1 = orch1.asset_states["L1_PRODUCT_CONVEYOR"]
    l1.cooling_factor = 0.22
    l1.temperature_c = 98.0
    l1.protected_stopped = True
    l1.fault_state = "PROTECTED_STOP"
    l1.protection_reason = "MOTOR_OVERHEAT (98.0°C >= 95.0°C)"
    l1.latched_critical_metrics = {"temperature_c": 98.0}
    orch1.unavailable_lines.add(1)
    orch1.save_checkpoint_to_db()
    del orch1

    # Also verify approve_asset_restart clears orphaned latch when no live scenario is active
    orch_orphan_approve = ProductionOrchestrator(db_path=db_path)
    raw_ckpt = orch_orphan_approve.checkpoint()
    raw_ckpt["asset_states"]["L1_PRODUCT_CONVEYOR"]["latched_critical_metrics"] = {"temperature_c": 98.0}
    raw_ckpt["asset_states"]["L1_PRODUCT_CONVEYOR"]["protected_stopped"] = True
    raw_ckpt["asset_states"]["L1_PRODUCT_CONVEYOR"]["temperature_c"] = 98.0
    raw_ckpt["asset_states"]["L1_PRODUCT_CONVEYOR"]["cooling_factor"] = 0.22
    orch_orphan_approve.restore_checkpoint(raw_ckpt)
    res_app = orch_orphan_approve.approve_asset_restart("L1_PRODUCT_CONVEYOR", actor_id="admin-1", actor_role="admin")
    assert res_app["ok"] is True
    assert orch_orphan_approve.asset_states["L1_PRODUCT_CONVEYOR"].protected_stopped is False
    assert orch_orphan_approve.asset_states["L1_PRODUCT_CONVEYOR"].latched_critical_metrics == {}
    assert orch_orphan_approve.asset_states["L1_PRODUCT_CONVEYOR"].cooling_factor == 1.0
    assert 1 not in orch_orphan_approve.unavailable_lines

    # Re-seed corrupted checkpoint and verify from_persisted_checkpoint auto-heals Line 1
    orch_dirty = ProductionOrchestrator(db_path=db_path)
    dl1 = orch_dirty.asset_states["L1_PRODUCT_CONVEYOR"]
    dl1.cooling_factor = 0.22
    dl1.temperature_c = 98.0
    dl1.protected_stopped = True
    dl1.fault_state = "PROTECTED_STOP"
    dl1.latched_critical_metrics = {"temperature_c": 98.0}
    orch_dirty.unavailable_lines.add(1)
    orch_dirty.save_checkpoint_to_db()

    orch2 = ProductionOrchestrator.from_persisted_checkpoint(db_path)
    l1_healed = orch2.asset_states["L1_PRODUCT_CONVEYOR"]
    assert l1_healed.protected_stopped is False
    assert l1_healed.fault_state == "NORMAL"
    assert l1_healed.latched_critical_metrics == {}
    assert l1_healed.cooling_factor == 1.0
    assert 24.0 <= l1_healed.temperature_c <= 26.0
    assert 1 not in orch2.unavailable_lines

    # Verify Line 1 participates normally in 3-line parallel execution
    coord = BatchPlanningCoordinator()
    coord.error_log.set_db_path(db_path)
    orders = [
        PlanningOrderSpec(
            order_id=f"ord-l1-heal-{i}",
            customer_id=f"cust-{i}",
            items={"P1": 5, "P2": 5},
            order_type="standard",
            created_at_us=i * 1000,
            deadline_us=0,
        )
        for i in range(1, 4)
    ]
    plan_res = coord.process_batch_sync(orch2, "batch-l1-healed", orders=orders)
    assert plan_res["status"] == "WINNER_SELECTED"
    orch2.run_until_complete(max_ticks_us=60_000_000)
    used_lines = {ln for o in orch2.orders.values() for b in o.batches for ln in b.lines_sequence}
    assert used_lines == {1, 2, 3}, f"Expected all 3 lines including Line 1 to participate, got {used_lines}"
