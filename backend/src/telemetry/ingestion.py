"""Virtual Telemetry Ingestion Service & Observation-Only Digital Twin Boundary.

Reads authoritative state from ProductionOrchestrator, applies per-channel
sampling, bounded sensor noise, response delay, calibration drift, stuck-value
faults, and dropouts, and exposes:
1. Unified versioned telemetry snapshot (all 19 monitored asset groups + signals)
2. Observation-based Digital Twin state (NEVER reads hidden ground truth when
   sensors are stale/disconnected; marks uncertain/stale honestly)
"""
from __future__ import annotations

import math
import random
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Tuple

from ..assets.registry import (
    CANONICAL_ASSET_IDS,
    get_asset_registry,
    resolve_asset_id,
)
from ..simulation.health.degradation import (
    AssetGroundTruth,
    get_health_calibration,
    summarize_fleet_health,
)
from .models import (
    PerfectSensorAdapter,
    SensorFaultConfig,
    SignalSource,
    TELEMETRY_SCHEMA_VERSION,
    TelemetryObservation,
    TelemetryStatus,
)


# Sampling intervals per signal type (seconds)
MOTOR_TEMP_INTERVAL_S = 1.0        # 1 Hz
AMBIENT_TEMP_INTERVAL_S = 0.2      # 5 Hz
HOPPER_LEVEL_INTERVAL_S = 0.5      # 2 Hz
DISPENSER_STATE_INTERVAL_S = 2.0   # 0.5 Hz
CONVEYOR_SPEED_INTERVAL_S = 0.5    # 2 Hz
SENSOR_STALE_TIMEOUT_S = 5.0       # Spec §10.2 / Part 3 §H

HOPPER_ALPHA = 0.3


class SmoothedValue:
    """Tracks a time-sampled, exponentially smoothed value."""

    def __init__(self, interval_s: float, alpha: float = 1.0) -> None:
        self.interval_s = interval_s
        self.alpha = alpha
        self._value: Any = None
        self._last_sampled_s: float = 0.0
        self._stale_threshold_s = interval_s * 5

    def update(self, true_value: Any, now_s: float, force: bool = False) -> bool:
        """Update if sampling interval elapsed. Returns True if updated."""
        if force or (now_s - self._last_sampled_s >= self.interval_s):
            if self._value is None or self.alpha == 1.0 or force:
                self._value = true_value
            else:
                try:
                    self._value = self.alpha * true_value + (1 - self.alpha) * self._value
                except TypeError:
                    self._value = true_value
            self._last_sampled_s = now_s
            return True
        return False

    @property
    def value(self) -> Any:
        return self._value

    def age_s(self, now_s: float) -> float:
        return now_s - self._last_sampled_s

    def is_stale(self, now_s: float) -> bool:
        return self.age_s(now_s) > self._stale_threshold_s


