"""Loader for versioned physical baseline and CAD-aligned route calibration."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, Tuple


@dataclass(frozen=True)
class PhysicalBaselineConfig:
    schema_version: str
    initial_balls_per_hopper: int
    hopper_capacity: int
    lines_count: int
    hoppers_per_line: int
    total_hoppers: int
    inventory_status: str
    ball_diameter_mm: float
    ball_pitch_mm: float
    ball_diameter_status: str
    box_fleet_size: int
    box_capacity: int
    box_dimensions_mm: Tuple[float, float, float]
    max_per_sku: int
    main_conveyor_x_mm: float
    main_conveyor_y_top_mm: float
    box_center_y_mm: float
    storage_z_mm: float
    terminal_sink_z_mm: float
    filling_x_mm: float
    production_discharge_x_mm: float
    line_z_mm: Dict[int, float]
    hopper_x_mm: Dict[int, float]

    @property
    def total_initial_balls(self) -> int:
        return self.total_hoppers * self.initial_balls_per_hopper

    @property
    def storage_coord_mm(self) -> Tuple[float, float, float]:
        return (self.main_conveyor_x_mm, self.box_center_y_mm, self.storage_z_mm)


def _find_baseline_path() -> Path:
    candidates = [
        Path("config/physical_baseline.json"),
        Path("../config/physical_baseline.json"),
        Path(__file__).resolve().parents[3] / "config" / "physical_baseline.json",
    ]
    for p in candidates:
        if p.exists():
            return p.resolve()
    raise FileNotFoundError("config/physical_baseline.json not found")


@lru_cache
def get_physical_baseline() -> PhysicalBaselineConfig:
    path = _find_baseline_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    inv = data["inventory_baseline"]
    ball = data["ball_geometry"]
    fleet = data["box_fleet"]
    cal = data["cad_route_calibration"]
    dims = fleet["box_dimensions_mm"]
    return PhysicalBaselineConfig(
        schema_version=data["schema_version"],
        initial_balls_per_hopper=int(inv["initial_balls_per_hopper"]),
        hopper_capacity=int(inv["hopper_capacity"]),
        lines_count=int(inv["lines_count"]),
        hoppers_per_line=int(inv["hoppers_per_line"]),
        total_hoppers=int(inv["total_hoppers"]),
        inventory_status=str(inv["status"]),
        ball_diameter_mm=float(ball["diameter_mm"]),
        ball_pitch_mm=float(ball["pitch_mm"]),
        ball_diameter_status=str(ball["status"]),
        box_fleet_size=int(fleet["fleet_size"]),
        box_capacity=int(fleet["box_capacity"]),
        box_dimensions_mm=(float(dims[0]), float(dims[1]), float(dims[2])),
        max_per_sku=int(fleet["max_per_sku"]),
        main_conveyor_x_mm=float(cal["main_conveyor_x_mm"]),
        main_conveyor_y_top_mm=float(cal["main_conveyor_y_top_mm"]),
        box_center_y_mm=float(cal["box_center_y_mm"]),
        storage_z_mm=float(cal["storage_z_mm"]),
        terminal_sink_z_mm=float(cal["terminal_sink_z_mm"]),
        filling_x_mm=float(cal["filling_x_mm"]),
        production_discharge_x_mm=float(cal["production_discharge_x_mm"]),
        line_z_mm={int(k): float(v) for k, v in cal["line_z_mm"].items()},
        hopper_x_mm={int(k): float(v) for k, v in cal["hopper_x_mm"].items()},
    )
