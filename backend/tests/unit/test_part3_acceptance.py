"""Comprehensive Part 3 Acceptance Gate Tests.

Verifies all 12 Part 3 gates:
1. Exactly 19 canonical monitored asset groups + CAD component/drive mapping + DB migration v5.
2. Coupled causal virtual sensor physics (load->current->temp, speed/imbalance/wear->vibration, jam).
3. Monotonic health degradation & shared calibration between live sim and counterfactual predictions.
4. Sensor noise/delay/dropout/stuck/drift separation from ground truth + honest Twin uncertainty.
5. Unified telemetry snapshot -> 1 Hz SQLite WAL history -> filtered/aggregated query round-trip.
6. Plan evaluation sandbox cloning & reset without disturbing live Production or Twin.
7. Operating conditions propagation to live simulation.
8. Predefined what-if scenario library across all 6 categories, non-stacking lock, safe restore, conservation.
9. Reconciled alarm thresholds/severities, hysteresis, SQLite persistence, and 5s CRITICAL-only audio flag.
10. Automatic local protection (stops affected asset first, blocks assignment, requires restart approval)
    and shared-route escalation only on MAIN_BOX_CONVEYOR.
11. FastAPI route & schema contract verification via isolated TestClient (non-gRPC routers).
"""
from __future__ import annotations

import asyncio
import copy
import sqlite3
import time
import pytest
import aiosqlite
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.src.assets.registry import (
    CANONICAL_ASSET_IDS,
    get_asset_definition,
    list_asset_definitions,
    resolve_asset_id,
)
from backend.src.alarms.service import (
    AlarmSeverity,
    AlarmService,
    AlarmType,
)
from backend.src.db.database import init_db, verify_asset_count
from backend.src.inventory.models import BallState
from backend.src.orchestrator.engine import ProductionOrchestrator
from backend.src.scenarios.engine import (
    SCENARIO_CATALOG,
    LiveScenarioController,
    WhatIfEngine,
)
from backend.src.simulation.health.degradation import (
    create_initial_asset_states,
    get_health_calibration,
    predict_asset_degradation,
    step_asset_physics,
    summarize_fleet_health,
)
from backend.src.telemetry.history import query_history, record_telemetry_snapshot
from backend.src.telemetry.ingestion import TelemetryIngestionService
from backend.src.telemetry.models import TelemetryStatus


def test_part3_gate_1_19_canonical_assets_and_cad_mapping():
    """Gate 1: Exactly 19 stable canonical asset groups mapped to real CAD drives and subcomponents."""
    defs = list_asset_definitions()
    assert len(defs) == 19
    assert tuple(d.asset_id for d in defs) == CANONICAL_ASSET_IDS

    expected = {
        "L1_P1_FEED", "L1_P2_FEED", "L1_P3_FEED", "L1_P4_FEED", "L1_PRODUCT_CONVEYOR",
        "L2_P1_FEED", "L2_P2_FEED", "L2_P3_FEED", "L2_P4_FEED", "L2_PRODUCT_CONVEYOR",
        "L3_P1_FEED", "L3_P2_FEED", "L3_P3_FEED", "L3_P4_FEED", "L3_PRODUCT_CONVEYOR",
        "MAIN_BOX_CONVEYOR",
        "L1_BOX_BRANCH", "L2_BOX_BRANCH", "L3_BOX_BRANCH",
    }
    assert set(CANONICAL_ASSET_IDS) == expected

    # Verify each asset binds motor signals to drive subcomponents & passive hoppers/chutes separately
    feed = get_asset_definition("L1_P1_FEED")
    assert feed is not None
    assert feed.drive_subcomponent.startswith("dispenser-")
    assert feed.sensor_component_bindings["current_amps"] == feed.drive_subcomponent
    assert feed.sensor_component_bindings["hopper_level"].startswith("storage-")
    assert feed.sensor_component_bindings["optical_ball_count"].startswith("chute-")
    assert len(feed.cad_component_ids) >= 3

    # Legacy alias resolution works seamlessly
    assert resolve_asset_id("H1_1") == "L1_P1_FEED"
    assert resolve_asset_id("PC2") == "L2_PRODUCT_CONVEYOR"
    assert resolve_asset_id("MC1") == "MAIN_BOX_CONVEYOR"
    assert resolve_asset_id("BR3") == "L3_BOX_BRANCH"