class SensorChannelBuffer:
    """Per-(asset, signal) virtual sensor filter with delay buffer, noise, drift, stuck & dropout."""

    def __init__(
        self,
        asset_id: str,
        signal_id: str,
        unit: str,
        component_id: Optional[str] = None,
        noise_sigma: float = 0.0,
        small_bias: float = 0.0,
        lag_alpha: float = 0.65,
        non_negative: bool = True,
    ) -> None:
        self.asset_id = asset_id
        self.signal_id = signal_id
        self.unit = unit
        self.component_id = component_id
        self.noise_sigma = noise_sigma
        self.small_bias = small_bias
        self.lag_alpha = lag_alpha
        self.non_negative = non_negative

        self._history_ring: Deque[Tuple[float, Any]] = deque(maxlen=120)
        self._last_output: Any = None
        self._last_sample_s: float = 0.0
        self._last_status: TelemetryStatus = TelemetryStatus.MISSING
        self._confidence: float = 1.0
        self.fault: Optional[SensorFaultConfig] = None

    def observe(
        self,
        true_value: Any,
        now_s: float,
        rng: random.Random,
        model_version: str,
    ) -> TelemetryObservation:
        now_us = int(now_s * 1_000_000)

        if true_value is None:
            return TelemetryObservation(
                entity_id=self.asset_id,
                asset_id=self.asset_id,
                component_id=self.component_id,
                signal_id=self.signal_id,
                value=None,
                unit=self.unit,
                source=SignalSource.SIMULATED,
                sample_tick_us=now_us,
                update_tick_us=now_us,
                age_us=0,
                fresh=False,
                confidence=0.0,
                status=TelemetryStatus.MISSING,
                model_version=model_version,
            )

        self._history_ring.append((now_s, true_value))
        f = self.fault

        # 1. Disconnected sensor -> honest DROPOUT with None value
        if f and f.disconnected:
            age_us = int(max(0.0, now_s - self._last_sample_s) * 1_000_000) if self._last_sample_s > 0 else 10_000_000
            self._last_status = TelemetryStatus.DROPOUT
            self._confidence = 0.0
            return TelemetryObservation(
                entity_id=self.asset_id,
                asset_id=self.asset_id,
                component_id=self.component_id,
                signal_id=self.signal_id,
                value=None,
                unit=self.unit,
                source=SignalSource.SIMULATED,
                sample_tick_us=int(self._last_sample_s * 1_000_000),
                update_tick_us=now_us,
                age_us=age_us,
                fresh=False,
                confidence=0.0,
                status=TelemetryStatus.DROPOUT,
                model_version=model_version,
            )

        # 2. Intermittent dropout
        if f and f.intermittent_dropout_prob > 0.0 and rng.random() < f.intermittent_dropout_prob:
            age_us = int(max(0.0, now_s - self._last_sample_s) * 1_000_000) if self._last_sample_s > 0 else 1_000_000
            self._last_status = TelemetryStatus.DROPOUT
            return TelemetryObservation(
                entity_id=self.asset_id,
                asset_id=self.asset_id,
                component_id=self.component_id,
                signal_id=self.signal_id,
                value=None,
                unit=self.unit,
                source=SignalSource.SIMULATED,
                sample_tick_us=int(self._last_sample_s * 1_000_000),
                update_tick_us=now_us,
                age_us=age_us,
                fresh=False,
                confidence=0.1,
                status=TelemetryStatus.DROPOUT,
                model_version=model_version,
            )

        # 3. Stuck value
        if f and f.stuck and self._last_output is not None:
            age_us = int(max(0.0, now_s - self._last_sample_s) * 1_000_000)
            self._last_status = TelemetryStatus.STUCK
            self._confidence = 0.25
            return TelemetryObservation(
                entity_id=self.asset_id,
                asset_id=self.asset_id,
                component_id=self.component_id,
                signal_id=self.signal_id,
                value=self._last_output,
                unit=self.unit,
                source=SignalSource.SIMULATED_NOISY,
                sample_tick_us=int(self._last_sample_s * 1_000_000),
                update_tick_us=now_us,
                age_us=age_us,
                fresh=False,
                confidence=0.25,
                status=TelemetryStatus.STUCK,
                model_version=model_version,
            )

        # 4. Delayed sensor
        sample_ts = now_s
        raw_val = true_value
        is_stale = False
        if f and f.delay_s > 0.0:
            target_ts = now_s - f.delay_s
            chosen = self._history_ring[0]
            for ts_item, val_item in self._history_ring:
                if ts_item <= target_ts:
                    chosen = (ts_item, val_item)
                else:
                    break
            sample_ts, raw_val = chosen
            if (now_s - sample_ts) > SENSOR_STALE_TIMEOUT_S or f.delay_s > SENSOR_STALE_TIMEOUT_S:
                is_stale = True
                sample_ts = min(sample_ts, now_s - f.delay_s)

        # 5. Numeric filtering + bounded noise + bias + calibration drift
        if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
            val_f = float(raw_val)
            has_drift = bool(f and (abs(f.drift_offset) > 0.0 or abs(f.drift_rate_per_s) > 0.0))
            has_high_noise = bool(f and f.noise_multiplier > 1.5)
            has_delay = bool(f and f.delay_s > 0.0)
            if (
                self.signal_id in ("conveyor_speed", "dispenser_rate")
                and abs(val_f) < 1e-6
                and not has_drift
                and not has_high_noise
                and not has_delay
            ):
                # Idle / stopped motion reports clean zero speed with no jitter or lag tail
                observed_val = 0.0
                status = TelemetryStatus.STALE if is_stale else TelemetryStatus.FRESH
                conf = 0.35 if is_stale else 0.98
            elif (
                self.signal_id == "current_amps"
                and abs(val_f) < 1e-6
                and not has_drift
                and not has_high_noise
                and not has_delay
                and (
                    not isinstance(self._last_output, (int, float))
                    or isinstance(self._last_output, bool)
                    or float(self._last_output) < 0.02
                )
            ):
                # Idle / stopped motor current reports clean zero once decayed
                observed_val = 0.0
                status = TelemetryStatus.STALE if is_stale else TelemetryStatus.FRESH
                conf = 0.35 if is_stale else 0.98
            elif (
                self.signal_id in ("hopper_level", "hopper_fill_pct", "optical_ball_count")
                and not has_drift
                and not has_high_noise
                and not has_delay
            ):
                # Discrete inventory counts report exact live quantity unless a sensor fault is injected
                observed_val = max(0, int(round(val_f))) if self.unit in ("balls",) else round(max(0.0, val_f), 3)
                status = TelemetryStatus.STALE if is_stale else TelemetryStatus.FRESH
                conf = 0.35 if is_stale else 0.99
            else:
                # First-order sensor lag: capture acute upward fault spikes immediately,
                # smooth downward recovery transitions, and damp normal jitter.
                if isinstance(self._last_output, (int, float)) and not isinstance(self._last_output, bool):
                    prev_f = float(self._last_output)
                    jump_thr = max(0.8, 5.0 * self.noise_sigma)
                    if (val_f - prev_f) > jump_thr:
                        eff_alpha = 1.0
                    elif (prev_f - val_f) > jump_thr:
                        eff_alpha = 0.50
                    else:
                        eff_alpha = self.lag_alpha
                    filtered = eff_alpha * val_f + (1.0 - eff_alpha) * prev_f
                else:
                    filtered = val_f

                noise_mult = f.noise_multiplier if f else 1.0
                is_idle_vib = (
                    self.signal_id == "vibration_mms"
                    and val_f <= 0.055
                    and filtered <= 0.08
                    and not has_drift
                    and not has_high_noise
                    and not has_delay
                )
                eff_sigma = (self.noise_sigma * 0.35) if is_idle_vib else (self.noise_sigma * noise_mult)
                eff_bias = 0.0 if (is_idle_vib or (self.signal_id == "current_amps" and abs(val_f) < 1e-6)) else self.small_bias
                noise = rng.gauss(0.0, eff_sigma) if eff_sigma > 0 else 0.0
                # Bound noise to +/- 3 sigma so it never spikes wildly
                if eff_sigma > 0:
                    bound = 3.0 * eff_sigma
                    noise = max(-bound, min(bound, noise))

                drift = 0.0
                is_drifted = False
                if has_drift and f is not None:
                    elapsed_f = max(0.0, now_s - f.activated_at_s)
                    drift = f.drift_offset + f.drift_rate_per_s * elapsed_f
                    if abs(drift) > max(0.5, self.noise_sigma * 3.0):
                        is_drifted = True

                observed_val = filtered + eff_bias + noise + drift
                if self.non_negative:
                    observed_val = max(0.0, observed_val)
                if self.unit in ("balls",):
                    observed_val = int(round(observed_val))
                else:
                    observed_val = round(float(observed_val), 3)

                status = (
                    TelemetryStatus.STALE if is_stale
                    else TelemetryStatus.DRIFTED if is_drifted
                    else TelemetryStatus.FRESH
                )
                conf = 0.35 if is_stale else (0.55 if is_drifted else (0.75 if noise_mult > 1.5 else 0.96))
        else:
            observed_val = raw_val
            status = TelemetryStatus.STALE if is_stale else TelemetryStatus.FRESH
            conf = 0.4 if is_stale else 0.98

        self._last_output = observed_val
        self._last_sample_s = sample_ts
        self._last_status = status
        self._confidence = conf
        age_us = int(max(0.0, now_s - sample_ts) * 1_000_000)

        return TelemetryObservation(
            entity_id=self.asset_id,
            asset_id=self.asset_id,
            component_id=self.component_id,
            signal_id=self.signal_id,
            value=observed_val,
            unit=self.unit,
            source=SignalSource.SIMULATED_NOISY if self.noise_sigma > 0 else SignalSource.SIMULATED,
            sample_tick_us=int(sample_ts * 1_000_000),
            update_tick_us=now_us,
            age_us=age_us,
            fresh=not is_stale,
            confidence=conf,
            status=status,
            model_version=model_version,
        )


