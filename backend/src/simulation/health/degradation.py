"""Causal Machine-Health, Coupled Physics & Degradation Model.

Couples motor current, vibration, temperature rise, mechanical resistance,
imbalance, and cumulative wear under one versioned calibration config
(config/health_calibration.json).

All values are SIMULATED / MODELLED — never claimed as empirical datasheet fits.
The exact same equations power:
1. Production ground-truth physics inside ProductionOrchestrator
2. Counterfactual degradation predictions for Part 4 planning agents
"""
from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ...assets.registry import CANONICAL_ASSET_IDS, get_asset_registry


@dataclass
class ThresholdBand:
    warning: float
    error: float
    critical: float
    reset: float


@dataclass
class AssetClassCalibration:
    asset_class: str
    label: str
    motorized_subcomponent: str
    applicable_signals: List[str]
    no_load_current_a: float
    rated_current_a: float
    stall_current_a: float
    nominal_speed_or_rate: float
    thermal_tau_s: float
    rated_delta_t_c: float
    base_vibration_mms: float
    load_vibration_gain: float
    wear_vibration_gain: float
    wear_rate_base_per_hr: float
    wear_rate_load_coeff: float
    wear_rate_temp_coeff: float
    wear_rate_vib_coeff: float
    wear_rate_curr_coeff: float
    wear_per_cycle: float
    noise_sigma: Dict[str, float]
    thresholds: Dict[str, ThresholdBand]


@dataclass
class HealthCalibration:
    schema_version: str
    model_version: str
    provenance: str
    provenance_note: str
    global_cfg: Dict[str, Any]
    asset_classes: Dict[str, AssetClassCalibration]

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "model_version": self.model_version,
            "provenance": self.provenance,
            "provenance_note": self.provenance_note,
            "global": dict(self.global_cfg),
            "asset_classes": {
                k: {
                    "label": v.label,
                    "motorized_subcomponent": v.motorized_subcomponent,
                    "applicable_signals": list(v.applicable_signals),
                    "no_load_current_a": v.no_load_current_a,
                    "rated_current_a": v.rated_current_a,
                    "stall_current_a": v.stall_current_a,
                    "nominal_speed_or_rate": v.nominal_speed_or_rate,
                    "thermal_tau_s": v.thermal_tau_s,
                    "rated_delta_t_c": v.rated_delta_t_c,
                    "base_vibration_mms": v.base_vibration_mms,
                    "load_vibration_gain": v.load_vibration_gain,
                    "wear_vibration_gain": v.wear_vibration_gain,
                    "wear_rate_base_per_hr": v.wear_rate_base_per_hr,
                    "wear_rate_load_coeff": v.wear_rate_load_coeff,
                    "wear_rate_temp_coeff": v.wear_rate_temp_coeff,
                    "wear_rate_vib_coeff": v.wear_rate_vib_coeff,
                    "wear_rate_curr_coeff": v.wear_rate_curr_coeff,
                    "wear_per_cycle": v.wear_per_cycle,
                    "noise_sigma": dict(v.noise_sigma),
                    "thresholds": {
                        tk: {
                            "warning": tv.warning,
                            "error": tv.error,
                            "critical": tv.critical,
                            "reset": tv.reset,
                        }
                        for tk, tv in v.thresholds.items()
                    },
                }
                for k, v in self.asset_classes.items()
            },
        }


def _find_calibration_path() -> Path:
    here = Path(__file__).resolve()
    for p in here.parents:
        c = p / "config" / "health_calibration.json"
        if c.exists():
            return c
    return Path("config/health_calibration.json")


