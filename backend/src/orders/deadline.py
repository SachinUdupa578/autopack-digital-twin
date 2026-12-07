"""Deadline calculator — deterministic unloaded cycle time estimator.

Section 3 requirements:
- Shadow execution with idle factory, all 3 lines operational
- Deterministic reference-allocation (not a third agent)
- S_standard = ceil(1.50 * E)
- S_rush = ceil(1.15 * E)
- Multipliers are ASSUMED policy defaults
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DeadlinePolicy:
    standard_multiplier_ppm: int = 1_500_000   # 1.50 ×
    rush_multiplier_ppm: int = 1_150_000        # 1.15 ×
    version: str = "0.1.0"
    provenance: str = "ASSUMED"

    def calculate_deadline_us(
        self,
        unloaded_cycle_time_us: int,
        order_type: str,
    ) -> int:
        multiplier_ppm = self.rush_multiplier_ppm if order_type == "rush" else self.standard_multiplier_ppm
        return (unloaded_cycle_time_us * multiplier_ppm + 999_999) // 1_000_000


class UnloadedCycleTimeEstimator:
    """Deterministic shadow estimator for unloaded cycle time."""

    DISPENSE_RATE_BALLS_PER_S = 10
    BOX_TRAVEL_S_PER_SEGMENT = 5
    FEED_SEGMENTS = 3
    BOX_CAPACITY = 80

    def estimate(
        self,
        items: dict[str, int],
        policy: DeadlinePolicy,
        order_type: str,
    ) -> tuple[int, int]:
        total_balls = sum(items.values())
        if total_balls == 0:
            return 0, 0
        
        loads = (total_balls + self.BOX_CAPACITY - 1) // self.BOX_CAPACITY
        balls_per_load = min(total_balls, self.BOX_CAPACITY)
        dispense_time_s = balls_per_load / self.DISPENSE_RATE_BALLS_PER_S
        travel_time_s = self.BOX_TRAVEL_S_PER_SEGMENT * self.FEED_SEGMENTS
        time_per_load_s = dispense_time_s + travel_time_s
        
        parallel_cycles = (loads + 2) // 3
        total_time_s = parallel_cycles * time_per_load_s
        
        cycle_time_us = int(total_time_s * 1_000_000)
        deadline_us = policy.calculate_deadline_us(cycle_time_us, order_type)
        return cycle_time_us, deadline_us
