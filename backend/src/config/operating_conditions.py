"""Operating Condition Register (Section 8).

Every input contains: name, unit, range, default, source, provenance, approval_state, affected_model, documented_effect.
Machine health is a DERIVED output, never manually entered.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from .provenance import ConfigValue, Provenance, ApprovalState


@dataclass
class OperatingCondition(ConfigValue):
    """One operating condition input."""
    min_value: Any = None
    max_value: Any = None
    affected_model: str = ""
    documented_effect: str = ""
    locked: bool = False  # Locked during active session

    def set_locked(self, locked: bool) -> None:
        self.locked = locked


def build_initial_conditions() -> dict[str, OperatingCondition]:
    """Build the initial proposed operating conditions."""
    return {
        "ambient_temperature_c": OperatingCondition(
            name="ambient_temperature_c",
            value=25.0,
            unit="°C",
            provenance=Provenance.ASSUMED,
            source="operator_input",
            reason="Default reference ambient temperature",
            min_value=10.0,
            max_value=50.0,
            affected_model="thermal",
            documented_effect="Affects motor equilibrium temperature T_eq = T_a + ΔT_max·u",
        ),
        "dispense_rate_balls_per_s": OperatingCondition(
            name="dispense_rate_balls_per_s",
            value=10.0,
            unit="balls/s",
            provenance=Provenance.ASSUMED,
            source="design_proposal",
            reason="Assumed nominal dispense rate; to be calibrated",
            min_value=1.0,
            max_value=50.0,
            affected_model="simulation",
            documented_effect="Controls filling time per box",
        ),
        "conveyor_speed_mm_per_s": OperatingCondition(
            name="conveyor_speed_mm_per_s",
            value=50.0,
            unit="mm/s",
            provenance=Provenance.ASSUMED,
            source="design_proposal",
            reason="Assumed nominal conveyor speed",
            min_value=5.0,
            max_value=200.0,
            affected_model="simulation",
            documented_effect="Controls box transit time between nodes",
        ),
        "motor_time_constant_s": OperatingCondition(
            name="motor_time_constant_s",
            value=300.0,
            unit="s",
            provenance=Provenance.ASSUMED,
            source="design_proposal",
            reason="Assumed motor thermal time constant; no datasheet available",
            min_value=10.0,
            max_value=3600.0,
            affected_model="thermal",
            documented_effect="Controls motor heating/cooling rate (τ in thermal equation)",
        ),
        "motor_delta_t_max_c": OperatingCondition(
            name="motor_delta_t_max_c",
            value=60.0,
            unit="°C",
            provenance=Provenance.ASSUMED,
            source="design_proposal",
            reason="Assumed maximum temperature rise at full duty; no datasheet available",
            min_value=10.0,
            max_value=150.0,
            affected_model="thermal",
            documented_effect="ΔT_max in thermal equation; determines T_eq at full load",
        ),
    }
