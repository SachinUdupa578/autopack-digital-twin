"""Virtual Telemetry Layer models and unified schema definitions.

- NO physical sensors — all readings are causally derived from simulation.
- Every observation is explicitly tagged SIMULATED / observed.
- Missing, stale, stuck, drifted, and dropped samples are represented honestly.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

TELEMETRY_SCHEMA_VERSION = "1.0.0"


class TelemetryStatus(str, Enum):
    FRESH = "FRESH"
    STALE = "STALE"
    DROPOUT = "DROPOUT"
    MISSING = "MISSING"
    STUCK = "STUCK"
    DRIFTED = "DRIFTED"
    INVALID = "INVALID"
    SIMULATED_PERFECT = "SIMULATED_PERFECT"


class SignalSource(str, Enum):
    SIMULATED_PERFECT = "SIMULATED_PERFECT"
    SIMULATED = "SIMULATED"
    SIMULATED_NOISY = "SIMULATED_NOISY"


@dataclass
class SensorFaultConfig:
    """Explicit fault/degradation parameters for a simulated sensor channel."""
    delay_s: float = 0.0
    disconnected: bool = False
    stuck: bool = False
    drift_offset: float = 0.0
    drift_rate_per_s: float = 0.0
    noise_multiplier: float = 1.0
    intermittent_dropout_prob: float = 0.0
    activated_at_s: float = 0.0


@dataclass
class TelemetryObservation:
    entity_id: str
    signal_id: str
    value: Any
    unit: str
    source: SignalSource
    sample_tick_us: int
    update_tick_us: int
    age_us: int
    fresh: bool
    confidence: float
    status: TelemetryStatus
    telemetry_config_version: str = TELEMETRY_SCHEMA_VERSION
    label: str = "SIMULATED"
    asset_id: Optional[str] = None
    component_id: Optional[str] = None
    provenance: str = "observed"
    model_version: str = "health-model-v1.0.0"

    def to_dict(self) -> dict:
        return {
            "entity_id": self.entity_id,
            "asset_id": self.asset_id or self.entity_id,
            "component_id": self.component_id,
            "signal_id": self.signal_id,
            "value": self.value,
            "unit": self.unit,
            "source": self.source.value,
            "sample_tick_us": self.sample_tick_us,
            "update_tick_us": self.update_tick_us,
            "timestamp_ms": self.update_tick_us // 1000,
            "age_us": self.age_us,
            "freshness_s": round(self.age_us / 1_000_000.0, 3),
            "fresh": self.fresh,
            "confidence": round(self.confidence, 3),
            "status": self.status.value,
            "quality": self.status.value,
            "telemetry_config_version": self.telemetry_config_version,
            "model_version": self.model_version,
            "provenance": self.provenance,
            "label": self.label,
        }


@dataclass
class SignalDefinition:
    signal_id: str
    entity_type: str
    description: str
    unit: str
    sampling_interval_us: int
    max_age_us: int
    confidence_threshold: float
    stale_policy: str = "last_known"
    invalid_reading_policy: str = "mark_invalid"
    provenance: str = "SIMULATED"


SIGNAL_REGISTRY: dict[str, SignalDefinition] = {
    "vibration_mms": SignalDefinition(
        signal_id="vibration_mms",
        entity_type="motorized_drive",
        description="Motor/drive vibration velocity RMS (mm/s)",
        unit="mm/s",
        sampling_interval_us=100_000,
        max_age_us=5_000_000,
        confidence_threshold=0.8,
        provenance="SIMULATED",
    ),
    "temperature_c": SignalDefinition(
        signal_id="temperature_c",
        entity_type="motorized_drive",
        description="Drive motor winding temperature (°C)",
        unit="°C",
        sampling_interval_us=500_000,
        max_age_us=5_000_000,
        confidence_threshold=0.8,
        provenance="SIMULATED",
    ),
    "current_amps": SignalDefinition(
        signal_id="current_amps",
        entity_type="motorized_drive",
        description="Drive motor load current (A)",
        unit="A",
        sampling_interval_us=100_000,
        max_age_us=5_000_000,
        confidence_threshold=0.8,
        provenance="SIMULATED",
    ),
    "motor_temperature": SignalDefinition(
        signal_id="motor_temperature",
        entity_type="dispenser",
        description="Line motor temperature alias (°C)",
        unit="°C",
        sampling_interval_us=1_000_000,
        max_age_us=5_000_000,
        confidence_threshold=0.8,
        provenance="SIMULATED",
    ),
    "ambient_temperature": SignalDefinition(
        signal_id="ambient_temperature",
        entity_type="environment",
        description="Ambient temperature in °C",
        unit="°C",
        sampling_interval_us=2_000_000,
        max_age_us=10_000_000,
        confidence_threshold=0.8,
        provenance="SIMULATED",
    ),
    "conveyor_speed": SignalDefinition(
        signal_id="conveyor_speed",
        entity_type="conveyor",
        description="Conveyor belt encoder speed (mm/s)",
        unit="mm/s",
        sampling_interval_us=200_000,
        max_age_us=5_000_000,
        confidence_threshold=0.8,
        provenance="SIMULATED",
    ),
    "conveyor_position": SignalDefinition(
        signal_id="conveyor_position",
        entity_type="conveyor",
        description="Conveyor belt cumulative encoder phase (mm)",
        unit="mm",
        sampling_interval_us=200_000,
        max_age_us=5_000_000,
        confidence_threshold=0.8,
        provenance="SIMULATED",
    ),
    "hopper_level": SignalDefinition(
        signal_id="hopper_level",
        entity_type="hopper",
        description="Current ball count in hopper (balls)",
        unit="balls",
        sampling_interval_us=500_000,
        max_age_us=5_000_000,
        confidence_threshold=0.75,
        provenance="SIMULATED",
    ),
    "hopper_fill_pct": SignalDefinition(
        signal_id="hopper_fill_pct",
        entity_type="hopper",
        description="Hopper fill level percentage (%)",
        unit="%",
        sampling_interval_us=500_000,
        max_age_us=5_000_000,
        confidence_threshold=0.75,
        provenance="SIMULATED",
    ),
    "dispenser_state": SignalDefinition(
        signal_id="dispenser_state",
        entity_type="dispenser",
        description="Dispenser operational state",
        unit="state",
        sampling_interval_us=200_000,
        max_age_us=5_000_000,
        confidence_threshold=0.9,
        provenance="SIMULATED",
    ),
    "dispenser_rate": SignalDefinition(
        signal_id="dispenser_rate",
        entity_type="dispenser",
        description="Dispenser actuation rate (balls/s)",
        unit="balls/s",
        sampling_interval_us=200_000,
        max_age_us=5_000_000,
        confidence_threshold=0.85,
        provenance="SIMULATED",
    ),
    "optical_ball_count": SignalDefinition(
        signal_id="optical_ball_count",
        entity_type="chute",
        description="Optical chute/belt ball counter (balls)",
        unit="balls",
        sampling_interval_us=200_000,
        max_age_us=5_000_000,
        confidence_threshold=0.85,
        provenance="SIMULATED",
    ),
    "box_presence": SignalDefinition(
        signal_id="box_presence",
        entity_type="conveyor",
        description="Detected active boxes on conveyor/branch",
        unit="boxes",
        sampling_interval_us=100_000,
        max_age_us=5_000_000,
        confidence_threshold=0.9,
        provenance="SIMULATED",
    ),
    "box_position_mm": SignalDefinition(
        signal_id="box_position_mm",
        entity_type="transfer_branch",
        description="Box lateral position along branch (mm)",
        unit="mm",
        sampling_interval_us=100_000,
        max_age_us=5_000_000,
        confidence_threshold=0.85,
        provenance="SIMULATED",
    ),
    "branch_occupancy": SignalDefinition(
        signal_id="branch_occupancy",
        entity_type="transfer_branch",
        description="Branch occupancy sensor (0/1)",
        unit="occupied",
        sampling_interval_us=100_000,
        max_age_us=5_000_000,
        confidence_threshold=0.9,
        provenance="SIMULATED",
    ),
    "jam_detected": SignalDefinition(
        signal_id="jam_detected",
        entity_type="all",
        description="Jam / obstruction binary sensor (0/1)",
        unit="bool",
        sampling_interval_us=100_000,
        max_age_us=5_000_000,
        confidence_threshold=0.9,
        provenance="SIMULATED",
    ),
    "health_score": SignalDefinition(
        signal_id="health_score",
        entity_type="all",
        description="Derived asset health index (0-100%)",
        unit="%",
        sampling_interval_us=1_000_000,
        max_age_us=5_000_000,
        confidence_threshold=0.8,
        provenance="SIMULATED",
    ),
}


class PerfectSensorAdapter:
    """Pass-through adapter for counterfactual/baseline sensor tests."""

    def __init__(self, config_version: str = TELEMETRY_SCHEMA_VERSION) -> None:
        self._config_version = config_version

    def observe(
        self,
        entity_id: str,
        signal_id: str,
        true_value: Any,
        unit: str,
        tick_us: int,
        asset_id: Optional[str] = None,
        component_id: Optional[str] = None,
    ) -> TelemetryObservation:
        return TelemetryObservation(
            entity_id=entity_id,
            asset_id=asset_id or entity_id,
            component_id=component_id,
            signal_id=signal_id,
            value=true_value,
            unit=unit,
            source=SignalSource.SIMULATED_PERFECT,
            sample_tick_us=tick_us,
            update_tick_us=tick_us,
            age_us=0,
            fresh=True,
            confidence=1.0,
            status=TelemetryStatus.SIMULATED_PERFECT,
            telemetry_config_version=self._config_version,
        )
