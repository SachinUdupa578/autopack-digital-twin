"""Comprehensive Predefined What-If Scenario Library & Isolated Shadow Engine.

Supports:
1. Predefined Live Factory Scenarios (applied at safe boundaries with non-stacking lock,
   pre-scenario baseline backup, causal ground-truth -> sensor -> Twin/alarm propagation,
   and safe restore without rolling back real order history or stock postings).
2. Isolated Shadow / Counterfactual Sandbox Execution (`run_isolated_shadow` and
   `clone_live_sandbox`) without disturbing live Production or Digital Twin.
"""
from __future__ import annotations

import copy
import csv
import io
import json
import os
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..assets.registry import CANONICAL_ASSET_IDS, resolve_asset_id
from ..inventory.models import BallState
from ..orchestrator.engine import ProductionOrchestrator
from ..simulation.engine.events import SimulationEngine
from ..simulation.health.degradation import get_health_calibration


@dataclass(frozen=True)
class ScenarioDefinition:
    scenario_id: str
    name: str
    category: str  # machine | conveyor_material | sensor | inventory | scheduling_demand | recovery
    description: str
    default_target_asset: str
    allowed_targets: List[str]
    severity: str  # INFO | WARNING | ERROR | CRITICAL
    parameters: Dict[str, Any]
    duration_s: float
    onset_ramp_s: float
    safe_boundary: str
    expected_sensor_effects: str
    expected_production_effects: str
    recovery_criteria: str

    def to_dict(self) -> dict:
        return asdict(self)


_FEED_IDS = [f"L{l}_P{p}_FEED" for l in (1, 2, 3) for p in (1, 2, 3, 4)]
_PROD_CONV_IDS = [f"L{l}_PRODUCT_CONVEYOR" for l in (1, 2, 3)]
_BRANCH_IDS = [f"L{l}_BOX_BRANCH" for l in (1, 2, 3)]
_ALL_CONV_IDS = _PROD_CONV_IDS + ["MAIN_BOX_CONVEYOR"] + _BRANCH_IDS
_ALL_ASSETS = list(CANONICAL_ASSET_IDS)