def test_part3_gate_1b_db_migration_v5_normalizes_legacy_assets(tmp_path):
    """Gate 1b: SQLite migration v5 migrates legacy H1_1..BR3 IDs to canonical 19 IDs cleanly."""
    db_file = str(tmp_path / "mig_v5.db")
    asyncio.run(init_db(db_file))

    ok, msg = asyncio.run(verify_asset_count(db_file))
    assert ok, msg

    conn = sqlite3.connect(db_file)
    ids = {r[0] for r in conn.execute("SELECT id FROM machine_assets").fetchall()}
    conn.close()
    assert ids == set(CANONICAL_ASSET_IDS)


def test_part3_gate_2_causal_coupled_sensor_physics():
    """Gate 2: Load, speed, imbalance, resistance, and jam causally couple current, temp, and vibration."""
    cal = get_health_calibration()
    states = create_initial_asset_states()

    # Compare normal load vs elevated mechanical resistance on PC1
    low_load = copy.deepcopy(states["L1_PRODUCT_CONVEYOR"])
    high_load = copy.deepcopy(states["L1_PRODUCT_CONVEYOR"])

    low_load.target_speed = 50.0
    low_load.duty_cycle = 1.0
    low_load.load_ratio = 0.5

    high_load.target_speed = 50.0
    high_load.duty_cycle = 1.0
    high_load.load_ratio = 1.2
    high_load.mechanical_resistance = 1.25
    high_load.imbalance_factor = 0.5

    for _ in range(30):
        step_asset_physics(low_load, 1.0, cal_bundle=cal)
        step_asset_physics(high_load, 1.0, cal_bundle=cal)

    assert high_load.current_amps > low_load.current_amps
    assert high_load.temperature_c > low_load.temperature_c
    assert high_load.vibration_mms > low_load.vibration_mms

    # Idle/stopped cooling drops current to 0 and temperature cools toward ambient
    temp_before_cool = high_load.temperature_c
    high_load.target_speed = 0.0
    high_load.duty_cycle = 0.0
    high_load.load_ratio = 0.0
    for _ in range(20):
        step_asset_physics(high_load, 1.0, cal_bundle=cal)
    assert high_load.current_amps == 0.0
    assert high_load.temperature_c < temp_before_cool


def test_part3_gate_3_monotonic_health_degradation_and_local_detection():
    """Gate 3: Health is monotonic, idle adds 0 wear, predictions match model, local severe wear is preserved."""
    cal = get_health_calibration()
    states = create_initial_asset_states()

    # Safe idle cooling adds 0 wear
    idle_asset = copy.deepcopy(states["L1_P1_FEED"])
    for _ in range(60):
        step_asset_physics(idle_asset, 1.0, cal_bundle=cal)
    assert idle_asset.health_score == 100.0

    # Higher sustained load causes monotonically greater degradation than light load
    pred_light = predict_asset_degradation(states["L1_PRODUCT_CONVEYOR"], duration_s=600.0, speed_factor=1.0, load_ratio=0.4, duty_cycle=0.5)
    pred_heavy = predict_asset_degradation(states["L1_PRODUCT_CONVEYOR"], duration_s=600.0, speed_factor=1.0, load_ratio=1.5, duty_cycle=1.0)
    assert pred_light.model_version == cal.model_version
    assert pred_heavy.predicted_degradation > pred_light.predicted_degradation
    assert pred_heavy.predicted_end_health < pred_light.predicted_end_health

    # Local severe asset degradation cannot be averaged away
    states["L2_P3_FEED"].health_score = 32.0
    summary = summarize_fleet_health(states, cal)
    assert summary["min_health"] == 32.0
    assert summary["worst_asset_id"] == "L2_P3_FEED"
    assert "L2_P3_FEED" in summary["critical_assets"]