def load_health_calibration(path: Optional[Path] = None) -> HealthCalibration:
    cfg_path = path or _find_calibration_path()
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    classes: Dict[str, AssetClassCalibration] = {}
    for cls_name, cdata in raw["asset_classes"].items():
        thresholds: Dict[str, ThresholdBand] = {}
        for sig, tb in cdata.get("thresholds", {}).items():
            thresholds[sig] = ThresholdBand(
                warning=float(tb.get("warning", 0.0)),
                error=float(tb.get("error", tb.get("critical", 0.0))),
                critical=float(tb.get("critical", 0.0)),
                reset=float(tb.get("reset", tb.get("warning", 0.0))),
            )
        classes[cls_name] = AssetClassCalibration(
            asset_class=cls_name,
            label=cdata["label"],
            motorized_subcomponent=cdata["motorized_subcomponent"],
            applicable_signals=list(cdata["applicable_signals"]),
            no_load_current_a=float(cdata["no_load_current_a"]),
            rated_current_a=float(cdata["rated_current_a"]),
            stall_current_a=float(cdata["stall_current_a"]),
            nominal_speed_or_rate=float(cdata["nominal_speed_or_rate"]),
            thermal_tau_s=float(cdata["thermal_tau_s"]),
            rated_delta_t_c=float(cdata["rated_delta_t_c"]),
            base_vibration_mms=float(cdata["base_vibration_mms"]),
            load_vibration_gain=float(cdata["load_vibration_gain"]),
            wear_vibration_gain=float(cdata["wear_vibration_gain"]),
            wear_rate_base_per_hr=float(cdata["wear_rate_base_per_hr"]),
            wear_rate_load_coeff=float(cdata["wear_rate_load_coeff"]),
            wear_rate_temp_coeff=float(cdata["wear_rate_temp_coeff"]),
            wear_rate_vib_coeff=float(cdata["wear_rate_vib_coeff"]),
            wear_rate_curr_coeff=float(cdata["wear_rate_curr_coeff"]),
            wear_per_cycle=float(cdata["wear_per_cycle"]),
            noise_sigma={k: float(v) for k, v in cdata.get("noise_sigma", {}).items()},
            thresholds=thresholds,
        )
    return HealthCalibration(
        schema_version=raw.get("schema_version", "1.0.0"),
        model_version=raw.get("model_version", "health-model-v1.0.0"),
        provenance=raw.get("provenance", "SIMULATED_MODELLED"),
        provenance_note=raw.get("provenance_note", ""),
        global_cfg=dict(raw.get("global", {})),
        asset_classes=classes,
    )


_CACHED_CALIBRATION: Optional[HealthCalibration] = None


def get_health_calibration() -> HealthCalibration:
    global _CACHED_CALIBRATION
    if _CACHED_CALIBRATION is None:
        _CACHED_CALIBRATION = load_health_calibration()
    return _CACHED_CALIBRATION


def update_health_calibration(asset_class: str, updates: Dict[str, Any]) -> HealthCalibration:
    """Update explicit calibration parameters in memory (validated, admin-only)."""
    cal = get_health_calibration()
    if asset_class not in cal.asset_classes:
        raise ValueError(f"Unknown asset class '{asset_class}'")
    ac = cal.asset_classes[asset_class]
    numeric_fields = (
        "no_load_current_a", "rated_current_a", "stall_current_a",
        "nominal_speed_or_rate", "thermal_tau_s", "rated_delta_t_c",
        "base_vibration_mms", "load_vibration_gain", "wear_vibration_gain",
        "wear_rate_base_per_hr", "wear_rate_load_coeff", "wear_rate_temp_coeff",
        "wear_rate_vib_coeff", "wear_rate_curr_coeff", "wear_per_cycle",
    )
    for k, v in updates.items():
        if k in numeric_fields:
            fv = float(v)
            if fv < 0 or not math.isfinite(fv):
                raise ValueError(f"Calibration field '{k}' must be non-negative finite, got {v}")
            setattr(ac, k, fv)
    return cal