SCENARIO_CATALOG: Dict[str, ScenarioDefinition] = {
    # --- Machine ---
    "machine_gradual_overheating": ScenarioDefinition(
        scenario_id="machine_gradual_overheating",
        name="Gradual Motor Overheating",
        category="machine",
        description="Reduces cooling effectiveness and raises ambient load on target motor for gradual thermal rise.",
        default_target_asset="L1_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="WARNING",
        parameters={"cooling_factor": 0.28, "ambient_boost_c": 16.0},
        duration_s=120.0,
        onset_ramp_s=15.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Motor temperature rises steadily above warning (65°C) toward error band (80°C).",
        expected_production_effects="Line derating / thermal alarm; eventual trip if unmitigated.",
        recovery_criteria="End scenario or restore cooling; motor cools below reset threshold (70°C).",
    ),
    "machine_rapid_overheating": ScenarioDefinition(
        scenario_id="machine_rapid_overheating",
        name="Rapid Motor Overheating (Trip)",
        category="machine",
        description="Simulates acute thermal runaway exceeding 95°C hard safety limit.",
        default_target_asset="L1_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="CRITICAL",
        parameters={"temperature_c": 98.0, "cooling_factor": 0.22},
        duration_s=60.0,
        onset_ramp_s=2.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="Temperature spikes >= 95°C; MOTOR_OVERHEAT & ASSET_PROTECTED_STOP CRITICAL alarms.",
        expected_production_effects="Automatic local protective stop of target machine; new work routed elsewhere.",
        recovery_criteria="Cool below 70°C, end scenario, and obtain authorized restart approval.",
    ),
    "machine_high_vibration": ScenarioDefinition(
        scenario_id="machine_high_vibration",
        name="High Vibration / Rotor Imbalance",
        category="machine",
        description="Introduces drive shaft imbalance causing elevated RMS vibration and accelerated wear.",
        default_target_asset="L2_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="CRITICAL",
        parameters={"imbalance_factor": 2.45, "mechanical_resistance": 1.45},
        duration_s=90.0,
        onset_ramp_s=5.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Vibration rises into warning/critical band (>= 7.5 mm/s); current rises slightly.",
        expected_production_effects="Degradation rate increases; critical vibration triggers automatic protection.",
        recovery_criteria="Clear imbalance via end/recovery and approve restart.",
    ),
    "machine_overcurrent": ScenarioDefinition(
        scenario_id="machine_overcurrent",
        name="Motor Overcurrent / Overload",
        category="machine",
        description="Applies excessive mechanical drag multiplying drive torque and motor current.",
        default_target_asset="L1_P1_FEED",
        allowed_targets=_ALL_ASSETS,
        severity="CRITICAL",
        parameters={"mechanical_resistance": 3.4},
        duration_s=60.0,
        onset_ramp_s=3.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="Current surges past rated/critical amps; coupled temperature rises.",
        expected_production_effects="Target asset enters protective stop; rest of factory continues safely.",
        recovery_criteria="Clear drag, restore operating baseline, approve restart.",
    ),
    "machine_worn_bearing": ScenarioDefinition(
        scenario_id="machine_worn_bearing",
        name="Worn Bearing / Drive Degradation",
        category="machine",
        description="Sets existing wear state to 52% health with elevated bearing resistance and vibration.",
        default_target_asset="L3_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="WARNING",
        parameters={"health_score": 52.0, "mechanical_resistance": 1.45, "imbalance_factor": 0.45},
        duration_s=180.0,
        onset_ramp_s=0.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Elevated baseline vibration and current under normal speed.",
        expected_production_effects="Higher predicted degradation during scheduling; planners prefer healthier lines.",
        recovery_criteria="Restore baseline or service bearing.",
    ),
    "machine_motor_unavailable": ScenarioDefinition(
        scenario_id="machine_motor_unavailable",
        name="Motor Unavailable / Offline",
        category="machine",
        description="Takes target drive motor offline safely at next idle boundary.",
        default_target_asset="L2_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="CRITICAL",
        parameters={"motor_unavailable": True},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="station_idle",
        expected_sensor_effects="Speed=0, Current=0, Fault alarm raised on target asset.",
        expected_production_effects="Blocks new assignments to target asset/line; existing orders redistribute.",
        recovery_criteria="End scenario and verify line availability.",
    ),

    # --- Conveyor / Material ---
    "conveyor_speed_deviation": ScenarioDefinition(
        scenario_id="conveyor_speed_deviation",
        name="Conveyor Speed Deviation (-30%)",
        category="conveyor_material",
        description="Belt drive runs 30% below commanded speed due to slip/voltage sag.",
        default_target_asset="L1_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_CONV_IDS,
        severity="WARNING",
        parameters={"speed_deviation_factor": 0.70},
        duration_s=90.0,
        onset_ramp_s=2.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Conveyor speed drops ~30%; vibration and current adjust causally.",
        expected_production_effects="Longer transit times and potential schedule overrun warning.",
        recovery_criteria="Restore nominal belt speed factor (1.0).",
    ),
    "conveyor_slow_belt": ScenarioDefinition(
        scenario_id="conveyor_slow_belt",
        name="Slow Conveyor Belt (40% Speed)",
        category="conveyor_material",
        description="Reduces conveyor belt speed to 40% nominal.",
        default_target_asset="MAIN_BOX_CONVEYOR",
        allowed_targets=_ALL_CONV_IDS,
        severity="WARNING",
        parameters={"speed_deviation_factor": 0.40},
        duration_s=90.0,
        onset_ramp_s=2.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Conveyor speed drops to ~20 mm/s.",
        expected_production_effects="Increased cycle times across affected routes.",
        recovery_criteria="Restore nominal speed.",
    ),
    "conveyor_unexpected_stop": ScenarioDefinition(
        scenario_id="conveyor_unexpected_stop",
        name="Unexpected Conveyor Stop",
        category="conveyor_material",
        description="Conveyor drive halts unexpectedly while active.",
        default_target_asset="L2_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_CONV_IDS,
        severity="CRITICAL",
        parameters={"motor_unavailable": True},
        duration_s=90.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="Conveyor speed drops to 0 mm/s; CONVEYOR_FAULT CRITICAL alarm.",
        expected_production_effects="Stops affected line/conveyor safely; blocks new work.",
        recovery_criteria="End scenario and approve restart.",
    ),
    "conveyor_belt_jam": ScenarioDefinition(
        scenario_id="conveyor_belt_jam",
        name="Conveyor Belt Jam",
        category="conveyor_material",
        description="Physical belt jam stalls belt, spikes locked-rotor current & vibration, and trips protection.",
        default_target_asset="L2_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_CONV_IDS,
        severity="CRITICAL",
        parameters={"jam_active": True},
        duration_s=90.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="Speed=0, Current spikes toward stall, Vibration spikes; CONVEYOR_FAULT & ASSET_PROTECTED_STOP.",
        expected_production_effects="Automatic local protection stops conveyor; escalates only if MAIN_BOX_CONVEYOR.",
        recovery_criteria="Clear jam via recovery/restore and obtain authorized restart approval.",
    ),
    "material_chute_blockage": ScenarioDefinition(
        scenario_id="material_chute_blockage",
        name="Chute Blockage",
        category="conveyor_material",
        description="Chute obstruction stops ball flow from one specific feed without stopping other feeds.",
        default_target_asset="L1_P1_FEED",
        allowed_targets=_FEED_IDS,
        severity="CRITICAL",
        parameters={"chute_blocked": True},
        duration_s=90.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="Dispenser stalls; jam_detected=1; DISPENSER_FAULT + ASSET_PROTECTED_STOP on that feed.",
        expected_production_effects="Only target feed stops; other feeds/lines continue; stock routed to healthy feeds.",
        recovery_criteria="Clear chute blockage and approve feed restart.",
    ),
    "material_misfeed_mismatch": ScenarioDefinition(
        scenario_id="material_misfeed_mismatch",
        name="Dispenser Misfeed / Optical Count Mismatch",
        category="conveyor_material",
        description="Dispenser misfeed causes optical ball counter divergence without corrupting ledger conservation.",
        default_target_asset="L1_P2_FEED",
        allowed_targets=_FEED_IDS,
        severity="ERROR",
        parameters={"misfeed_active": True},
        duration_s=60.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="DISPENSER_FAULT alarm; optical_ball_count lags dispensed count.",
        expected_production_effects="Alerts operator for feed verification.",
        recovery_criteria="Clear misfeed flag.",
    ),
    "branch_obstruction": ScenarioDefinition(
        scenario_id="branch_obstruction",
        name="Box Transfer Branch Obstruction",
        category="conveyor_material",
        description="Obstructs perpendicular box transfer branch, preventing box entry on that line.",
        default_target_asset="L2_BOX_BRANCH",
        allowed_targets=_BRANCH_IDS,
        severity="CRITICAL",
        parameters={"jam_active": True},
        duration_s=90.0,
        onset_ramp_s=0.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Branch jam detected; CONVEYOR_FAULT & ASSET_PROTECTED_STOP on branch.",
        expected_production_effects="Boxes route to healthy lines without collision.",
        recovery_criteria="Clear branch obstruction and approve restart.",
    ),
    "queue_congestion": ScenarioDefinition(
        scenario_id="queue_congestion",
        name="Route Queue Congestion",
        category="conveyor_material",
        description="Slows main conveyor & branches while injecting multiple orders to create route contention.",
        default_target_asset="MAIN_BOX_CONVEYOR",
        allowed_targets=["MAIN_BOX_CONVEYOR"],
        severity="WARNING",
        parameters={"speed_deviation_factor": 0.55, "inject_orders": 4},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Lower conveyor speeds across main & branches; higher box occupancy.",
        expected_production_effects="Boxes queue safely at junctions with zero collisions.",
        recovery_criteria="Restore nominal speeds as backlog clears.",
    ),

    # --- Sensor ---
    "sensor_increasing_delay": ScenarioDefinition(
        scenario_id="sensor_increasing_delay",
        name="Sensor Delay (>6s Stale)",
        category="sensor",
        description="Introduces 6.5s telemetry delay on target asset without altering ground truth.",
        default_target_asset="L1_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="WARNING",
        parameters={"delay_s": 6.5},
        duration_s=60.0,
        onset_ramp_s=1.0,
        safe_boundary="immediate_sensor_boundary",
        expected_sensor_effects="Telemetry status=STALE; SENSOR_TIMEOUT alarm raised; Digital Twin shows STALE.",
        expected_production_effects="Ground-truth production continues unaffected.",
        recovery_criteria="Restore sensor link.",
    ),
    "sensor_disconnection": ScenarioDefinition(
        scenario_id="sensor_disconnection",
        name="Sensor Disconnection (Dropout)",
        category="sensor",
        description="Disconnects virtual sensor telemetry for target asset (values become None/DROPOUT).",
        default_target_asset="L1_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="WARNING",
        parameters={"disconnected": True},
        duration_s=60.0,
        onset_ramp_s=0.0,
        safe_boundary="immediate_sensor_boundary",
        expected_sensor_effects="Values report None with quality=DROPOUT; Twin marks SENSOR_LOST; SENSOR_TIMEOUT alarm.",
        expected_production_effects="Twin honestly refuses to display fake ground truth.",
        recovery_criteria="Restore sensor link.",
    ),
    "sensor_stuck_value": ScenarioDefinition(
        scenario_id="sensor_stuck_value",
        name="Stuck Sensor Value",
        category="sensor",
        description="Freezes sensor readings at last value while ground truth continues evolving.",
        default_target_asset="L2_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="WARNING",
        parameters={"stuck": True},
        duration_s=60.0,
        onset_ramp_s=0.0,
        safe_boundary="immediate_sensor_boundary",
        expected_sensor_effects="Channel quality=STUCK; Twin displays STALE/UNCERTAIN.",
        expected_production_effects="Production unaffected; Twin flags stale sensor.",
        recovery_criteria="Restore sensor link.",
    ),
    "sensor_calibration_drift": ScenarioDefinition(
        scenario_id="sensor_calibration_drift",
        name="Sensor Calibration Drift",
        category="sensor",
        description="Applies progressive bias drift (+8.0 units + 0.15/s) to observed temperature/vibration.",
        default_target_asset="L3_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="WARNING",
        parameters={"drift_offset": 8.0, "drift_rate_per_s": 0.15},
        duration_s=60.0,
        onset_ramp_s=5.0,
        safe_boundary="immediate_sensor_boundary",
        expected_sensor_effects="Observed readings drift above ground truth; quality=DRIFTED; Twin marks UNCERTAIN.",
        expected_production_effects="Ground truth undamaged.",
        recovery_criteria="Recalibrate/restore sensor.",
    ),
    "sensor_noisy_measurement": ScenarioDefinition(
        scenario_id="sensor_noisy_measurement",
        name="Noisy Sensor Measurement (4× σ)",
        category="sensor",
        description="Amplifies sensor observation noise 4× without creating underlying physical wear.",
        default_target_asset="L1_P1_FEED",
        allowed_targets=_ALL_ASSETS,
        severity="INFO",
        parameters={"noise_multiplier": 4.0},
        duration_s=60.0,
        onset_ramp_s=0.0,
        safe_boundary="immediate_sensor_boundary",
        expected_sensor_effects="Higher variance in observed sensor graphs; ground truth health unchanged.",
        expected_production_effects="Hysteresis prevents alarm storms.",
        recovery_criteria="Restore nominal noise profile.",
    ),
    "sensor_intermittent_dropout": ScenarioDefinition(
        scenario_id="sensor_intermittent_dropout",
        name="Intermittent Sensor Dropout",
        category="sensor",
        description="Drops 45% of sensor samples randomly with None/DROPOUT markers.",
        default_target_asset="MAIN_BOX_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="WARNING",
        parameters={"intermittent_dropout_prob": 0.45},
        duration_s=60.0,
        onset_ramp_s=0.0,
        safe_boundary="immediate_sensor_boundary",
        expected_sensor_effects="Intermittent gaps (None / DROPOUT) in history and live stream.",
        expected_production_effects="Twin flags box uncertainty during dropouts.",
        recovery_criteria="Restore sensor link.",
    ),

    # --- Inventory ---
    "inventory_low_hopper": ScenarioDefinition(
        scenario_id="inventory_low_hopper",
        name="Low Hopper (< 20%)",
        category="inventory",
        description="Places scenario hold on target hopper leaving ~15% available balls.",
        default_target_asset="L1_P1_FEED",
        allowed_targets=_FEED_IDS,
        severity="WARNING",
        parameters={"target_fill_pct": 0.15},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="hopper_fill_pct ~15%; HOPPER_LOW WARNING alarm.",
        expected_production_effects="100% ball conservation preserved; planners prefer fuller lines.",
        recovery_criteria="End scenario to release scenario hold.",
    ),
    "inventory_critical_hopper": ScenarioDefinition(
        scenario_id="inventory_critical_hopper",
        name="Critical Hopper (< 10%)",
        category="inventory",
        description="Places scenario hold on target hopper leaving ~6% available balls.",
        default_target_asset="L1_P1_FEED",
        allowed_targets=_FEED_IDS,
        severity="CRITICAL",
        parameters={"target_fill_pct": 0.06},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="hopper_fill_pct ~6%; HOPPER_CRITICAL CRITICAL alarm (5s beep).",
        expected_production_effects="Planners avoid near-empty feed and split orders across lines.",
        recovery_criteria="End scenario to release scenario hold.",
    ),
    "inventory_empty_hopper": ScenarioDefinition(
        scenario_id="inventory_empty_hopper",
        name="Empty Hopper (0% Available)",
        category="inventory",
        description="Places scenario hold on all available balls in target feed hopper (0 available).",
        default_target_asset="L1_P1_FEED",
        allowed_targets=_FEED_IDS,
        severity="CRITICAL",
        parameters={"target_fill_pct": 0.0},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="hopper_level=0, HOPPER_CRITICAL alarm.",
        expected_production_effects="Orders automatically route that SKU to Line 2 or Line 3.",
        recovery_criteria="End scenario to release scenario hold.",
    ),
    "inventory_uneven_consumption": ScenarioDefinition(
        scenario_id="inventory_uneven_consumption",
        name="Uneven Hopper Consumption",
        category="inventory",
        description="Drains Line 1 P1/P2 feeds unevenly while leaving Line 2/3 full to test multi-line balancing.",
        default_target_asset="L1_P1_FEED",
        allowed_targets=_FEED_IDS,
        severity="CRITICAL",
        parameters={"multi_feed_deplete": {"L1_P1_FEED": 0.08, "L1_P2_FEED": 0.16}},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="Line 1 P1 CRITICAL, Line 1 P2 LOW.",
        expected_production_effects="Boxes visit multiple lines sequentially as needed.",
        recovery_criteria="End scenario to release scenario holds.",
    ),

    # --- Scheduling / Demand ---
    "demand_rush_order_arrival": ScenarioDefinition(
        scenario_id="demand_rush_order_arrival",
        name="Rush Order Arrival",
        category="scheduling_demand",
        description="Injects a high-priority rush order with a tight deadline into the active queue.",
        default_target_asset="MAIN_BOX_CONVEYOR",
        allowed_targets=["MAIN_BOX_CONVEYOR"],
        severity="INFO",
        parameters={"order_count": 1, "order_type": "rush", "items": {"P1": 15, "P2": 15, "P3": 10, "P4": 10}},
        duration_s=60.0,
        onset_ramp_s=0.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Higher conveyor/dispenser duty; possible SCHEDULE_OVERRUN if delayed.",
        expected_production_effects="Tests rush priority dispatch.",
        recovery_criteria="Order completes naturally; real order record retained.",
    ),
    "demand_spike": ScenarioDefinition(
        scenario_id="demand_spike",
        name="Demand Spike (6 Orders)",
        category="scheduling_demand",
        description="Submits 6 simultaneous mixed orders saturating the 6-box fleet.",
        default_target_asset="MAIN_BOX_CONVEYOR",
        allowed_targets=["MAIN_BOX_CONVEYOR"],
        severity="WARNING",
        parameters={"order_count": 6, "order_type": "rush", "items": {"P1": 8, "P2": 8, "P3": 8, "P4": 8}},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="All 6 boxes active; elevated thermal/current load across all 3 lines.",
        expected_production_effects="Tests full 6-box fleet concurrency without collision.",
        recovery_criteria="Orders complete naturally.",
    ),
    "demand_multiple_simultaneous": ScenarioDefinition(
        scenario_id="demand_multiple_simultaneous",
        name="Multiple Simultaneous Orders (4 Standard)",
        category="scheduling_demand",
        description="Injects 4 simultaneous standard orders across SKUs.",
        default_target_asset="MAIN_BOX_CONVEYOR",
        allowed_targets=["MAIN_BOX_CONVEYOR"],
        severity="INFO",
        parameters={"order_count": 4, "order_type": "standard", "items": {"P1": 5, "P2": 10, "P3": 5, "P4": 10}},
        duration_s=90.0,
        onset_ramp_s=0.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Multi-line parallel loading.",
        expected_production_effects="Validates conflict-free junction & branch scheduling.",
        recovery_criteria="Orders complete naturally.",
    ),
    "scheduling_line_unavailable": ScenarioDefinition(
        scenario_id="scheduling_line_unavailable",
        name="One Production Line Unavailable",
        category="scheduling_demand",
        description="Marks target line conveyor unavailable so schedulers route around it.",
        default_target_asset="L2_PRODUCT_CONVEYOR",
        allowed_targets=_PROD_CONV_IDS,
        severity="CRITICAL",
        parameters={"motor_unavailable": True},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="station_idle",
        expected_sensor_effects="Target line speed=0, CONVEYOR_FAULT alarm.",
        expected_production_effects="Remaining two lines absorb all orders.",
        recovery_criteria="End scenario to restore line availability.",
    ),
    "scheduling_feed_unavailable": ScenarioDefinition(
        scenario_id="scheduling_feed_unavailable",
        name="One Product Feed Unavailable",
        category="scheduling_demand",
        description="Disables one feed unit while the other 3 feeds on that line remain active.",
        default_target_asset="L1_P3_FEED",
        allowed_targets=_FEED_IDS,
        severity="ERROR",
        parameters={"motor_unavailable": True},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="DISPENSER_FAULT on target feed only.",
        expected_production_effects="Orders requiring that SKU visit another line; other SKUs still use this line.",
        recovery_criteria="End scenario to restore feed.",
    ),
    "scheduling_extended_dispensing": ScenarioDefinition(
        scenario_id="scheduling_extended_dispensing",
        name="Extended Dispensing Time (3 balls/s)",
        category="scheduling_demand",
        description="Reduces dispensing rate from 10 balls/s to 3 balls/s.",
        default_target_asset="L1_P1_FEED",
        allowed_targets=_ALL_ASSETS,
        severity="WARNING",
        parameters={"dispense_rate_balls_per_s": 3.0},
        duration_s=120.0,
        onset_ramp_s=0.0,
        safe_boundary="between_ball_dispenses",
        expected_sensor_effects="dispenser_rate ~3.0 balls/s; longer station dwell time.",
        expected_production_effects="Increases makespan and may trigger SCHEDULE_OVERRUN on rush orders.",
        recovery_criteria="Restore nominal dispense rate.",
    ),

    # --- Recovery ---
    "recovery_machine_restored_pending_approval": ScenarioDefinition(
        scenario_id="recovery_machine_restored_pending_approval",
        name="Machine Fault Cleared (Pending Approval)",
        category="recovery",
        description="Clears underlying jam/resistance/overheat fault and sets asset to RESTORED_PENDING_APPROVAL.",
        default_target_asset="L2_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="INFO",
        parameters={"recovery_action": "clear_fault_pending_approval"},
        duration_s=0.0,
        onset_ramp_s=0.0,
        safe_boundary="immediate_safe_recovery",
        expected_sensor_effects="Physical jam/resistance cleared; asset remains stopped until authorized approval.",
        expected_production_effects="Awaits operator/admin restart approval.",
        recovery_criteria="Admin/operator executes approve-restart.",
    ),
    "recovery_sensor_restored": ScenarioDefinition(
        scenario_id="recovery_sensor_restored",
        name="Sensor Link Restored",
        category="recovery",
        description="Restores virtual sensor connections, clears delay/stuck/drift/dropout faults.",
        default_target_asset="L1_PRODUCT_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="INFO",
        parameters={"recovery_action": "clear_sensor_faults"},
        duration_s=0.0,
        onset_ramp_s=0.0,
        safe_boundary="immediate_safe_recovery",
        expected_sensor_effects="Sensors return to FRESH quality; Twin exits STALE/SENSOR_LOST.",
        expected_production_effects="SENSOR_TIMEOUT alarm auto-clears.",
        recovery_criteria="Completed immediately.",
    ),
    "recovery_route_cleared": ScenarioDefinition(
        scenario_id="recovery_route_cleared",
        name="Route / Branch Obstruction Cleared",
        category="recovery",
        description="Clears branch/conveyor obstruction and prepares branch for restart approval.",
        default_target_asset="L2_BOX_BRANCH",
        allowed_targets=_ALL_CONV_IDS,
        severity="INFO",
        parameters={"recovery_action": "clear_route_obstruction"},
        duration_s=0.0,
        onset_ramp_s=0.0,
        safe_boundary="immediate_safe_recovery",
        expected_sensor_effects="jam_detected resets to 0.",
        expected_production_effects="Branch ready for restart approval.",
        recovery_criteria="Completed upon restart approval.",
    ),
    "recovery_reassign_unfinished": ScenarioDefinition(
        scenario_id="recovery_reassign_unfinished",
        name="Reassign Unfinished Quantity",
        category="recovery",
        description="Re-evaluates pending/unallocated quantities onto currently healthy lines.",
        default_target_asset="MAIN_BOX_CONVEYOR",
        allowed_targets=_ALL_ASSETS,
        severity="INFO",
        parameters={"recovery_action": "reassign_unfinished"},
        duration_s=0.0,
        onset_ramp_s=0.0,
        safe_boundary="next_simulation_tick",
        expected_sensor_effects="Healthy lines pick up pending workload.",
        expected_production_effects="Minimizes order stall during localized machine outage.",
        recovery_criteria="Pending orders re-dispatched.",
    ),
}