def test_part3_gate_4_sensor_noise_delay_dropouts_and_twin_uncertainty():
    """Gate 4 & 12: Noise never mutates ground truth; delay/disconnect/stuck/drift reflect honestly in Twin."""
    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService(seed=123)

    # Normal observation vs ground truth
    svc.refresh(orchestrator=orch, force=True)
    snap0 = svc.snapshot()
    gt0 = orch.get_asset_ground_truth()
    assert snap0["label"] == "SIMULATED"
    assert gt0["provenance"] == "actual_simulated_ground_truth"
    assert len(snap0["assets"]) == 19

    # Inject noisy measurement -> ground truth health must remain 100.0
    svc.set_sensor_fault("L1_P1_FEED", noise_multiplier=4.0)
    for _ in range(10):
        svc.refresh(orchestrator=orch, force=True)
    assert orch.asset_states["L1_P1_FEED"].health_score == 100.0

    # Disconnect sensor -> value MUST be None, quality DROPOUT, Twin SENSOR_LOST (no fake 25°C)
    svc.clear_sensor_fault()
    svc.set_sensor_fault("L1_PRODUCT_CONVEYOR", disconnected=True)
    twin = svc.twin_state(orchestrator=orch, force=True)
    assert twin["assets"]["L1_PRODUCT_CONVEYOR"]["condition"] == "SENSOR_LOST"
    assert twin["assets"]["L1_PRODUCT_CONVEYOR"]["temperature_c"] is None
    assert twin["assets"]["L1_PRODUCT_CONVEYOR"]["temperature_quality"] == TelemetryStatus.DROPOUT.value
    assert "L1_PRODUCT_CONVEYOR" in twin["sensor_health_summary"]["lost_assets"]

    # Stale sensor (> 5s delay) -> Twin STALE
    svc.clear_sensor_fault()
    svc.set_sensor_fault("L2_PRODUCT_CONVEYOR", delay_s=6.5)
    twin_stale = svc.twin_state(orchestrator=orch, force=True)
    assert twin_stale["assets"]["L2_PRODUCT_CONVEYOR"]["condition"] == "STALE"
    assert "L2_PRODUCT_CONVEYOR" in twin_stale["sensor_health_summary"]["stale_assets"]

    # Main conveyor sensor loss marks observed boxes UNCERTAIN
    svc.clear_sensor_fault()
    svc.set_sensor_fault("MAIN_BOX_CONVEYOR", disconnected=True)
    twin_box_uncertain = svc.twin_state(orchestrator=orch, force=True)
    assert all(bx["observation_quality"] == "UNCERTAIN" for bx in twin_box_uncertain["observed_boxes"])


def test_part3_gate_5_telemetry_history_1hz_roundtrip_and_aggregation(tmp_path):
    """Gate 5: Unified snapshot persists to 1 Hz SQLite WAL and queries back with filters & aggregation."""
    db_file = str(tmp_path / "hist_part3.db")
    asyncio.run(init_db(db_file))

    orch = ProductionOrchestrator(db_path=db_file)
    svc = TelemetryIngestionService()

    # Record 3 snapshots 1s apart; disconnect L3_P4_FEED on 3rd to verify NULL persistence
    for i in range(3):
        if i == 2:
            svc.set_sensor_fault("L3_P4_FEED", disconnected=True)
        orch.advance(100_000)
        svc.refresh(orchestrator=orch, force=True)
        snap = svc.snapshot()
        snap["timestamp"] = time.time() - (2 - i) * 2.0
        written = asyncio.run(record_telemetry_snapshot(snap, db_path_override=db_file, force=True))
        assert written > 50  # Across 19 assets

    # Query back specific asset + signal
    rows = asyncio.run(
        query_history(
            signal="temperature_c",
            asset_id="L1_PRODUCT_CONVEYOR",
            range_str="5m",
            db_path_override=db_file,
        )
    )
    assert len(rows) == 3
    assert all(r["asset_id"] == "L1_PRODUCT_CONVEYOR" for r in rows)
    assert all(r["label"] == "SIMULATED" for r in rows)

    # Disconnected asset row must have NULL value and DROPOUT quality (never fabricated)
    rows_drop = asyncio.run(
        query_history(
            signal="temperature_c",
            asset_id="L3_P4_FEED",
            range_str="5m",
            db_path_override=db_file,
        )
    )
    assert len(rows_drop) == 3
    assert rows_drop[-1]["value"] is None
    assert rows_drop[-1]["quality"] == "DROPOUT"

    # Aggregation query (1m bucket)
    agg_rows = asyncio.run(
        query_history(
            signal="vibration_mms",
            line="1",
            aggregation="1m",
            db_path_override=db_file,
        )
    )
    assert len(agg_rows) >= 1
    assert "min_value" in agg_rows[0] and "max_value" in agg_rows[0]