@dataclass
class AssetGroundTruth:
    """Authoritative ground-truth physical/health state for one of the 19 assets."""
    asset_id: str
    asset_type: str
    line_number: Optional[int]
    position_index: Optional[int]
    product_sku: Optional[str]
    ambient_temp_c: float = 25.0
    target_speed: float = 0.0
    actual_speed: float = 0.0
    duty_cycle: float = 0.0
    load_ratio: float = 0.0
    mechanical_resistance: float = 1.0
    imbalance_factor: float = 0.0
    cooling_factor: float = 1.0
    temperature_c: float = 25.0
    vibration_mms: float = 0.05
    current_amps: float = 0.0
    health_score: float = 100.0
    cumulative_operating_s: float = 0.0
    continuous_run_s: float = 0.0
    start_stop_cycles: int = 0
    fault_state: str = "NORMAL"  # NORMAL | WARNING | DEGRADED | PROTECTED_STOP | RESTORED_PENDING_APPROVAL | UNAVAILABLE
    protected_stopped: bool = False
    protection_reason: Optional[str] = None
    diagnosis: Optional[str] = None
    recommended_recovery: Optional[str] = None
    escalated_zone: Optional[str] = None
    restart_approved: bool = False
    jam_active: bool = False
    chute_blocked: bool = False
    misfeed_active: bool = False
    motor_unavailable: bool = False
    speed_deviation_factor: float = 1.0
    scenario_warning: bool = False
    scenario_warning_reason: Optional[str] = None
    latched_critical_metrics: Dict[str, float] = field(default_factory=dict)
    _latch_phase: float = 0.0
    dispensed_count: int = 0
    optical_count: int = 0
    hopper_level: Optional[int] = None
    hopper_capacity: Optional[int] = None
    conveyor_position_mm: float = 0.0
    box_presence_ids: List[str] = field(default_factory=list)
    box_position_mm: Optional[float] = None
    branch_occupied: bool = False
    _was_running: bool = False

    def to_dict(self) -> dict:
        return {
            "asset_id": self.asset_id,
            "asset_type": self.asset_type,
            "line_number": self.line_number,
            "position_index": self.position_index,
            "product_sku": self.product_sku,
            "ambient_temp_c": round(self.ambient_temp_c, 3),
            "target_speed": round(self.target_speed, 3),
            "actual_speed": round(self.actual_speed, 3),
            "duty_cycle": round(self.duty_cycle, 3),
            "load_ratio": round(self.load_ratio, 3),
            "mechanical_resistance": round(self.mechanical_resistance, 3),
            "imbalance_factor": round(self.imbalance_factor, 3),
            "temperature_c": round(self.temperature_c, 3),
            "vibration_mms": round(self.vibration_mms, 3),
            "current_amps": round(self.current_amps, 3),
            "health_score": round(self.health_score, 4),
            "cumulative_operating_s": round(self.cumulative_operating_s, 2),
            "continuous_run_s": round(self.continuous_run_s, 2),
            "start_stop_cycles": self.start_stop_cycles,
            "fault_state": self.fault_state,
            "protected_stopped": self.protected_stopped,
            "protection_reason": self.protection_reason,
            "diagnosis": self.diagnosis,
            "recommended_recovery": self.recommended_recovery,
            "escalated_zone": self.escalated_zone,
            "restart_approved": self.restart_approved,
            "jam_active": self.jam_active,
            "chute_blocked": self.chute_blocked,
            "misfeed_active": self.misfeed_active,
            "motor_unavailable": self.motor_unavailable,
            "latched_critical_metrics": dict(self.latched_critical_metrics),
            "dispensed_count": self.dispensed_count,
            "optical_count": self.optical_count,
            "hopper_level": self.hopper_level,
            "hopper_capacity": self.hopper_capacity,
            "conveyor_position_mm": round(self.conveyor_position_mm, 2),
            "box_presence_ids": list(self.box_presence_ids),
            "box_position_mm": round(self.box_position_mm, 2) if self.box_position_mm is not None else None,
            "branch_occupied": self.branch_occupied,
        }


def create_initial_asset_states(ambient_temp_c: float = 25.0, hopper_capacity: int = 294) -> Dict[str, AssetGroundTruth]:
    reg = get_asset_registry()
    states: Dict[str, AssetGroundTruth] = {}
    for aid in CANONICAL_ASSET_IDS:
        defn = reg[aid]
        is_feed = defn.asset_type == "hopper_chute_dispenser"
        states[aid] = AssetGroundTruth(
            asset_id=aid,
            asset_type=defn.asset_type,
            line_number=defn.line_number,
            position_index=defn.position_index,
            product_sku=defn.product_sku,
            ambient_temp_c=ambient_temp_c,
            temperature_c=ambient_temp_c,
            hopper_level=hopper_capacity if is_feed else None,
            hopper_capacity=hopper_capacity if is_feed else None,
        )
    return states


