"""Box geometry and capacity arithmetic.

Section 7 requirements:
- Starting candidate: 5×4×2 grid, 40-ball capacity
- Ball diameter: 3,000 µm
- Pitch: 3,050 µm
- Integer micrometres throughout
- Exact integer capacity: N = max(0, (U - d) // p + 1)
"""
from __future__ import annotations

from dataclasses import dataclass

BALL_DIAMETER_UM = 3000
BALL_PITCH_UM = 3050

CANDIDATE_GRID_X = 5
CANDIDATE_GRID_Y = 4
CANDIDATE_GRID_Z = 2
CANDIDATE_CAPACITY = CANDIDATE_GRID_X * CANDIDATE_GRID_Y * CANDIDATE_GRID_Z  # 40

CANDIDATE_CAVITY_X_UM = 15200  # 15.20 mm
CANDIDATE_CAVITY_Y_UM = 12150  # 12.15 mm
CANDIDATE_CAVITY_Z_UM = 6050   # 6.05 mm


def capacity_in_dimension(usable_um: int) -> int:
    """Exact integer floor division for ball capacity along one dimension."""
    if usable_um < BALL_DIAMETER_UM:
        return 0
    return max(0, (usable_um - BALL_DIAMETER_UM) // BALL_PITCH_UM + 1)


def box_capacity(cavity_x_um: int, cavity_y_um: int, cavity_z_um: int) -> tuple[int, int, int, int]:
    nx = capacity_in_dimension(cavity_x_um)
    ny = capacity_in_dimension(cavity_y_um)
    nz = capacity_in_dimension(cavity_z_um)
    return nx, ny, nz, nx * ny * nz


@dataclass
class BoxGeometry:
    cavity_x_um: int
    cavity_y_um: int
    cavity_z_um: int
    wall_thickness_um: int = 1000
    floor_thickness_um: int = 1000
    provenance: str = "DESIGNED"

    @property
    def nx(self) -> int:
        return capacity_in_dimension(self.cavity_x_um)

    @property
    def ny(self) -> int:
        return capacity_in_dimension(self.cavity_y_um)

    @property
    def nz(self) -> int:
        return capacity_in_dimension(self.cavity_z_um)

    @property
    def capacity(self) -> int:
        return self.nx * self.ny * self.nz

    @property
    def outer_x_um(self) -> int:
        return self.cavity_x_um + 2 * self.wall_thickness_um

    @property
    def outer_y_um(self) -> int:
        return self.cavity_y_um + 2 * self.wall_thickness_um

    @property
    def outer_z_um(self) -> int:
        return self.cavity_z_um + self.floor_thickness_um


CANDIDATE_BOX = BoxGeometry(
    cavity_x_um=CANDIDATE_CAVITY_X_UM,
    cavity_y_um=CANDIDATE_CAVITY_Y_UM,
    cavity_z_um=CANDIDATE_CAVITY_Z_UM,
    provenance="DESIGNED",
)