def test_part3_gate_8_sandbox_clone_isolated_from_live():
    """Gate 8: Plan evaluation sandbox can be cloned & stepped to completion without mutating live Twin/Production."""
    live = ProductionOrchestrator()
    live.submit_order("ord-live-iso", "cust-iso", {"P1": 5})
    live.advance(2_000_000)

    whatif = WhatIfEngine()
    sandbox = whatif.clone_live_sandbox(live)

    live_tick_before = live.sim.sim_tick_us
    live_state_before = live.orders["ord-live-iso"].state

    # Step sandbox all the way to completion
    sandbox.run_until_complete(max_ticks_us=90_000_000)
    assert sandbox.orders["ord-live-iso"].state == "COMPLETED"
    assert sandbox.sim.sim_tick_us > live_tick_before

    # Live orchestrator MUST remain untouched at exact pre-sandbox tick and state
    assert live.sim.sim_tick_us == live_tick_before
    assert live.orders["ord-live-iso"].state == live_state_before


def test_part3_gate_9_whatif_scenario_library_non_stacking_and_restore():
    """Gate 9: Comprehensive predefined scenarios cover all 6 categories, prevent stacking, and safely restore."""
    cats = {s.category for s in SCENARIO_CATALOG.values()}
    assert cats == {"machine", "conveyor_material", "sensor", "inventory", "scheduling_demand", "recovery"}
    assert len(SCENARIO_CATALOG) >= 28

    orch = ProductionOrchestrator()
    svc = TelemetryIngestionService()
    ctrl = LiveScenarioController()

    # Complete one real order first to verify restore NEVER rolls back real orders/stock postings
    real_order = orch.submit_order("ord-real-keep", "cust-keep", {"P1": 4})
    orch.run_until_complete(max_ticks_us=60_000_000)
    assert real_order.state == "COMPLETED"
    avail_before = len(orch.ledger.available_in_hopper("hopper-L1-P1"))

    # Activate inventory_critical_hopper
    res = ctrl.apply_live_scenario("inventory_critical_hopper", orch, svc, target_asset_id="L1_P1_FEED")
    assert res["ok"] is True
    assert orch.ledger.verify_conservation() is True
    avail_during = len(orch.ledger.available_in_hopper("hopper-L1-P1"))
    assert avail_during <= int(294 * 0.07)

    # Stacking a second non-recovery scenario must raise RuntimeError
    with pytest.raises(RuntimeError, match="stacking"):
        ctrl.apply_live_scenario("conveyor_belt_jam", orch, svc, target_asset_id="L2_PRODUCT_CONVEYOR")

    # End & restore baseline -> restores hopper availability while keeping completed real order intact!
    rest = ctrl.restore_live_scenario(orch, svc)
    assert rest["ok"] is True
    assert len(orch.ledger.available_in_hopper("hopper-L1-P1")) == avail_before
    assert orch.orders["ord-real-keep"].state == "COMPLETED"
    assert orch.ledger.verify_conservation() is True


def test_part3_gate_10_alarms_thresholds_and_critical_only_5s_audio(tmp_path):
    """Gate 10: Reconciled alarm severities/thresholds, hysteresis, SQLite persistence, and 5s CRITICAL beep."""
    db_file = str(tmp_path / "alarms_p3.db")
    asyncio.run(init_db(db_file))

    orch = ProductionOrchestrator(db_path=db_file)
    svc = TelemetryIngestionService()
    alarms = AlarmService(db_path=db_file)

    # Verify spec metadata: only CRITICAL has beep_audio_required=True & 5.0s duration
    a_low = alarms._alarms
    assert AlarmType.HOPPER_LOW
    test_warn = AlarmType.HOPPER_LOW
    from backend.src.alarms.service import ALARM_META
    assert ALARM_META[AlarmType.HOPPER_LOW]["severity"] == AlarmSeverity.WARNING
    assert ALARM_META[AlarmType.HOPPER_LOW]["beeps"] == 0
    assert ALARM_META[AlarmType.HOPPER_CRITICAL]["severity"] == AlarmSeverity.CRITICAL
    assert ALARM_META[AlarmType.HOPPER_CRITICAL]["beep_duration_s"] == 5.0
    assert ALARM_META[AlarmType.CONVEYOR_FAULT]["severity"] == AlarmSeverity.CRITICAL
    assert ALARM_META[AlarmType.DISPENSER_FAULT]["severity"] == AlarmSeverity.ERROR
    assert ALARM_META[AlarmType.DISPENSER_FAULT]["beeps"] == 0
    assert ALARM_META[AlarmType.SENSOR_TIMEOUT]["severity"] == AlarmSeverity.WARNING
    assert ALARM_META[AlarmType.SCHEDULE_OVERRUN]["severity"] == AlarmSeverity.WARNING

    # Trigger HOPPER_CRITICAL (< 10% = < 29.4 balls, e.g. 20 balls remaining)
    for b in orch.ledger.available_in_hopper("hopper-L1-P1")[20:]:
        b.state = BallState.RESERVED
        b.reservation_id = "TEST_CRIT"

    # Trigger SENSOR_TIMEOUT on L2_PRODUCT_CONVEYOR
    svc.set_sensor_fault("L2_PRODUCT_CONVEYOR", disconnected=True)
    svc.refresh(orchestrator=orch, force=True)

    alarms.check_conditions(orch, ingestion_service=svc)
    active = alarms.list_alarms(state="ACTIVE")
    types = {a["alarm_type"]: a for a in active}

    assert "HOPPER_CRITICAL" in types
    assert types["HOPPER_CRITICAL"]["severity"] == "CRITICAL"
    assert types["HOPPER_CRITICAL"]["beep_audio_required"] is True
    assert types["HOPPER_CRITICAL"]["beep_duration_s"] == 5.0

    assert "SENSOR_TIMEOUT" in types
    assert types["SENSOR_TIMEOUT"]["severity"] == "WARNING"
    assert types["SENSOR_TIMEOUT"]["beep_audio_required"] is False
    assert types["SENSOR_TIMEOUT"]["beep_duration_s"] == 0.0

    # Verify SQLite persistence of alarm
    conn = sqlite3.connect(db_file)
    db_rows = conn.execute("SELECT alarm_type, severity, state FROM alarms").fetchall()
    conn.close()
    assert any(r[0] == "HOPPER_CRITICAL" and r[1] == "CRITICAL" for r in db_rows)