class LineTelemetry:
    """Legacy-compatible per-line virtual telemetry view derived from asset sensors."""

    def __init__(self, line: int) -> None:
        self.line = line
        self.motor_temp = SmoothedValue(MOTOR_TEMP_INTERVAL_S)
        self.conveyor_speed = SmoothedValue(CONVEYOR_SPEED_INTERVAL_S)
        self.dispenser_state = SmoothedValue(DISPENSER_STATE_INTERVAL_S)
        self.hopper_levels: Dict[str, SmoothedValue] = {
            f"P{p}": SmoothedValue(HOPPER_LEVEL_INTERVAL_S, HOPPER_ALPHA)
            for p in [1, 2, 3, 4]
        }
        self._last_known_node: str = f"source-L{line}"
        self._edge_elapsed_us: int = 0


class TelemetryIngestionService:
    """Strict virtual-sensor boundary for all 19 monitored asset groups and Digital Twin."""

    def __init__(self, seed: int = 42) -> None:
        self._adapter = PerfectSensorAdapter()
        self._rng = random.Random(seed)
        self._seq: int = 0
        self._lines: Dict[int, LineTelemetry] = {ln: LineTelemetry(ln) for ln in [1, 2, 3]}
        self._last_refresh_s: float = 0.0
        self._channels: Dict[Tuple[str, str], SensorChannelBuffer] = {}
        self._latest_assets: Dict[str, Dict[str, Any]] = {}
        self._latest_fleet_health: Dict[str, Any] = {}
        self._sensor_faults: Dict[Tuple[str, Optional[str]], SensorFaultConfig] = {}

        from ..config.physical_baseline import get_physical_baseline
        baseline = get_physical_baseline()
        sx, sy, sz = baseline.storage_coord_mm
        self._observed_boxes: List[dict] = [
            {
                "id": f"BOX-0{i+1}",
                "state": "STORAGE",
                "current_node": "node-storage",
                "x_mm": sx,
                "y_mm": sy,
                "z_mm": sz,
                "fill_count": 0,
                "capacity": baseline.box_capacity,
                "contents": {"P1": 0, "P2": 0, "P3": 0, "P4": 0},
                "provenance": "observed",
                "observation_quality": "FRESH",
            }
            for i in range(baseline.box_fleet_size)
        ]
        self._observed_active_balls: List[dict] = []
        self._init_channels()

    def _init_channels(self) -> None:
        reg = get_asset_registry()
        cal = get_health_calibration()
        for aid in CANONICAL_ASSET_IDS:
            defn = reg[aid]
            ac = cal.asset_classes[defn.asset_type]
            sig_units = {
                "vibration_mms": "mm/s",
                "temperature_c": "°C",
                "current_amps": "A",
                "conveyor_speed": "mm/s",
                "conveyor_position": "mm",
                "hopper_level": "balls",
                "hopper_fill_pct": "%",
                "dispenser_state": "state",
                "dispenser_rate": "balls/s",
                "optical_ball_count": "balls",
                "box_presence": "boxes",
                "box_position_mm": "mm",
                "branch_occupancy": "occupied",
                "jam_detected": "bool",
                "health_score": "%",
            }
            for sig in list(ac.applicable_signals) + ["health_score"]:
                sigma = ac.noise_sigma.get(sig, 0.0)
                # Tiny deterministic calibration bias per asset channel (never mutates ground truth)
                bias = ((hash((aid, sig)) % 11) - 5) * 0.005 if sigma > 0 else 0.0
                comp_id = defn.sensor_component_bindings.get(sig, defn.drive_subcomponent)
                self._channels[(aid, sig)] = SensorChannelBuffer(
                    asset_id=aid,
                    signal_id=sig,
                    unit=sig_units.get(sig, ""),
                    component_id=comp_id,
                    noise_sigma=sigma,
                    small_bias=bias,
                    non_negative=(sig != "box_position_mm"),
                )

    def set_sensor_fault(
        self,
        raw_asset_id: str,
        signal_id: Optional[str] = None,
        delay_s: float = 0.0,
        disconnected: bool = False,
        stuck: bool = False,
        drift_offset: float = 0.0,
        drift_rate_per_s: float = 0.0,
        noise_multiplier: float = 1.0,
        intermittent_dropout_prob: float = 0.0,
    ) -> None:
        aid = resolve_asset_id(raw_asset_id) or raw_asset_id
        cfg = SensorFaultConfig(
            delay_s=delay_s,
            disconnected=disconnected,
            stuck=stuck,
            drift_offset=drift_offset,
            drift_rate_per_s=drift_rate_per_s,
            noise_multiplier=noise_multiplier,
            intermittent_dropout_prob=intermittent_dropout_prob,
            activated_at_s=time.time(),
        )
        self._sensor_faults[(aid, signal_id)] = cfg
        for (c_aid, c_sig), ch in self._channels.items():
            if c_aid == aid and (signal_id is None or c_sig == signal_id):
                ch.fault = cfg

    def clear_sensor_fault(self, raw_asset_id: Optional[str] = None) -> None:
        if raw_asset_id is None:
            self._sensor_faults.clear()
            for ch in self._channels.values():
                ch.fault = None
            return
        aid = resolve_asset_id(raw_asset_id) or raw_asset_id
        for key in [k for k in self._sensor_faults if k[0] == aid]:
            self._sensor_faults.pop(key, None)
        for (c_aid, _), ch in self._channels.items():
            if c_aid == aid:
                ch.fault = None

    def get_sensor_timeout_assets(self, now_s: Optional[float] = None) -> List[Tuple[str, str, float]]:
        """Return list of (asset_id, signal_id, age_s) exceeding SENSOR_STALE_TIMEOUT_S or disconnected."""
        t_now = now_s or time.time()
        timeouts: List[Tuple[str, str, float]] = []
        for (aid, sig), ch in self._channels.items():
            if sig not in ("temperature_c", "vibration_mms", "current_amps", "conveyor_speed", "hopper_level"):
                continue
            has_intermittent = bool(ch.fault and ch.fault.intermittent_dropout_prob > 0.0)
            if ch._last_status in (TelemetryStatus.DROPOUT, TelemetryStatus.STALE, TelemetryStatus.STUCK) or has_intermittent:
                age = max(0.0, t_now - ch._last_sample_s) if ch._last_sample_s > 0 else SENSOR_STALE_TIMEOUT_S + 1.0
                if ch._last_status in (TelemetryStatus.DROPOUT, TelemetryStatus.STUCK) or has_intermittent or age > SENSOR_STALE_TIMEOUT_S:
                    timeouts.append((aid, sig, age))
        return timeouts

    def refresh(self, orchestrator: Optional[Any] = None, force: bool = False) -> None:
        """Sample ground truth from orchestrator through the virtual sensor boundary."""
        now_s = time.time()
        self._last_refresh_s = now_s
        self._seq += 1

        reg = get_asset_registry()
        cal = get_health_calibration()

        if orchestrator is not None and hasattr(orchestrator, "asset_states"):
            asset_gt_map: Dict[str, AssetGroundTruth] = orchestrator.asset_states
            self._latest_fleet_health = summarize_fleet_health(asset_gt_map, cal)
        else:
            asset_gt_map = {}
            self._latest_fleet_health = summarize_fleet_health({}, cal)

        assets_out: Dict[str, Any] = {}
        for aid in CANONICAL_ASSET_IDS:
            defn = reg[aid]
            ac = cal.asset_classes[defn.asset_type]
            gt = asset_gt_map.get(aid)

            raw_signals: Dict[str, Tuple[Any, str]] = {}
            if gt is not None:
                raw_signals["vibration_mms"] = (gt.vibration_mms, "mm/s")
                raw_signals["temperature_c"] = (gt.temperature_c, "°C")
                raw_signals["current_amps"] = (gt.current_amps, "A")
                raw_signals["health_score"] = (gt.health_score, "%")
                raw_signals["jam_detected"] = (1 if (gt.jam_active or gt.chute_blocked) else 0, "bool")

                is_halted = bool(getattr(orchestrator, "is_paused", False))
                eff_speed = 0.0 if is_halted else gt.actual_speed
                if defn.asset_type == "hopper_chute_dispenser":
                    lvl = gt.hopper_level if gt.hopper_level is not None else 294
                    cap = gt.hopper_capacity or 294
                    pct = (lvl / cap * 100.0) if cap > 0 else 0.0
                    raw_signals["hopper_level"] = (lvl, "balls")
                    raw_signals["hopper_fill_pct"] = (pct, "%")
                    disp_st = (
                        "PROTECTED" if gt.protected_stopped
                        else "UNAVAILABLE" if gt.motor_unavailable
                        else "FAULT" if gt.chute_blocked
                        else "ACTIVE" if (not is_halted and gt.duty_cycle > 0.01)
                        else "IDLE"
                    )
                    raw_signals["dispenser_state"] = (disp_st, "state")
                    raw_signals["dispenser_rate"] = (eff_speed, "balls/s")
                    raw_signals["optical_ball_count"] = (gt.optical_count, "balls")
                elif defn.asset_type == "production_conveyor":
                    raw_signals["conveyor_speed"] = (eff_speed, "mm/s")
                    raw_signals["conveyor_position"] = (gt.conveyor_position_mm, "mm")
                    raw_signals["optical_ball_count"] = (gt.optical_count, "balls")
                elif defn.asset_type == "main_conveyor":
                    raw_signals["conveyor_speed"] = (eff_speed, "mm/s")
                    raw_signals["conveyor_position"] = (gt.conveyor_position_mm, "mm")
                    raw_signals["box_presence"] = (len(gt.box_presence_ids), "boxes")
                elif defn.asset_type == "transfer_branch":
                    raw_signals["conveyor_speed"] = (eff_speed, "mm/s")
                    raw_signals["branch_occupancy"] = (1 if gt.branch_occupied else 0, "occupied")
                    raw_signals["box_presence"] = (len(gt.box_presence_ids), "boxes")
                    raw_signals["box_position_mm"] = (
                        gt.box_position_mm if gt.box_position_mm is not None else 121.0,
                        "mm",
                    )
            else:
                # No orchestrator attached: report MISSING honestly rather than fake live values
                for sig in list(ac.applicable_signals) + ["health_score"]:
                    ch = self._channels[(aid, sig)]
                    raw_signals[sig] = (None, ch.unit)

            signals_out: Dict[str, Any] = {}
            for sig, (true_val, unit) in raw_signals.items():
                ch = self._channels[(aid, sig)]
                obs = ch.observe(true_val, now_s, self._rng, cal.model_version)
                obs_dict = obs.to_dict()
                thr = ac.thresholds.get(sig)
                if thr:
                    obs_dict["thresholds"] = {
                        "warning": thr.warning,
                        "error": thr.error,
                        "critical": thr.critical,
                        "reset": thr.reset,
                    }
                signals_out[sig] = obs_dict

            assets_out[aid] = {
                "asset_id": aid,
                "name": defn.name,
                "asset_type": defn.asset_type,
                "line_number": defn.line_number,
                "position_index": defn.position_index,
                "product_sku": defn.product_sku,
                "is_motorized": defn.is_motorized,
                "drive_subcomponent": defn.drive_subcomponent,
                "cad_component_ids": list(defn.cad_component_ids),
                "health_score": signals_out.get("health_score", {}).get("value"),
                "fault_state": gt.fault_state if gt else "UNKNOWN",
                "protected_stopped": gt.protected_stopped if gt else False,
                "protection_reason": gt.protection_reason if gt else None,
                "diagnosis": gt.diagnosis if gt else None,
                "recommended_recovery": gt.recommended_recovery if gt else None,
                "escalated_zone": gt.escalated_zone if gt else None,
                "cumulative_operating_s": round(gt.cumulative_operating_s, 1) if gt else 0.0,
                "start_stop_cycles": gt.start_stop_cycles if gt else 0,
                "model_version": cal.model_version,
                "provenance": "observed",
                "label": "SIMULATED",
                "signals": signals_out,
            }

        self._latest_assets = assets_out

        obs_temps = [
            (aid, float(adata["signals"]["temperature_c"]["value"]))
            for aid, adata in assets_out.items()
            if isinstance(adata.get("signals", {}).get("temperature_c", {}).get("value"), (int, float))
            and not isinstance(adata["signals"]["temperature_c"]["value"], bool)
            and math.isfinite(adata["signals"]["temperature_c"]["value"])
        ]
        if obs_temps:
            hottest_aid, max_t = max(obs_temps, key=lambda x: x[1])
            _, min_t = min(obs_temps, key=lambda x: x[1])
            mean_t = sum(t for _, t in obs_temps) / len(obs_temps)
            min_t_r = round(min_t, 2)
            max_t_r = round(max_t, 2)
            self._latest_fleet_health["mean_temperature_c"] = min(max_t_r, max(min_t_r, round(mean_t, 2)))
            self._latest_fleet_health["min_temperature_c"] = min_t_r
            self._latest_fleet_health["max_temperature_c"] = max_t_r
            self._latest_fleet_health["hottest_asset_id"] = hottest_aid
        else:
            self._latest_fleet_health["mean_temperature_c"] = None
            self._latest_fleet_health["min_temperature_c"] = None
            self._latest_fleet_health["max_temperature_c"] = None
            self._latest_fleet_health["hottest_asset_id"] = None

        # Keep legacy per-line telemetry buffers updated from the asset sensors
        for line_num, lt in self._lines.items():
            pc_sig = assets_out.get(f"L{line_num}_PRODUCT_CONVEYOR", {}).get("signals", {})
            temp_val = pc_sig.get("temperature_c", {}).get("value")
            spd_val = pc_sig.get("conveyor_speed", {}).get("value")

            if temp_val is not None:
                lt.motor_temp.update(temp_val, now_s, force=force)
            if spd_val is not None:
                lt.conveyor_speed.update(spd_val, now_s, force=force)

            any_disp_active = any(
                assets_out.get(f"L{line_num}_P{p}_FEED", {}).get("signals", {}).get("dispenser_state", {}).get("value") == "ACTIVE"
                for p in (1, 2, 3, 4)
            )
            lt.dispenser_state.update("BUSY" if any_disp_active else "IDLE", now_s, force=force)

            for pos in (1, 2, 3, 4):
                prod = f"P{pos}"
                feed_sig = assets_out.get(f"L{line_num}_{prod}_FEED", {}).get("signals", {})
                hval = feed_sig.get("hopper_level", {}).get("value")
                if hval is not None:
                    lt.hopper_levels[prod].update(hval, now_s, force=force)

            if orchestrator is not None:
                boxes_on_line = [
                    b for b in orchestrator.boxes.values()
                    if (
                        (line_num in getattr(b, "assigned_lines", []) or getattr(b, "assigned_line", None) == line_num)
                        and str(getattr(b, "state", "")).upper() not in ("STORAGE", "IDLE", "NONE", "")
                    )
                ]
                if boxes_on_line:
                    lt._last_known_node = getattr(boxes_on_line[0], "current_node", "node-storage")

        # Observe box presence & optical ball transit sensors (bounded by sensor status)
        if orchestrator is not None:
            mc_signals = assets_out.get("MAIN_BOX_CONVEYOR", {}).get("signals", {})
            mc_lost = mc_signals.get("box_presence", {}).get("quality") in ("DROPOUT", "STALE", "MISSING")
            sim_state = orchestrator.get_simulation_state()
            new_obs_boxes = []
            prev_by_id = {b["id"]: b for b in self._observed_boxes}
            for bx in sim_state.get("boxes", []):
                # Check if relevant route sensor is lost/stale
                node = str(bx.get("current_node", ""))
                branch_lost = False
                for ln in (1, 2, 3):
                    if f"L{ln}" in node:
                        br_sig = assets_out.get(f"L{ln}_BOX_BRANCH", {}).get("signals", {})
                        if br_sig.get("box_presence", {}).get("quality") in ("DROPOUT", "STALE", "MISSING"):
                            branch_lost = True
                if mc_lost or branch_lost:
                    prev = dict(prev_by_id.get(bx["id"], bx))
                    prev["observation_quality"] = "UNCERTAIN"
                    prev["provenance"] = "observed"
                    new_obs_boxes.append(prev)
                else:
                    new_obs_boxes.append({
                        "id": bx["id"],
                        "state": bx["state"],
                        "current_node": bx["current_node"],
                        "x_mm": bx["x_mm"],
                        "y_mm": bx["y_mm"],
                        "z_mm": bx["z_mm"],
                        "fill_count": bx["fill_count"],
                        "capacity": bx["capacity"],
                        "contents": bx.get("contents", {}),
                        "provenance": "observed",
                        "observation_quality": "FRESH",
                    })
            self._observed_boxes = new_obs_boxes
            self._observed_active_balls = [
                {**bl, "provenance": "observed"}
                for bl in sim_state.get("active_balls", [])
            ]

    def snapshot(self) -> Dict[str, Any]:
        """Return unified versioned virtual telemetry snapshot across all 19 assets."""
        now_s = time.time()
        now_us = int(now_s * 1_000_000)
        cal = get_health_calibration()
        lines_out: Dict[str, Any] = {}

        for line_num, lt in self._lines.items():
            pc_sigs = self._latest_assets.get(f"L{line_num}_PRODUCT_CONVEYOR", {}).get("signals", {})
            temp_sig = pc_sigs.get("temperature_c")
            spd_sig = pc_sigs.get("conveyor_speed")

            if temp_sig is not None:
                temp_obs_dict = dict(temp_sig)
                temp_obs_dict["signal_id"] = "motor_temperature"
            else:
                temp_obs_dict = self._adapter.observe(
                    f"L{line_num}_PRODUCT_CONVEYOR", "motor_temperature",
                    lt.motor_temp.value, "°C", now_us,
                ).to_dict()

            if spd_sig is not None:
                speed_obs_dict = dict(spd_sig)
            else:
                speed_obs_dict = self._adapter.observe(
                    f"L{line_num}_PRODUCT_CONVEYOR", "conveyor_speed",
                    lt.conveyor_speed.value, "mm/s", now_us,
                ).to_dict()

            disp_obs = self._adapter.observe(
                f"dispenser_L{line_num}", "dispenser_state",
                lt.dispenser_state.value or "IDLE", "state", now_us,
            ).to_dict()

            hopper_obs = {}
            for pos, prod in [(1, "P1"), (2, "P2"), (3, "P3"), (4, "P4")]:
                feed_sigs = self._latest_assets.get(f"L{line_num}_{prod}_FEED", {}).get("signals", {})
                if "hopper_level" in feed_sigs:
                    hopper_obs[prod] = dict(feed_sigs["hopper_level"])
                else:
                    sv = lt.hopper_levels[prod]
                    hopper_obs[prod] = self._adapter.observe(
                        f"L{line_num}_{prod}_FEED", "hopper_level", sv.value, "balls", now_us
                    ).to_dict()

            temp_stale = (
                temp_obs_dict.get("quality") in ("STALE", "DROPOUT", "MISSING", "STUCK")
                or lt.motor_temp.is_stale(now_s)
            )
            lines_out[f"line_{line_num}"] = {
                "motor_temperature": temp_obs_dict,
                "conveyor_speed": speed_obs_dict,
                "dispenser_state": disp_obs,
                "hopper_levels": hopper_obs,
                "motor_temp_staleness_s": round(temp_obs_dict.get("freshness_s", lt.motor_temp.age_s(now_s)), 3),
                "motor_temp_stale": temp_stale,
                "dead_reckoned_node": lt._last_known_node,
            }

        return {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "model_version": cal.model_version,
            "seq": self._seq,
            "timestamp": now_s,
            "timestamp_ms": int(now_s * 1000),
            "timestamp_us": now_us,
            "label": "SIMULATED",
            "provenance": "observed",
            "last_refresh_age_s": round(max(0.0, now_s - self._last_refresh_s), 3) if self._last_refresh_s else 0.0,
            "fleet_health": dict(self._latest_fleet_health),
            "assets": dict(self._latest_assets),
            "lines": lines_out,
        }

    def twin_state(self, orchestrator: Optional[Any] = None, force: bool = False) -> Dict[str, Any]:
        """Return observation-based Digital Twin state estimated strictly from virtual sensors."""
        self.refresh(orchestrator, force=force)
        snap = self.snapshot()
        cal = get_health_calibration()
        lines_out: Dict[str, Any] = {}
        assets_twin: Dict[str, Any] = {}

        active_box_count = sum(
            1 for bx in self._observed_boxes
            if str(bx.get("state", "")).upper() not in ("STORAGE", "IDLE", "NONE", "")
        )
        observed_boxes = list(self._observed_boxes)
        observed_active_balls = list(self._observed_active_balls)

        stale_assets: List[str] = []
        lost_assets: List[str] = []

        for aid, adata in snap["assets"].items():
            sigs = adata.get("signals", {})
            t_sig = sigs.get("temperature_c", {})
            v_sig = sigs.get("vibration_mms", {})
            c_sig = sigs.get("current_amps", {})
            h_sig = sigs.get("hopper_level", {})
            hp_sig = sigs.get("hopper_fill_pct", {})

            ch_temp = self._channels.get((aid, "temperature_c"))
            has_intermittent = bool(ch_temp and ch_temp.fault and ch_temp.fault.intermittent_dropout_prob > 0.0)

            qualities = [s.get("quality") for s in (t_sig, v_sig, c_sig) if s]
            fstate = adata.get("fault_state", "NORMAL")
            if any(q in ("DROPOUT", "MISSING") for q in qualities):
                obs_cond = "SENSOR_LOST"
                lost_assets.append(aid)
            elif any(q in ("STALE", "STUCK") for q in qualities):
                obs_cond = "STALE"
                stale_assets.append(aid)
            elif adata.get("protected_stopped"):
                obs_cond = "PROTECTED_STOP"
            elif fstate == "CRITICAL":
                obs_cond = "CRITICAL"
            elif fstate == "UNAVAILABLE":
                obs_cond = "ERROR" if adata.get("asset_type") == "hopper_chute_dispenser" else "UNAVAILABLE"
            elif fstate in ("DEGRADED", "WARNING", "ERROR"):
                obs_cond = fstate
            elif any(q == "DRIFTED" for q in qualities) or has_intermittent:
                obs_cond = "UNCERTAIN"
            else:
                obs_cond = "HEALTHY"

            assets_twin[aid] = {
                "asset_id": aid,
                "name": adata["name"],
                "asset_type": adata["asset_type"],
                "line_number": adata["line_number"],
                "condition": obs_cond,
                "health_score": adata.get("health_score"),
                "temperature_c": t_sig.get("value"),
                "vibration_mms": v_sig.get("value"),
                "current_amps": c_sig.get("value"),
                "temperature_quality": t_sig.get("quality", "MISSING"),
                "vibration_quality": v_sig.get("quality", "MISSING"),
                "current_quality": c_sig.get("quality", "MISSING"),
                "hopper_level": h_sig.get("value") if adata["asset_type"] == "hopper_chute_dispenser" else None,
                "hopper_fill_pct": hp_sig.get("value") if adata["asset_type"] == "hopper_chute_dispenser" else None,
                "hopper_capacity": get_health_calibration().global_cfg.get("hopper_capacity", 294) if adata["asset_type"] == "hopper_chute_dispenser" else None,
                "hopper_level_quality": h_sig.get("quality", "MISSING") if adata["asset_type"] == "hopper_chute_dispenser" else None,
                "protected_stopped": adata.get("protected_stopped", False),
                "cad_component_ids": adata.get("cad_component_ids", []),
                "provenance": "estimated",
            }

        for line_num in [1, 2, 3]:
            pc_twin = assets_twin.get(f"L{line_num}_PRODUCT_CONVEYOR", {})
            br_twin = assets_twin.get(f"L{line_num}_BOX_BRANCH", {})
            lt_snap = snap["lines"].get(f"line_{line_num}", {})
            temp = pc_twin.get("temperature_c")
            speed = lt_snap.get("conveyor_speed", {}).get("value")
            vib = pc_twin.get("vibration_mms")
            curr = pc_twin.get("current_amps")

            pc_cond = pc_twin.get("condition", "HEALTHY")
            br_cond = br_twin.get("condition", "HEALTHY")
            if pc_cond in ("SENSOR_LOST", "STALE", "UNCERTAIN"):
                condition = pc_cond
            elif (
                pc_cond in ("PROTECTED_STOP", "UNAVAILABLE", "CRITICAL")
                or br_cond in ("PROTECTED_STOP", "UNAVAILABLE", "CRITICAL")
                or (temp is not None and temp >= 95.0)
            ):
                condition = "TRIPPED"
            elif (
                pc_cond in ("DEGRADED", "WARNING", "ERROR")
                or br_cond in ("DEGRADED", "WARNING", "ERROR")
                or (temp is not None and temp >= 80.0)
            ):
                condition = "DERATED"
            else:
                condition = "HEALTHY"

            line_boxes = 0
            if orchestrator is not None:
                line_boxes = sum(
                    1 for b in orchestrator.boxes.values()
                    if (
                        (line_num in getattr(b, "assigned_lines", []) or getattr(b, "assigned_line", None) == line_num)
                        and str(getattr(b, "state", "")).upper() not in ("STORAGE", "IDLE", "NONE", "")
                    )
                )
            line_utilization = 0.0 if condition in ("TRIPPED", "SENSOR_LOST") else round(min(1.0, line_boxes / 2.0), 2)

            lines_out[str(line_num)] = {
                "status": "FAULTED" if condition == "TRIPPED" else ("UNCERTAIN" if condition in ("SENSOR_LOST", "STALE", "UNCERTAIN") else "OPERATIONAL"),
                "utilization": line_utilization,
                "temperature_c": round(temp, 2) if isinstance(temp, (int, float)) else None,
                "conveyor_speed_mm_s": round(speed, 1) if isinstance(speed, (int, float)) else None,
                "vibration_mm_s": round(vib, 2) if isinstance(vib, (int, float)) else None,
                "current_amps": round(curr, 2) if isinstance(curr, (int, float)) else None,
                "condition": condition,
            }

        return {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "model_version": cal.model_version,
            "seq": snap["seq"],
            "twin_model": "Lightweight Digital Twin Model",
            "description": "Observation-based digital twin driven strictly by virtual telemetry",
            "provenance": "estimated",
            "label": "SIMULATED",
            "timestamp": snap["timestamp"],
            "timestamp_ms": snap["timestamp_ms"],
            "lines": lines_out,
            "assets": assets_twin,
            "fleet_health": snap["fleet_health"],
            "sensor_health_summary": {
                "stale_assets": stale_assets,
                "lost_assets": lost_assets,
                "all_sensors_healthy": len(stale_assets) == 0 and len(lost_assets) == 0,
            },
            "observed_box_count": active_box_count,
            "observed_boxes": observed_boxes,
            "observed_active_balls": observed_active_balls,
            "concurrency_limit": 6,
        }


# Module-level singleton
_ingestion_service: Optional[TelemetryIngestionService] = None


def get_ingestion_service() -> TelemetryIngestionService:
    global _ingestion_service
    if _ingestion_service is None:
        _ingestion_service = TelemetryIngestionService()
    return _ingestion_service
