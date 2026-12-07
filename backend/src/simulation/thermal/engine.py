"""First-order dispenser motor thermal model.

Section 9 requirements:
  dT_m/dt = (T_a + ΔT_max·u - T_m) / τ

Closed-form solution between events:
  T_m(t+Δt) = T_eq + (T_m(t) - T_eq) * exp(-Δt/τ)
  where T_eq = T_a + ΔT_max * u

Units:
- Time: signed 64-bit integer microseconds
- Temperature: integer milli-°C
- Duty: integer PPM (0 to 1_000_000)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .exp_table import exp_neg_x_fixed, FIXED_POINT_SCALE

US_PER_S = 1_000_000
MDEG_PER_DEG = 1000
PPM_SCALE = 1_000_000


@dataclass
class ThermalParams:
    """Motor thermal parameters in integer milli-°C and microseconds."""
    tau_us: int = 300_000_000         # 300 s
    delta_t_max_mdeg: int = 60_000    # 60 °C rise
    t_rated_mdeg: int = 100_000       # 100 °C
    t_derate_mdeg: int = 80_000       # 80 °C derate
    t_trip_mdeg: int = 95_000         # 95 °C trip
    t_reset_mdeg: int = 70_000        # 70 °C reset (hysteresis)
    provenance: str = "ASSUMED"


@dataclass
class ThermalState:
    """Runtime thermal state of a single dispenser motor."""
    motor_id: str
    t_motor_mdeg: int
    t_ambient_mdeg: int
    duty_ppm: int
    last_tick_us: int
    tripped: bool = False
    derated: bool = False
    generation: int = 0


def advance_thermal(
    state: ThermalState,
    params: ThermalParams,
    to_tick_us: int,
    new_ambient_mdeg: Optional[int] = None,
    new_duty_ppm: Optional[int] = None,
) -> ThermalState:
    """Advance thermal state to to_tick_us using the closed-form deterministic solution."""
    dt_us = to_tick_us - state.last_tick_us
    if dt_us < 0:
        raise ValueError(f"Cannot advance backward: {state.last_tick_us} -> {to_tick_us}")
    if dt_us == 0 and new_ambient_mdeg is None and new_duty_ppm is None:
        return state

    t_ambient = state.t_ambient_mdeg
    duty = state.duty_ppm
    t_eq_mdeg = t_ambient + (params.delta_t_max_mdeg * duty) // PPM_SCALE

    exp_val = exp_neg_x_fixed(x_num=dt_us, x_den=params.tau_us)
    delta = state.t_motor_mdeg - t_eq_mdeg
    t_new_mdeg = t_eq_mdeg + (delta * exp_val) // FIXED_POINT_SCALE

    # Check derating and trip transitions
    is_tripped = state.tripped
    is_derated = state.derated

    if not is_tripped and t_new_mdeg >= params.t_trip_mdeg:
        is_tripped = True
        is_derated = True
    elif is_tripped and t_new_mdeg <= params.t_reset_mdeg:
        is_tripped = False
        is_derated = False
    elif not is_derated and t_new_mdeg >= params.t_derate_mdeg:
        is_derated = True

    return ThermalState(
        motor_id=state.motor_id,
        t_motor_mdeg=t_new_mdeg,
        t_ambient_mdeg=new_ambient_mdeg if new_ambient_mdeg is not None else state.t_ambient_mdeg,
        duty_ppm=new_duty_ppm if new_duty_ppm is not None else state.duty_ppm,
        last_tick_us=to_tick_us,
        tripped=is_tripped,
        derated=is_derated,
        generation=state.generation,
    )


def find_crossing_tick(
    state: ThermalState,
    params: ThermalParams,
    threshold_mdeg: int,
    rising: bool,
    start_tick_us: int,
    end_tick_us: int,
) -> Optional[int]:
    """Binary search over integer ticks to find exact threshold crossing tick."""
    end_state = advance_thermal(state, params, end_tick_us)
    if rising:
        if state.t_motor_mdeg >= threshold_mdeg:
            return start_tick_us
        if end_state.t_motor_mdeg < threshold_mdeg:
            return None
    else:
        if state.t_motor_mdeg <= threshold_mdeg:
            return start_tick_us
        if end_state.t_motor_mdeg > threshold_mdeg:
            return None

    lo, hi = start_tick_us, end_tick_us
    while lo < hi:
        mid = (lo + hi) // 2
        mid_state = advance_thermal(state, params, mid)
        if rising:
            if mid_state.t_motor_mdeg < threshold_mdeg:
                lo = mid + 1
            else:
                hi = mid
        else:
            if mid_state.t_motor_mdeg > threshold_mdeg:
                lo = mid + 1
            else:
                hi = mid
    return lo