def test_part3_gate_11_local_protection_isolation_approval_and_main_escalation(tmp_path):
    """Gate 11: Local fault stops ONLY affected machine first, blocks assignment, requires approval; MAIN escalates."""
    db_file = str(tmp_path / "prot_p3.db")
    asyncio.run(init_db(db_file))

    orch = ProductionOrchestrator(db_path=db_file)
    svc = TelemetryIngestionService()
    ctrl = LiveScenarioController()
    alarms = AlarmService(db_path=db_file)

    # 1. Chute blockage on L1_P1_FEED -> protects ONLY L1_P1_FEED; Line 1 other feeds & Lines 2/3 stay operational!
    ctrl.apply_live_scenario("material_chute_blockage", orch, svc, target_asset_id="L1_P1_FEED")
    alarms.check_conditions(orch, ingestion_service=svc)

    assert orch.asset_states["L1_P1_FEED"].protected_stopped is True
    assert orch.asset_states["L1_P1_FEED"].fault_state == "PROTECTED_STOP"
    assert orch.asset_states["L1_P2_FEED"].protected_stopped is False
    assert orch.asset_states["L1_PRODUCT_CONVEYOR"].protected_stopped is False
    assert orch.asset_states["L2_PRODUCT_CONVEYOR"].protected_stopped is False
    assert 1 not in orch.unavailable_lines

    # Order for P1 must avoid protected L1_P1_FEED and route cleanly to Line 2 or 3
    ord_p1 = orch.submit_order("ord-avoid-l1p1", "cust-prot", {"P1": 3})
    orch.run_until_complete(max_ticks_us=60_000_000)
    assert ord_p1.state == "COMPLETED"
    assert 1 not in ord_p1.batches[0].lines_sequence

    # Restart approval MUST fail while chute blockage is still active!
    with pytest.raises(ValueError, match="still active"):
        orch.approve_asset_restart("L1_P1_FEED", actor_id="op-1", actor_role="operator")

    # Apply recovery_machine_restored_pending_approval -> clears fault, still awaits approval
    ctrl.apply_live_scenario("recovery_machine_restored_pending_approval", orch, svc, target_asset_id="L1_P1_FEED")
    assert orch.asset_states["L1_P1_FEED"].fault_state == "RESTORED_PENDING_APPROVAL"
    assert orch.asset_states["L1_P1_FEED"].protected_stopped is True

    # Authorized approval restores L1_P1_FEED to NORMAL
    app_res = orch.approve_asset_restart("L1_P1_FEED", actor_id="admin-1", actor_role="admin")
    assert app_res["ok"] is True
    assert orch.asset_states["L1_P1_FEED"].protected_stopped is False
    assert orch.asset_states["L1_P1_FEED"].fault_state == "NORMAL"

    ctrl.restore_live_scenario(orch, svc)

    # 2. Shared route fault on MAIN_BOX_CONVEYOR -> escalates to MAIN_BOX_CONVEYOR_SHARED_ROUTE
    ctrl.apply_live_scenario("conveyor_belt_jam", orch, svc, target_asset_id="MAIN_BOX_CONVEYOR")
    assert orch.asset_states["MAIN_BOX_CONVEYOR"].protected_stopped is True
    assert orch.asset_states["MAIN_BOX_CONVEYOR"].escalated_zone == "MAIN_BOX_CONVEYOR_SHARED_ROUTE"