def _build_diagnosis(state: AssetGroundTruth, reason: str, cal: AssetClassCalibration) -> tuple[str, str]:
    if state.jam_active:
        return (
            f"{state.asset_id} motor current surged ({state.current_amps:.2f}A vs rated {cal.rated_current_a:.2f}A) "
            f"while speed collapsed ({state.actual_speed:.1f}). Mechanical jam/obstruction detected.",
            "Clear physical jam/obstruction on route/belt, verify free rotation, then approve machine restart.",
        )
    if state.chute_blocked:
        return (
            f"{state.asset_id} chute blockage detected; dispenser motor stalled and optical ball flow ceased.",
            "Clear chute obstruction, verify optical counter alignment, then approve feed unit restart.",
        )
    if state.temperature_c >= cal.thresholds["temperature_c"].critical:
        return (
            f"{state.asset_id} motor temperature reached {state.temperature_c:.1f}°C "
            f"(critical limit {cal.thresholds['temperature_c'].critical:.1f}°C) under load {state.load_ratio:.2f}.",
            f"Allow motor to cool below reset threshold ({cal.thresholds['temperature_c'].reset:.1f}°C), "
            f"inspect cooling/drag, then approve restart.",
        )
    if state.vibration_mms >= cal.thresholds["vibration_mms"].critical:
        return (
            f"{state.asset_id} vibration reached {state.vibration_mms:.2f} mm/s RMS "
            f"(critical limit {cal.thresholds['vibration_mms'].critical:.2f} mm/s). Possible bearing wear or rotor imbalance.",
            "Inspect drive shaft/bearings and mechanical alignment, resolve imbalance, then approve restart.",
        )
    if state.current_amps >= cal.thresholds["current_amps"].critical:
        return (
            f"{state.asset_id} overcurrent {state.current_amps:.2f} A exceeded critical limit "
            f"{cal.thresholds['current_amps'].critical:.2f} A.",
            "Inspect drive load and mechanical resistance, clear overload, then approve restart.",
        )
    return (
        f"{state.asset_id} entered protective stop: {reason}.",
        "Inspect asset condition, verify safety interlocks clear, and approve restart.",
    )