class LiveScenarioController:
    """Applies predefined scenarios safely to the live simulated factory with non-stacking & restore."""

    def __init__(self) -> None:
        self.active_scenario: Optional[Dict[str, Any]] = None
        self._baseline_backup: Optional[Dict[str, Any]] = None
        self.audit_log: List[Dict[str, Any]] = []

    def list_catalog(self) -> List[dict]:
        return [SCENARIO_CATALOG[k].to_dict() for k in SCENARIO_CATALOG]

    def get_status(self) -> dict:
        return {
            "active_scenario": self.active_scenario,
            "has_active": self.active_scenario is not None,
            "audit_log": list(reversed(self.audit_log[-50:])),
        }

    def _record_audit(
        self,
        scenario_id: str,
        target_asset_id: Optional[str],
        phase: str,
        severity: str,
        details: dict,
        actor_id: str,
        actor_role: str,
        db_path: Optional[str] = None,
    ) -> dict:
        entry = {
            "audit_id": f"scenaud-{uuid.uuid4().hex[:10]}",
            "scenario_id": scenario_id,
            "target_asset_id": target_asset_id,
            "phase": phase,
            "severity": severity,
            "details": details,
            "actor_id": actor_id,
            "actor_role": actor_role,
            "created_at": time.time(),
        }
        self.audit_log.append(entry)
        if db_path and Path(db_path).exists():
            try:
                conn = sqlite3.connect(db_path)
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(
                    """INSERT INTO scenario_audit_log
                       (audit_id, scenario_id, target_asset_id, phase, severity, details_json, actor_id, actor_role, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        entry["audit_id"],
                        scenario_id,
                        target_asset_id,
                        phase,
                        severity,
                        json.dumps(details),
                        actor_id,
                        actor_role,
                        int(entry["created_at"] * 1000),
                    ),
                )
                conn.commit()
                conn.close()
            except Exception:
                pass
        return entry

    def apply_live_scenario(
        self,
        scenario_id: str,
        orchestrator: ProductionOrchestrator,
        ingestion_service: Any,
        target_asset_id: Optional[str] = None,
        actor_id: str = "operator",
        actor_role: str = "operator",
        defer_demand_to_coordinator: bool = False,
    ) -> dict:
        defn = SCENARIO_CATALOG.get(scenario_id)
        if not defn:
            raise ValueError(f"Unknown scenario '{scenario_id}'")

        target = resolve_asset_id(target_asset_id) if target_asset_id else defn.default_target_asset
        if not target or target not in defn.allowed_targets:
            target = defn.default_target_asset

        # Recovery scenarios can execute while a fault scenario is active
        if defn.category == "recovery":
            return self._apply_recovery(defn, target, orchestrator, ingestion_service, actor_id, actor_role)

        # Non-stacking rule: prevent activating a second overlapping live scenario
        if self.active_scenario is not None:
            raise RuntimeError(
                f"Scenario stacking prevented: '{self.active_scenario['scenario_id']}' is already active. "
                f"End/restore it before applying '{scenario_id}'."
            )

        # Ensure orphaned faults from a previous crashed/restarted session are never baked into _baseline_backup
        if getattr(orchestrator, "_active_live_scenario", None) is None and hasattr(orchestrator, "recover_all_orphaned_faults"):
            orchestrator.recover_all_orphaned_faults(reset_temps=True, persist=False)

        # Capture pre-scenario baseline operating parameters (NEVER order history or real stock postings)
        self._baseline_backup = {
            "ambient_temp_c": orchestrator.ambient_temp_c,
            "dispense_rate_balls_per_s": orchestrator.dispense_rate_balls_per_s,
            "nominal_conveyor_speed_mm_s": orchestrator.nominal_conveyor_speed_mm_s,
            "main_conveyor_speed_mm_s": orchestrator.main_conveyor_speed_mm_s,
            "line_conveyor_speeds_mm_s": dict(orchestrator.line_conveyor_speeds_mm_s),
            "edge_speeds": {eid: e.speed_mm_per_s for eid, e in orchestrator.graph.edges.items()},
            "unavailable_lines": sorted(orchestrator.unavailable_lines),
            "assets": {
                aid: {
                    "ambient_temp_c": gt.ambient_temp_c,
                    "cooling_factor": gt.cooling_factor,
                    "mechanical_resistance": gt.mechanical_resistance,
                    "imbalance_factor": gt.imbalance_factor,
                    "speed_deviation_factor": gt.speed_deviation_factor,
                    "jam_active": gt.jam_active,
                    "chute_blocked": gt.chute_blocked,
                    "misfeed_active": gt.misfeed_active,
                    "motor_unavailable": gt.motor_unavailable,
                    "temperature_c": gt.temperature_c,
                    "vibration_mms": gt.vibration_mms,
                    "current_amps": gt.current_amps,
                    "health_score": gt.health_score,
                    "continuous_run_s": gt.continuous_run_s,
                    "latched_critical_metrics": dict(gt.latched_critical_metrics),
                    "protected_stopped": gt.protected_stopped,
                    "protection_reason": gt.protection_reason,
                    "diagnosis": gt.diagnosis,
                    "recommended_recovery": gt.recommended_recovery,
                    "escalated_zone": gt.escalated_zone,
                    "fault_state": gt.fault_state,
                    "scenario_warning": gt.scenario_warning,
                    "scenario_warning_reason": gt.scenario_warning_reason,
                }
                for aid, gt in orchestrator.asset_states.items()
            },
        }

        params = defn.parameters
        gt = orchestrator.asset_states[target]

        # Apply to Ground Truth (for physical/inventory/demand scenarios) or Sensor Model (for sensor scenarios)
        if defn.category == "sensor":
            ingestion_service.set_sensor_fault(
                target,
                delay_s=float(params.get("delay_s", 0.0)),
                disconnected=bool(params.get("disconnected", False)),
                stuck=bool(params.get("stuck", False)),
                drift_offset=float(params.get("drift_offset", 0.0)),
                drift_rate_per_s=float(params.get("drift_rate_per_s", 0.0)),
                noise_multiplier=float(params.get("noise_multiplier", 1.0)),
                intermittent_dropout_prob=float(params.get("intermittent_dropout_prob", 0.0)),
            )
        else:
            if "cooling_factor" in params:
                gt.cooling_factor = float(params["cooling_factor"])
            if "ambient_boost_c" in params:
                gt.ambient_temp_c = gt.ambient_temp_c + float(params["ambient_boost_c"])
                if gt.cooling_factor < 0.5 and "temperature_c" not in params:
                    gt.temperature_c = max(gt.temperature_c, 67.0)
            if "temperature_c" in params:
                gt.temperature_c = float(params["temperature_c"])
            if "imbalance_factor" in params:
                gt.imbalance_factor = float(params["imbalance_factor"])
            if "mechanical_resistance" in params:
                gt.mechanical_resistance = float(params["mechanical_resistance"])
            if "health_score" in params:
                gt.health_score = float(params["health_score"])
            if "speed_deviation_factor" in params:
                factor = float(params["speed_deviation_factor"])
                gt.speed_deviation_factor = factor
                if target == "MAIN_BOX_CONVEYOR":
                    main_spd = max(5.0, orchestrator.main_conveyor_speed_mm_s * factor)
                    orchestrator.main_conveyor_speed_mm_s = main_spd
                    for edge in orchestrator.graph.edges.values():
                        if edge.edge_type.value == "main_conveyor":
                            edge.speed_mm_per_s = main_spd
                    if scenario_id == "queue_congestion":
                        for ln in (1, 2, 3):
                            br = orchestrator.asset_states.get(f"L{ln}_BOX_BRANCH")
                            if br:
                                br.speed_deviation_factor = factor
                elif gt.asset_type == "production_conveyor" and gt.line_number:
                    orchestrator.line_conveyor_speeds_mm_s[gt.line_number] = max(
                        5.0, orchestrator.line_conveyor_speeds_mm_s.get(gt.line_number, orchestrator.nominal_conveyor_speed_mm_s) * factor
                    )
            if params.get("jam_active"):
                gt.jam_active = True
            if params.get("chute_blocked"):
                gt.chute_blocked = True
            if params.get("misfeed_active"):
                gt.misfeed_active = True
            if params.get("motor_unavailable"):
                gt.motor_unavailable = True
                if gt.asset_type in ("production_conveyor", "transfer_branch") and gt.line_number:
                    orchestrator.unavailable_lines.add(gt.line_number)

            # Latch faulted telemetry metrics strictly in the Critical zone while critical scenario is active
            if defn.severity == "CRITICAL":
                if gt.asset_type in ("production_conveyor", "transfer_branch") and gt.line_number:
                    orchestrator.unavailable_lines.add(gt.line_number)
                ac = get_health_calibration().asset_classes.get(gt.asset_type)
                if ac:
                    t_thr = ac.thresholds.get("temperature_c")
                    v_thr = ac.thresholds.get("vibration_mms")
                    c_thr = ac.thresholds.get("current_amps")
                    if t_thr and ("temperature_c" in params and float(params["temperature_c"]) >= t_thr.critical):
                        gt.latched_critical_metrics["temperature_c"] = max(t_thr.critical + 3.0, float(params["temperature_c"]))
                    if v_thr and (
                        scenario_id == "machine_high_vibration"
                        or ("imbalance_factor" in params and float(params["imbalance_factor"]) >= 1.5)
                        or params.get("jam_active")
                    ):
                        gt.latched_critical_metrics["vibration_mms"] = v_thr.critical * (1.12 if scenario_id == "machine_high_vibration" else 1.08)
                    if c_thr and (
                        scenario_id == "machine_overcurrent"
                        or ("mechanical_resistance" in params and float(params["mechanical_resistance"]) >= 2.5)
                        or params.get("jam_active")
                        or params.get("chute_blocked")
                    ):
                        gt.latched_critical_metrics["current_amps"] = c_thr.critical * 1.10
            if "dispense_rate_balls_per_s" in params:
                drate = float(params["dispense_rate_balls_per_s"])
                orchestrator.apply_operating_conditions({
                    "dispense_rate_balls_per_s": drate
                })
                if drate < 5.0:
                    gt.scenario_warning = True
                    gt.scenario_warning_reason = defn.name
            if defn.severity == "WARNING" and scenario_id in ("demand_spike", "queue_congestion"):
                gt.scenario_warning = True
                gt.scenario_warning_reason = defn.name

            # Inventory holds (tagged with scenario ID so restore never touches real order postings)
            if "target_fill_pct" in params:
                self._apply_hopper_scenario_hold(orchestrator, scenario_id, target, float(params["target_fill_pct"]))
            if "multi_feed_deplete" in params:
                for fid, pct in params["multi_feed_deplete"].items():
                    self._apply_hopper_scenario_hold(orchestrator, scenario_id, fid, float(pct))

            # Demand / synthetic orders injected into simulation queue (or deferred to Twin-first gate)
            deferred_orders = []
            order_cnt = int(params.get("order_count") or params.get("inject_orders") or 0)
            if order_cnt > 0:
                otype = str(params.get("order_type", "standard"))
                items = dict(params.get("items", {"P1": 5, "P2": 5}))
                base_tick = orchestrator.sim.sim_tick_us
                deadline_delta = 12_000_000 if otype == "rush" else 30_000_000
                if defer_demand_to_coordinator:
                    from ..agents.plan_contracts import PlanningOrderSpec
                    for idx in range(order_cnt):
                        oid = f"scen-{scenario_id[:8]}-{int(time.time()*1000)%100000}-{idx+1}"
                        deferred_orders.append(
                            PlanningOrderSpec(
                                order_id=oid,
                                customer_id="scenario-load",
                                items=dict(items),
                                order_type=otype,
                                created_at_us=base_tick + idx * 1000,
                                deadline_us=base_tick + deadline_delta,
                            )
                        )
                else:
                    for idx in range(order_cnt):
                        oid = f"scen-{scenario_id[:8]}-{int(time.time()*1000)%100000}-{idx+1}"
                        orchestrator.submit_order(
                            order_id=oid,
                            customer_id="scenario-load",
                            items=items,
                            order_type=otype,
                            deadline_us=base_tick + deadline_delta,
                        )

            # Immediately step physics by a small 0.1s boundary step so causal sensor/protection effects register
            if orchestrator.sim.is_paused:
                orchestrator._sync_and_step_asset_physics()
            else:
                orchestrator.advance(100_000)

        # Refresh sensor observations & Twin immediately
        ingestion_service.refresh(orchestrator=orchestrator, force=True)

        self.active_scenario = {
            "scenario_id": defn.scenario_id,
            "name": defn.name,
            "category": defn.category,
            "target_asset_id": target,
            "severity": defn.severity,
            "safe_boundary": defn.safe_boundary,
            "activated_at": time.time(),
            "activated_by": actor_id,
            "expected_sensor_effects": defn.expected_sensor_effects,
            "expected_production_effects": defn.expected_production_effects,
        }
        orchestrator._active_live_scenario = dict(self.active_scenario)

        audit = self._record_audit(
            defn.scenario_id, target, "ACTIVATED", defn.severity,
            {"parameters": params, "safe_boundary": defn.safe_boundary},
            actor_id, actor_role, db_path=orchestrator.db_path,
        )
        res_out = {"ok": True, "active_scenario": self.active_scenario, "audit": audit}
        if defn.category != "sensor" and deferred_orders:
            res_out["deferred_orders"] = deferred_orders
        return res_out

    def _apply_hopper_scenario_hold(
        self,
        orchestrator: ProductionOrchestrator,
        scenario_id: str,
        feed_asset_id: str,
        target_fill_pct: float,
    ) -> None:
        gt = orchestrator.asset_states.get(feed_asset_id)
        if not gt or gt.line_number is None or gt.position_index is None:
            return
        hid = f"hopper-L{gt.line_number}-P{gt.position_index}"
        avail = list(orchestrator.ledger.available_in_hopper(hid))
        cap = gt.hopper_capacity or 294
        desired_avail = max(0, int(round(cap * target_fill_pct)))
        to_hold = max(0, len(avail) - desired_avail)
        hold_key = f"SCEN_HOLD:{scenario_id}"
        for ball in avail[:to_hold]:
            ball.state = BallState.RESERVED
            ball.reservation_id = hold_key
            ball.updated_at_us = orchestrator.sim.sim_tick_us

    def _apply_recovery(
        self,
        defn: ScenarioDefinition,
        target: str,
        orchestrator: ProductionOrchestrator,
        ingestion_service: Any,
        actor_id: str,
        actor_role: str,
    ) -> dict:
        action = defn.parameters.get("recovery_action")
        gt = orchestrator.asset_states.get(target)
        if action == "clear_sensor_faults":
            ingestion_service.clear_sensor_fault(target)
        elif action in ("clear_fault_pending_approval", "clear_route_obstruction") and gt:
            gt.jam_active = False
            gt.chute_blocked = False
            gt.misfeed_active = False
            gt.motor_unavailable = False
            gt.cooling_factor = 1.0
            gt.mechanical_resistance = 1.0
            gt.imbalance_factor = 0.0
            gt.speed_deviation_factor = 1.0
            gt.scenario_warning = False
            gt.scenario_warning_reason = None
            gt.latched_critical_metrics.clear()
            gt.temperature_c = min(gt.temperature_c, 45.0)
            if gt.protected_stopped:
                gt.fault_state = "RESTORED_PENDING_APPROVAL"
            else:
                gt.fault_state = "NORMAL"
                if gt.line_number is not None:
                    ln = gt.line_number
                    pc = orchestrator.asset_states.get(f"L{ln}_PRODUCT_CONVEYOR")
                    br = orchestrator.asset_states.get(f"L{ln}_BOX_BRANCH")
                    if (pc and not pc.protected_stopped and not pc.motor_unavailable) and (br and not br.protected_stopped and not br.motor_unavailable):
                        orchestrator.unavailable_lines.discard(ln)
            orchestrator._active_live_scenario = None
        elif action == "reassign_unfinished":
            if orchestrator.pending_batches:
                from ..simulation.engine.events import EventPriority
                orchestrator.sim.schedule(
                    tick_us=orchestrator.sim.sim_tick_us,
                    priority=EventPriority.AGENT_DECISION,
                    event_type="ORCHESTRATOR_DISPATCH_BATCH",
                    payload={"reason": "recovery_reassign_unfinished"},
                )
                orchestrator.advance(100_000)

        ingestion_service.refresh(orchestrator=orchestrator, force=True)
        audit = self._record_audit(
            defn.scenario_id, target, "RECOVERY_APPLIED", defn.severity,
            {"recovery_action": action},
            actor_id, actor_role, db_path=orchestrator.db_path,
        )
        return {"ok": True, "recovery_applied": defn.scenario_id, "target": target, "audit": audit}

    def restore_live_scenario(
        self,
        orchestrator: ProductionOrchestrator,
        ingestion_service: Any,
        actor_id: str = "operator",
        actor_role: str = "operator",
    ) -> dict:
        """Safely end active scenario and restore saved pre-scenario parameters without rolling back orders/stock."""
        scen = self.active_scenario
        scen_id = scen["scenario_id"] if scen else "orphaned_recovery"
        target = scen["target_asset_id"] if scen else "ALL"
        hold_key = f"SCEN_HOLD:{scen_id}"

        # Release ONLY synthetic scenario inventory holds (never touch real orders or delivered stock)
        for ball in orchestrator.ledger._balls.values():
            if ball.state == BallState.RESERVED and ball.reservation_id and (
                ball.reservation_id == hold_key or (scen is None and str(ball.reservation_id).startswith("SCEN_HOLD:"))
            ):
                ball.state = BallState.AVAILABLE
                ball.reservation_id = None
                ball.updated_at_us = orchestrator.sim.sim_tick_us

        # Clear sensor faults
        ingestion_service.clear_sensor_fault()

        # Restore saved baseline parameters, or force-reset all assets to healthy nominal baselines
        if scen is not None and self._baseline_backup:
            bkp = self._baseline_backup
            orchestrator.apply_operating_conditions({
                "ambient_temperature_c": bkp["ambient_temp_c"],
                "dispense_rate_balls_per_s": bkp["dispense_rate_balls_per_s"],
                "conveyor_speed_mm_per_s": bkp["nominal_conveyor_speed_mm_s"],
            })
            if "main_conveyor_speed_mm_s" in bkp:
                orchestrator.main_conveyor_speed_mm_s = bkp["main_conveyor_speed_mm_s"]
            if "line_conveyor_speeds_mm_s" in bkp:
                orchestrator.line_conveyor_speeds_mm_s = dict(bkp["line_conveyor_speeds_mm_s"])
            for eid, spd in bkp.get("edge_speeds", {}).items():
                if eid in orchestrator.graph.edges:
                    orchestrator.graph.edges[eid].speed_mm_per_s = spd
            orchestrator.unavailable_lines = set(bkp["unavailable_lines"])
            cal_all = get_health_calibration()
            for aid, abkp in bkp.get("assets", {}).items():
                gt = orchestrator.asset_states.get(aid)
                if not gt:
                    continue
                gt.ambient_temp_c = abkp["ambient_temp_c"]
                gt.cooling_factor = abkp["cooling_factor"]
                gt.mechanical_resistance = abkp["mechanical_resistance"]
                gt.imbalance_factor = abkp["imbalance_factor"]
                gt.speed_deviation_factor = abkp["speed_deviation_factor"]
                gt.jam_active = abkp["jam_active"]
                gt.chute_blocked = abkp["chute_blocked"]
                gt.misfeed_active = abkp["misfeed_active"]
                gt.motor_unavailable = abkp["motor_unavailable"]
                gt.latched_critical_metrics = dict(abkp.get("latched_critical_metrics", {}))
                gt.continuous_run_s = float(abkp.get("continuous_run_s", gt.continuous_run_s))

                ac = cal_all.asset_classes.get(gt.asset_type)
                t_thr = ac.thresholds.get("temperature_c") if ac else None
                v_thr = ac.thresholds.get("vibration_mms") if ac else None
                c_thr = ac.thresholds.get("current_amps") if ac else None

                abkp_temp = float(abkp.get("temperature_c", abkp["ambient_temp_c"]))
                abkp_vib = float(abkp.get("vibration_mms", 0.05))
                abkp_curr = float(abkp.get("current_amps", 0.0))

                # Release latched faults safely below warning/reset thresholds so alarms clear
                # while elevated readings smoothly decay back toward nominal baseline.
                if t_thr and gt.temperature_c >= t_thr.warning:
                    gt.temperature_c = min(gt.temperature_c, max(abkp_temp, t_thr.warning - 4.0))
                else:
                    gt.temperature_c = abkp_temp

                if v_thr and gt.vibration_mms >= v_thr.warning:
                    gt.vibration_mms = min(gt.vibration_mms, max(abkp_vib, v_thr.reset * 0.80))
                else:
                    gt.vibration_mms = abkp_vib

                if c_thr and gt.current_amps >= c_thr.warning:
                    gt.current_amps = min(gt.current_amps, max(abkp_curr, c_thr.reset * 0.75))
                else:
                    gt.current_amps = abkp_curr

                gt.health_score = abkp.get("health_score", gt.health_score)
                gt.protected_stopped = bool(abkp.get("protected_stopped", False))
                gt.protection_reason = abkp.get("protection_reason")
                gt.diagnosis = abkp.get("diagnosis")
                gt.recommended_recovery = abkp.get("recommended_recovery")
                gt.escalated_zone = abkp.get("escalated_zone")
                gt.fault_state = abkp.get("fault_state", "NORMAL")
                gt.scenario_warning = bool(abkp.get("scenario_warning", False))
                gt.scenario_warning_reason = abkp.get("scenario_warning_reason")
            for ln in (1, 2, 3):
                if ln not in orchestrator.unavailable_lines:
                    orchestrator.thermal_states[ln].tripped = False
        else:
            for gt in orchestrator.asset_states.values():
                gt.cooling_factor = 1.0
                gt.mechanical_resistance = 1.0
                gt.imbalance_factor = 0.0
                gt.speed_deviation_factor = 1.0
                gt.jam_active = False
                gt.chute_blocked = False
                gt.misfeed_active = False
                gt.motor_unavailable = False
                gt.latched_critical_metrics.clear()
                gt.scenario_warning = False
                gt.scenario_warning_reason = None
                gt.protected_stopped = False
                gt.restart_approved = False
                gt.protection_reason = None
                gt.diagnosis = None
                gt.recommended_recovery = None
                gt.escalated_zone = None
                gt.fault_state = "NORMAL"
                gt.continuous_run_s = 0.0
                gt.temperature_c = float(gt.ambient_temp_c)
                gt.vibration_mms = 0.05
                gt.current_amps = 0.0
                if gt.health_score < 85.0:
                    gt.health_score = 100.0
            orchestrator.unavailable_lines.clear()
            for ln in (1, 2, 3):
                ts = orchestrator.thermal_states[ln]
                ts.tripped = False
                ts.derated = False
                ts.t_motor_mdeg = ts.t_ambient_mdeg
            orchestrator.apply_operating_conditions({
                "dispense_rate_balls_per_s": 10.0,
                "conveyor_speed_mm_per_s": 50.0,
            })
            orchestrator.main_conveyor_speed_mm_s = 60.0
            for edge in orchestrator.graph.edges.values():
                if edge.edge_type.value == "main_conveyor":
                    edge.speed_mm_per_s = 60.0

        orchestrator._active_live_scenario = None
        if orchestrator.sim.is_paused:
            orchestrator._sync_and_step_asset_physics()
        else:
            orchestrator.advance(100_000)
        ingestion_service.refresh(orchestrator=orchestrator, force=True)

        try:
            from ..alarms.service import get_alarm_service
            alarm_svc = get_alarm_service()
            alarm_svc.clear_fault_alarms(orchestrator.db_path)
            alarm_svc.check_conditions(orchestrator, ingestion_service=ingestion_service)
        except Exception:
            pass

        if orchestrator.db_path:
            try:
                orchestrator.save_checkpoint_to_db()
            except Exception:
                pass

        self.active_scenario = None
        self._baseline_backup = None

        if scen is None:
            return {"ok": True, "restored_scenario": "none", "detail": "Cleared orphaned faults and restored healthy baseline."}

        audit = self._record_audit(
            scen_id, target, "RESTORED", "INFO",
            {"restored_baseline": True, "orders_preserved": True},
            actor_id, actor_role, db_path=orchestrator.db_path,
        )
        return {"ok": True, "restored_scenario": scen_id, "audit": audit}


class WhatIfEngine:
    """Manages isolated shadow execution, sandbox cloning, and snapshots for What-If scenarios."""

    def __init__(self, storage_dir: Optional[str] = None) -> None:
        if storage_dir is None:
            storage_dir = os.path.normpath(
                os.path.join(os.path.dirname(__file__), "..", "..", "..", "cad", "scenarios")
            )
        self.storage_dir = storage_dir
        os.makedirs(self.storage_dir, exist_ok=True)
        self.history: List[Dict[str, Any]] = []

    def clone_live_sandbox(self, live_orchestrator: ProductionOrchestrator) -> ProductionOrchestrator:
        """Clone live ProductionOrchestrator into an isolated evaluation sandbox without mutating live."""
        return live_orchestrator.clone_isolated_sandbox()

    def snapshot_orchestrator(self, orch: ProductionOrchestrator) -> Dict[str, Any]:
        """Deep serializes orchestrator state into a dictionary."""
        boxes_data = {}
        for bid, b in orch.boxes.items():
            boxes_data[bid] = {
                "box_id": b.box_id,
                "capacity": b.capacity,
                "current_node": b.current_node,
                "state": b.state.value if hasattr(b.state, "value") else str(b.state),
                "balls": b.balls,
                "assigned_line": getattr(b, "assigned_line", None),
            }

        thermal_data = {}
        for line, ts in orch.thermal_states.items():
            thermal_data[str(line)] = {
                "motor_id": ts.motor_id,
                "t_motor_mdeg": ts.t_motor_mdeg,
                "t_ambient_mdeg": ts.t_ambient_mdeg,
                "duty_ppm": ts.duty_ppm,
                "tripped": ts.tripped,
                "derated": ts.derated,
            }

        hoppers_data = {}
        for line in (1, 2, 3):
            for pos in (1, 2, 3, 4):
                hid = f"hopper-L{line}-P{pos}"
                avail = len(orch.ledger.available_in_hopper(hid))
                hoppers_data[hid] = avail

        return {
            "version": "1.0",
            "sim_tick_us": orch.sim.sim_tick_us,
            "boxes": boxes_data,
            "thermal_states": thermal_data,
            "hoppers": hoppers_data,
            "active_agent": orch.active_agent_type,
            "pending_batches_count": len(orch.pending_batches),
            "orders_count": len(orch.orders),
            "created_at": time.time(),
        }

    def save_snapshot(self, snapshot_id: str, data: Dict[str, Any]) -> str:
        filepath = os.path.join(self.storage_dir, f"{snapshot_id}.json")
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return filepath

    def load_snapshot(self, snapshot_id: str) -> Optional[Dict[str, Any]]:
        filepath = os.path.join(self.storage_dir, f"{snapshot_id}.json")
        if not os.path.exists(filepath):
            return None
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)

    def run_isolated_shadow(
        self,
        preset_id: Optional[str] = None,
        agent_id: str = "rule_based",
        ambient_temp_c: float = 25.0,
        injected_fault_line: Optional[int] = None,
        order_count: int = 10,
        base_orchestrator: Optional[ProductionOrchestrator] = None,
    ) -> Dict[str, Any]:
        """Run an isolated shadow simulation without mutating live production state."""
        if base_orchestrator is not None:
            orch = self.clone_live_sandbox(base_orchestrator)
            sim = orch.sim
        else:
            sim = SimulationEngine()
            orch = ProductionOrchestrator(sim_engine=sim)
        orch.active_agent_type = agent_id

        ambient_mdeg = int(ambient_temp_c * 1000)
        if preset_id in ("high_ambient", "machine_gradual_overheating"):
            ambient_mdeg = 45_000
        elif ambient_temp_c >= 40.0:
            ambient_mdeg = int(ambient_temp_c * 1000)

        orch.apply_operating_conditions({"ambient_temperature_c": ambient_mdeg / 1000.0})
        for line, ts in orch.thermal_states.items():
            ts.t_ambient_mdeg = ambient_mdeg
            ts.t_motor_mdeg = ambient_mdeg

        fault_line = injected_fault_line or (
            2 if preset_id in ("line2_failure", "conveyor_belt_jam", "scheduling_line_unavailable") else None
        )
        if fault_line in (1, 2, 3):
            orch.thermal_states[fault_line].tripped = True
            orch.thermal_states[fault_line].t_motor_mdeg = 75_000
            orch.asset_states[f"L{fault_line}_PRODUCT_CONVEYOR"].protected_stopped = True
            orch.unavailable_lines.add(fault_line)

        if preset_id in ("hopper_depletion", "inventory_empty_hopper"):
            avail_balls = list(orch.ledger.available_in_hopper("hopper-L1-P1"))
            for b in avail_balls:
                b.state = BallState.RESERVED
                b.reservation_id = "DEPLETE-TEST"

        is_rush = preset_id in ("rush_surge", "demand_rush_order_arrival", "demand_spike")

        start_time_us = sim.sim_tick_us
        order_ids = []
        for i in range(order_count):
            oid = f"shadow-ord-{i+1}"
            order_ids.append(oid)
            items = {"P1": 10, "P2": 10, "P3": 10, "P4": 10}
            orch.submit_order(
                order_id=oid,
                customer_id="shadow-customer",
                items=items,
                order_type="rush" if is_rush else "standard",
                deadline_us=start_time_us + (15_000_000 if is_rush else 30_000_000),
            )

        max_simulation_us = start_time_us + 40_000_000
        steps = orch.run_until_complete(max_ticks_us=max_simulation_us)

        completed_cycles = 0
        total_cycle_time_us = 0
        on_time_count = 0
        thermal_trips = 0
        line_util_counts = {1: 0, 2: 0, 3: 0}

        for oid in order_ids:
            ord_obj = orch.orders.get(oid)
            if ord_obj:
                for b in ord_obj.batches:
                    if getattr(b, "line", None) in line_util_counts:
                        line_util_counts[b.line] += 1
                state_str = ord_obj.state.value if hasattr(ord_obj.state, "value") else str(ord_obj.state)
                if state_str == "COMPLETED":
                    completed_cycles += 1
                    cycle_time = max(1_000_000, sim.sim_tick_us - ord_obj.created_at_us)
                    total_cycle_time_us += cycle_time
                    if ord_obj.deadline_us > 0 and sim.sim_tick_us <= ord_obj.deadline_us:
                        on_time_count += 1
                    elif ord_obj.deadline_us == 0:
                        on_time_count += 1

        for line, ts in orch.thermal_states.items():
            if ts.tripped:
                thermal_trips += 1

        avg_cycle_s = (total_cycle_time_us / max(1, completed_cycles)) / 1_000_000
        on_time_pct = (on_time_count / max(1, order_count)) * 100.0
        tot_line_ops = max(1, sum(line_util_counts.values()))
        line_utilization = {
            f"Line {k}": round(v / tot_line_ops, 2) for k, v in line_util_counts.items()
        }

        scenario_id = f"scen-{int(time.time())}-{preset_id or 'custom'}"
        result = {
            "scenario_id": scenario_id,
            "preset_id": preset_id,
            "agent": agent_id,
            "total_orders": order_count,
            "completed_orders": completed_cycles,
            "on_time_orders": on_time_count,
            "on_time_percentage": round(on_time_pct, 1),
            "average_cycle_time_s": round(avg_cycle_s, 2),
            "line_utilization": line_utilization,
            "thermal_trips": thermal_trips,
            "sim_duration_s": round((sim.sim_tick_us - start_time_us) / 1_000_000, 2),
            "steps_executed": steps,
            "executed_at": time.time(),
        }

        self.history.append(result)
        try:
            self.save_snapshot(scenario_id, result)
        except Exception:
            pass

        return result

    def export_csv(self) -> str:
        if not self.history:
            return "scenario_id,preset_id,agent,total_orders,completed_orders,on_time_percentage,average_cycle_time_s,thermal_trips\n"
        output = io.StringIO()
        fieldnames = [
            "scenario_id",
            "preset_id",
            "agent",
            "total_orders",
            "completed_orders",
            "on_time_percentage",
            "average_cycle_time_s",
            "thermal_trips",
            "executed_at",
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in self.history:
            writer.writerow(row)
        return output.getvalue()


_whatif_engine: Optional[WhatIfEngine] = None
_live_scenario_controller: Optional[LiveScenarioController] = None


def get_whatif_engine() -> WhatIfEngine:
    global _whatif_engine
    if _whatif_engine is None:
        _whatif_engine = WhatIfEngine()
    return _whatif_engine


def get_live_scenario_controller() -> LiveScenarioController:
    global _live_scenario_controller
    if _live_scenario_controller is None:
        _live_scenario_controller = LiveScenarioController()
    return _live_scenario_controller