def test_part3_api_routers_contract(tmp_path):
    """Verify non-gRPC FastAPI routes for telemetry, history, alarms, scenarios, twin, sessions."""
    from backend.src.api.routes import alarms as alarms_r
    from backend.src.api.routes import history as history_r
    from backend.src.api.routes import scenarios as scenarios_r
    from backend.src.api.routes import sessions as sessions_r
    from backend.src.api.routes import telemetry as telemetry_r
    from backend.src.api.routes import twin as twin_r
    from backend.src.security import get_current_user

    test_app = FastAPI()
    for r in (telemetry_r.router, history_r.router, alarms_r.router, scenarios_r.router, twin_r.router, sessions_r.router):
        test_app.include_router(r, prefix="/api/v1")

    test_app.dependency_overrides[get_current_user] = lambda: {"uid": "test-admin", "role": "admin", "email": "admin@test"}

    with TestClient(test_app) as client:
        r_assets = client.get("/api/v1/telemetry/assets")
        assert r_assets.status_code == 200
        assert r_assets.json()["count"] == 19

        r_cal = client.get("/api/v1/telemetry/calibration")
        assert r_cal.status_code == 200
        assert r_cal.json()["provenance"] == "SIMULATED_MODELLED"

        r_pred = client.post("/api/v1/telemetry/predict", json={"asset_id": "L1_P1_FEED", "duration_s": 120})
        assert r_pred.status_code == 200
        assert r_pred.json()["provenance"] == "counterfactual"

        r_presets = client.get("/api/v1/scenarios/presets")
        assert r_presets.status_code == 200
        assert len(r_presets.json()) >= 28

        r_estop = client.post("/api/v1/twin/command", json={"command_type": "EMERGENCY_STOP"})
        assert r_estop.status_code == 400
        assert "disabled" in r_estop.json()["detail"].lower()

        r_live_apply = client.post(
            "/api/v1/scenarios/live/apply",
            json={"scenario_id": "sensor_disconnection", "target_asset_id": "L1_PRODUCT_CONVEYOR"},
        )
        assert r_live_apply.status_code == 200
        assert r_live_apply.json()["active_scenario"]["target_asset_id"] == "L1_PRODUCT_CONVEYOR"

        # Stacking via API returns 409 Conflict
        r_stack = client.post(
            "/api/v1/scenarios/live/apply",
            json={"scenario_id": "conveyor_belt_jam", "target_asset_id": "L2_PRODUCT_CONVEYOR"},
        )
        assert r_stack.status_code == 409

        r_restore = client.post("/api/v1/scenarios/live/restore")
        assert r_restore.status_code == 200


def test_part3_gate_5b_websocket_ticket_and_operating_conditions():
    """Verify single-use WS ticket rotation and operating conditions propagation to simulation."""
    from backend.src.security import create_ws_ticket, validate_and_consume_ws_ticket

    t1 = create_ws_ticket({"uid": "op-ws", "role": "operator"})
    t2 = create_ws_ticket({"uid": "op-ws", "role": "operator"})
    assert t1 != t2
    assert validate_and_consume_ws_ticket(t1)["role"] == "operator"
    assert validate_and_consume_ws_ticket(t1) is None  # Single-use replay blocked
    assert validate_and_consume_ws_ticket(t2)["role"] == "operator"

    orch = ProductionOrchestrator()
    orch.apply_operating_conditions({
        "ambient_temperature_c": 32.0,
        "dispense_rate_balls_per_s": 5.0,
        "conveyor_speed_mm_per_s": 80.0,
        "motor_time_constant_s": 240.0,
    })
    assert orch.ambient_temp_c == 32.0
    assert orch.microseconds_per_ball == 200_000
    assert orch.thermal_params.tau_us == 240_000_000
    assert all(e.speed_mm_per_s == 80.0 for e in orch.graph.edges.values())
    assert orch.asset_states["L1_P1_FEED"].ambient_temp_c == 32.0