def step_asset_physics(
    state: AssetGroundTruth,
    dt_s: float,
    cal_bundle: Optional[HealthCalibration] = None,
    enforce_protection: bool = True,
) -> Optional[dict]:
    """Advance one asset's coupled physics & health state over dt_s seconds.

    Returns a protection event dict if a new protective stop was triggered this step.
    """
    if dt_s < 0:
        raise ValueError(f"dt_s must be non-negative, got {dt_s}")
    cal_all = cal_bundle or get_health_calibration()
    cal = cal_all.asset_classes[state.asset_type]

    # Determine effective motion/load when stopped vs running
    is_blocked_state = state.protected_stopped or state.motor_unavailable or state.fault_state == "RESTORED_PENDING_APPROVAL"
    if is_blocked_state:
        state.actual_speed = 0.0
        state.duty_cycle = 0.0
    else:
        raw_speed = state.target_speed * state.speed_deviation_factor
        if state.jam_active or state.chute_blocked:
            state.actual_speed = 0.0
        else:
            state.actual_speed = max(0.0, raw_speed)

    running_now = (state.actual_speed > 0.01) or (state.duty_cycle > 0.01)
    new_cycles = 1 if (running_now and not state._was_running) else 0
    state._was_running = running_now
    if new_cycles:
        state.start_stop_cycles += new_cycles

    if running_now:
        state.cumulative_operating_s += dt_s
        if dt_s > 0:
            state.continuous_run_s += dt_s
        if state.asset_type in ("production_conveyor", "main_conveyor", "transfer_branch"):
            state.conveyor_position_mm = (state.conveyor_position_mm + state.actual_speed * dt_s) % 1000.0
    elif dt_s > 0:
        state.continuous_run_s *= math.exp(-dt_s / 60.0)
        if state.continuous_run_s < 0.01:
            state.continuous_run_s = 0.0

    sustained_factor = min(1.0, max(0.0, (state.continuous_run_s - 180.0) / 1800.0))

    # 1. Coupled Motor Current (A) with smooth electromechanical inertia
    severe_overload = (not is_blocked_state) and (state.mechanical_resistance >= 2.5)
    if is_blocked_state or (not running_now and not state.jam_active and not state.chute_blocked and not severe_overload):
        target_current = 0.0
    else:
        speed_ratio = state.actual_speed / max(1e-6, cal.nominal_speed_or_rate)
        wear_ratio = max(0.0, (100.0 - state.health_score) / 100.0)
        wear_drag = 1.0 + 0.35 * wear_ratio + 0.22 * sustained_factor * max(0.5, state.load_ratio)
        eff_load = max(0.05, state.load_ratio) * max(0.5, state.mechanical_resistance)
        if state.jam_active or state.chute_blocked or severe_overload:
            # Rotor stalled / locked-rotor / acute overload current surge
            target_current = min(
                cal.stall_current_a * 1.15,
                max(
                    cal.thresholds["current_amps"].critical * 1.08,
                    cal.rated_current_a * 1.35 + 0.65 * (cal.stall_current_a - cal.rated_current_a),
                ),
            )
        else:
            active_drive = max(state.duty_cycle, min(1.0, speed_ratio))
            dynamic_load_a = (cal.rated_current_a - cal.no_load_current_a) * min(
                2.0, eff_load * max(0.25, speed_ratio) * wear_drag
            )
            target_current = min(
                cal.stall_current_a * 1.2,
                cal.no_load_current_a * (0.4 + 0.6 * active_drive) + dynamic_load_a,
            )

    if state.motor_unavailable or (is_blocked_state and "current_amps" not in state.latched_critical_metrics):
        state.current_amps = 0.0
    elif state.jam_active or state.chute_blocked or severe_overload:
        state.current_amps = target_current
    elif dt_s > 0:
        curr_tau = 1.5 if target_current >= state.current_amps else 1.2
        state.current_amps = target_current + (state.current_amps - target_current) * math.exp(-dt_s / curr_tau)
        if target_current == 0.0 and state.current_amps < 0.01:
            state.current_amps = 0.0
    else:
        state.current_amps = target_current

    # 2. Coupled Thermal Rise / Cooling (°C)
    # P_loss ~ I^2 => T_eq = T_ambient + delta_T_rated * (I / I_rated)^2 / cooling_factor + thermal soak
    i_ratio = state.current_amps / max(1e-6, cal.rated_current_a)
    cooling = max(0.2, state.cooling_factor)
    thermal_soak_c = (
        10.0 * sustained_factor * min(1.2, max(0.3, state.load_ratio))
        if running_now
        else 0.0
    )
    t_eq = state.ambient_temp_c + (cal.rated_delta_t_c * (i_ratio ** 2)) / cooling + thermal_soak_c
    if (not is_blocked_state) and state.cooling_factor < 0.5 and state.ambient_temp_c >= 38.0:
        # Gradual overheating fault sustains motor temperature inside warning thermal band
        t_eq = max(t_eq, 72.0)
    if dt_s > 0:
        tau = max(1.0, cal.thermal_tau_s)
        # Idle / unloaded passive + fan cooling recovers smoothly without stalling for 20+ minutes
        if t_eq < state.temperature_c and (not running_now) and state.cooling_factor >= 0.8:
            tau = min(tau, 60.0)
        exp_factor = math.exp(-dt_s / tau)
        state.temperature_c = t_eq + (state.temperature_c - t_eq) * exp_factor

    # 3. Coupled Vibration (mm/s RMS) with smooth mechanical inertia
    wear_ratio = max(0.0, (100.0 - state.health_score) / 100.0)
    severe_imbalance = (not is_blocked_state) and (state.imbalance_factor >= 1.5)
    if is_blocked_state or (not running_now and not state.jam_active and not severe_imbalance):
        target_vib = 0.05
    elif state.jam_active:
        target_vib = max(
            cal.thresholds["vibration_mms"].critical * 1.08,
            cal.base_vibration_mms * 2.2
            + cal.wear_vibration_gain * (wear_ratio + state.imbalance_factor)
            + 3.6,
        )
    else:
        speed_ratio = 1.0 if (severe_imbalance and not running_now) else max(0.1, state.actual_speed / max(1e-6, cal.nominal_speed_or_rate))
        sustained_vib = 0.9 * sustained_factor * max(0.4, state.load_ratio)
        target_vib = (
            cal.base_vibration_mms * (speed_ratio ** 1.3)
            + cal.load_vibration_gain * state.load_ratio * speed_ratio
            + cal.wear_vibration_gain * (wear_ratio + state.imbalance_factor) * (speed_ratio ** 1.4)
            + 2.8 * max(0.0, state.mechanical_resistance - 1.0)
            + sustained_vib
        )

    if state.motor_unavailable:
        state.vibration_mms = 0.05
    elif state.jam_active or severe_imbalance:
        state.vibration_mms = target_vib
    elif dt_s > 0:
        vib_tau = 1.5 if target_vib >= state.vibration_mms else 2.5
        state.vibration_mms = target_vib + (state.vibration_mms - target_vib) * math.exp(-dt_s / vib_tau)
        if target_vib <= 0.051 and abs(state.vibration_mms - 0.05) < 0.005:
            state.vibration_mms = 0.05
    else:
        state.vibration_mms = target_vib

    # 3b. Enforce latched critical metrics while a critical what-if scenario remains active
    if state.latched_critical_metrics:
        state._latch_phase = (state._latch_phase + max(0.1, dt_s)) % (2.0 * math.pi * 100.0)
        wave = math.sin(state._latch_phase * 0.8)
        for sig_name, target_val in state.latched_critical_metrics.items():
            thr = cal.thresholds.get(sig_name)
            if not thr:
                continue
            if sig_name == "temperature_c":
                floor = thr.critical + 1.5
                center = max(thr.critical + 2.5, float(target_val))
                amp = 0.45
            elif sig_name == "vibration_mms":
                floor = thr.critical * 1.04
                center = max(thr.critical * 1.10, float(target_val))
                amp = thr.critical * 0.025
            elif sig_name == "current_amps":
                floor = thr.critical * 1.04
                center = max(thr.critical * 1.08, float(target_val))
                amp = thr.critical * 0.02
            else:
                floor = thr.critical * 1.04
                center = max(thr.critical * 1.08, float(target_val))
                amp = thr.critical * 0.02
            latched_val = max(floor, center + amp * wave)
            current_val = float(getattr(state, sig_name, 0.0))
            setattr(state, sig_name, max(current_val, latched_val))

    # 4. Monotonic Health Degradation (bounded, non-increasing; 0 wear when safely idle)
    warn_temp = cal.thresholds["temperature_c"].warning
    warn_vib = cal.thresholds["vibration_mms"].warning
    if not running_now and not state.jam_active and state.temperature_c <= warn_temp:
        delta_h = 0.0
    elif dt_s > 0:
        dt_hr = dt_s / 3600.0
        temp_excess = max(0.0, state.temperature_c - warn_temp)
        vib_excess = max(0.0, state.vibration_mms - warn_vib)
        curr_excess = max(0.0, state.current_amps - cal.rated_current_a)
        active_duty = max(state.duty_cycle, 0.35 if running_now else 0.0)
        rate_per_hr = (
            cal.wear_rate_base_per_hr * active_duty
            + cal.wear_rate_load_coeff * (max(0.0, state.load_ratio) ** 2) * active_duty
            + cal.wear_rate_temp_coeff * temp_excess
            + cal.wear_rate_vib_coeff * vib_excess
            + cal.wear_rate_curr_coeff * curr_excess
        )
        delta_h = max(0.0, rate_per_hr * dt_hr + cal.wear_per_cycle * new_cycles)
        state.health_score = max(0.0, state.health_score - delta_h)

    # 5. Evaluate hard safety limits & automatic local protective stop
    if state.motor_unavailable:
        state.fault_state = "UNAVAILABLE"
        return None
    if state.protected_stopped:
        state.fault_state = "PROTECTED_STOP"
        return None
    if state.fault_state == "RESTORED_PENDING_APPROVAL":
        return None

    t_thr = cal.thresholds["temperature_c"]
    v_thr = cal.thresholds["vibration_mms"]
    c_thr = cal.thresholds["current_amps"]

    trip_reason: Optional[str] = None
    if state.jam_active:
        trip_reason = "BELT_OR_DRIVE_JAM"
    elif state.chute_blocked:
        trip_reason = "CHUTE_BLOCKAGE"
    elif state.temperature_c >= t_thr.critical:
        trip_reason = f"MOTOR_OVERHEAT ({state.temperature_c:.1f}°C >= {t_thr.critical:.1f}°C)"
    elif state.vibration_mms >= v_thr.critical:
        trip_reason = f"CRITICAL_VIBRATION ({state.vibration_mms:.2f} mm/s >= {v_thr.critical:.2f})"
    elif state.current_amps >= c_thr.critical:
        trip_reason = f"CRITICAL_OVERCURRENT ({state.current_amps:.2f} A >= {c_thr.critical:.2f} A)"

    if trip_reason and enforce_protection:
        state.protected_stopped = True
        state.restart_approved = False
        state.fault_state = "PROTECTED_STOP"
        state.protection_reason = trip_reason
        diag, rec = _build_diagnosis(state, trip_reason, cal)
        state.diagnosis = diag
        state.recommended_recovery = rec
        if state.asset_type == "main_conveyor":
            state.escalated_zone = "MAIN_BOX_CONVEYOR_SHARED_ROUTE"
        else:
            state.escalated_zone = None
        state.actual_speed = 0.0
        state.duty_cycle = 0.0
        if "current_amps" not in state.latched_critical_metrics:
            state.current_amps = 0.0
        return {
            "asset_id": state.asset_id,
            "reason": trip_reason,
            "diagnosis": diag,
            "recommended_recovery": rec,
            "escalated_zone": state.escalated_zone,
        }

    hopper_pct = (
        (state.hopper_level / max(1, state.hopper_capacity))
        if (state.hopper_level is not None and state.hopper_capacity)
        else 1.0
    )
    if hopper_pct < 0.10:
        state.fault_state = "CRITICAL"
    elif (
        state.temperature_c >= t_thr.error
        or state.vibration_mms >= v_thr.error
        or state.current_amps >= c_thr.error
        or state.health_score < 60.0
        or state.misfeed_active
    ):
        state.fault_state = "DEGRADED"
    elif (
        state.temperature_c >= t_thr.warning
        or state.vibration_mms >= v_thr.warning
        or state.current_amps >= c_thr.warning
        or state.health_score < 85.0
        or state.speed_deviation_factor < 0.90
        or state.scenario_warning
        or hopper_pct < 0.20
    ):
        state.fault_state = "WARNING"
    else:
        state.fault_state = "NORMAL"

    return None


@dataclass
class AssetDegradationPrediction:
    asset_id: str
    model_version: str
    duration_s: float
    start_health: float
    predicted_end_health: float
    predicted_degradation: float
    peak_temp_c: float
    peak_vibration_mms: float
    peak_current_amps: float
    violates_hard_limit: bool
    limiting_reason: Optional[str]

    def to_dict(self) -> dict:
        return {
            "asset_id": self.asset_id,
            "model_version": self.model_version,
            "duration_s": round(self.duration_s, 2),
            "start_health": round(self.start_health, 4),
            "predicted_end_health": round(self.predicted_end_health, 4),
            "predicted_degradation": round(self.predicted_degradation, 4),
            "peak_temp_c": round(self.peak_temp_c, 2),
            "peak_vibration_mms": round(self.peak_vibration_mms, 2),
            "peak_current_amps": round(self.peak_current_amps, 2),
            "violates_hard_limit": self.violates_hard_limit,
            "limiting_reason": self.limiting_reason,
        }


def predict_asset_degradation(
    current_state: AssetGroundTruth,
    duration_s: float,
    speed_factor: float = 1.0,
    load_ratio: float = 1.0,
    duty_cycle: float = 1.0,
    cal_bundle: Optional[HealthCalibration] = None,
) -> AssetDegradationPrediction:
    """Counterfactual forward degradation prediction using the exact same calibrated physics."""
    cal_all = cal_bundle or get_health_calibration()
    cal = cal_all.asset_classes[current_state.asset_type]

    sim_state = copy.deepcopy(current_state)
    start_health = sim_state.health_score
    sim_state.target_speed = cal.nominal_speed_or_rate * max(0.0, speed_factor)
    sim_state.load_ratio = max(0.0, load_ratio)
    sim_state.duty_cycle = max(0.0, min(1.0, duty_cycle))

    peak_t = sim_state.temperature_c
    peak_v = sim_state.vibration_mms
    peak_c = sim_state.current_amps
    violates = sim_state.protected_stopped
    limit_reason = sim_state.protection_reason

    step_s = 1.0
    remaining = max(0.0, duration_s)
    while remaining > 0.0:
        dt = min(step_s, remaining)
        trip = step_asset_physics(sim_state, dt, cal_bundle=cal_all, enforce_protection=True)
        peak_t = max(peak_t, sim_state.temperature_c)
        peak_v = max(peak_v, sim_state.vibration_mms)
        peak_c = max(peak_c, sim_state.current_amps)
        if trip and not violates:
            violates = True
            limit_reason = trip["reason"]
            break
        remaining -= dt

    return AssetDegradationPrediction(
        asset_id=current_state.asset_id,
        model_version=cal_all.model_version,
        duration_s=duration_s,
        start_health=start_health,
        predicted_end_health=sim_state.health_score,
        predicted_degradation=max(0.0, start_health - sim_state.health_score),
        peak_temp_c=peak_t,
        peak_vibration_mms=peak_v,
        peak_current_amps=peak_c,
        violates_hard_limit=violates,
        limiting_reason=limit_reason,
    )


def summarize_fleet_health(
    asset_states: Dict[str, AssetGroundTruth],
    cal_bundle: Optional[HealthCalibration] = None,
) -> dict:
    """Aggregate health and temperature across all 19 assets WITHOUT masking severe local degradation."""
    cal_all = cal_bundle or get_health_calibration()
    if not asset_states:
        return {
            "model_version": cal_all.model_version,
            "provenance": cal_all.provenance,
            "mean_health": 100.0,
            "min_health": 100.0,
            "worst_asset_id": None,
            "mean_temperature_c": None,
            "min_temperature_c": None,
            "max_temperature_c": None,
            "hottest_asset_id": None,
            "critical_assets": [],
            "degraded_assets": [],
            "protected_assets": [],
        }

    health_vals = [(aid, st.health_score) for aid, st in asset_states.items()]
    worst_aid, min_h = min(health_vals, key=lambda x: x[1])
    mean_h = sum(h for _, h in health_vals) / len(health_vals)

    temp_vals = [
        (aid, float(st.temperature_c))
        for aid, st in asset_states.items()
        if isinstance(st.temperature_c, (int, float)) and not isinstance(st.temperature_c, bool) and math.isfinite(st.temperature_c)
    ]
    if temp_vals:
        hottest_aid, max_t = max(temp_vals, key=lambda x: x[1])
        _, min_t = min(temp_vals, key=lambda x: x[1])
        mean_t = sum(t for _, t in temp_vals) / len(temp_vals)
        min_t_r = round(min_t, 2)
        max_t_r = round(max_t, 2)
        mean_t_r = min(max_t_r, max(min_t_r, round(mean_t, 2)))
    else:
        hottest_aid = None
        min_t_r = None
        max_t_r = None
        mean_t_r = None

    critical_assets = [
        aid for aid, st in asset_states.items()
        if st.health_score < 50.0 or st.protected_stopped or st.fault_state in ("PROTECTED_STOP", "UNAVAILABLE")
    ]
    degraded_assets = [
        aid for aid, st in asset_states.items()
        if st.health_score < 85.0 or st.fault_state in ("WARNING", "DEGRADED")
    ]
    protected_assets = [aid for aid, st in asset_states.items() if st.protected_stopped]

    return {
        "model_version": cal_all.model_version,
        "provenance": cal_all.provenance,
        "mean_health": round(mean_h, 3),
        "min_health": round(min_h, 3),
        "worst_asset_id": worst_aid,
        "mean_temperature_c": mean_t_r,
        "min_temperature_c": min_t_r,
        "max_temperature_c": max_t_r,
        "hottest_asset_id": hottest_aid,
        "critical_assets": critical_assets,
        "degraded_assets": degraded_assets,
        "protected_assets": protected_assets,
    }
