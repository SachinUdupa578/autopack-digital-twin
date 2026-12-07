"""Production Orchestrator data models.

Defines boxes, batches, orders, and lines for live discrete event simulation.
Adheres to Part 2 contract:
- 6 reusable boxes (BOX-01 to BOX-06), capacity 80 balls each.
- Initial storage at node-storage: overlapping in storage only.
- 1 box per order (max order 80 balls total, max 20 per SKU).
- 3 lines with sequential line visits.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List, Dict, Set


class BoxState(str, Enum):
    STORAGE = "STORAGE"           # In common storage stack
    DISPATCHED = "DISPATCHED"     # Dispatched and entering main conveyor
    IN_TRANSIT = "IN_TRANSIT"     # Moving along edge
    BRANCH_ENTRY = "BRANCH_ENTRY" # Moving on perpendicular branch to filling station
    FILLING = "FILLING"           # Stopped at line filling station
    BRANCH_RETURN = "BRANCH_RETURN" # Reversing along same branch to main conveyor
    TERMINAL = "TERMINAL"         # Arrived at terminal sink, verifying delivery
    COMPLETED = "COMPLETED"


class BatchState(str, Enum):
    PENDING = "PENDING"
    ALLOCATED = "ALLOCATED"
    DISPATCHED = "DISPATCHED"
    FILLING = "FILLING"
    RETURNING = "RETURNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


@dataclass
class ProductionBox:
    box_id: str
    capacity: int = 80
    current_node: str = "node-storage"
    target_node: Optional[str] = None
    state: BoxState = BoxState.STORAGE
    current_edge: Optional[str] = None
    edge_from_node: Optional[str] = None
    edge_to_node: Optional[str] = None
    edge_start_tick_us: int = 0
    edge_duration_us: int = 0
    edge_progress_ratio: float = 0.0
    pending_edges: List[str] = field(default_factory=list)
    pending_target_node: Optional[str] = None
    balls: List[str] = field(default_factory=list)  # Ball IDs currently in box
    assigned_order_id: Optional[str] = None
    assigned_batch_id: Optional[str] = None
    assigned_lines: List[int] = field(default_factory=list) # e.g. [1, 2]
    current_line_index: int = 0

    # Physical 3D coordinates in SolidWorks canonical frame (mm) - aligned with MC1 storage
    x_mm: float = 121.0
    y_mm: float = -29.0
    z_mm: float = 28.0
    rotation_deg: float = 0.0

    @property
    def fill_count(self) -> int:
        return len(self.balls)

    @property
    def is_full(self) -> bool:
        return len(self.balls) >= self.capacity

    def get_contents_by_sku(self, ledger_balls: dict) -> Dict[str, int]:
        counts = {"P1": 0, "P2": 0, "P3": 0, "P4": 0}
        for bid in self.balls:
            ball = ledger_balls.get(bid)
            if ball:
                p_val = ball.product.value if hasattr(ball.product, "value") else str(ball.product)
                counts[p_val] = counts.get(p_val, 0) + 1
        return counts


@dataclass
class ProductionBatch:
    batch_id: str
    order_id: str
    batch_index: int = 1
    total_loads: int = 1
    items_to_fill: Dict[str, int] = field(default_factory=dict)  # e.g. {"P1": 10, "P2": 5}
    line_allocations: Dict[int, Dict[str, int]] = field(default_factory=dict) # line -> {prod: count}
    lines_sequence: List[int] = field(default_factory=list) # e.g. [1, 2]
    box_id: Optional[str] = None
    state: BatchState = BatchState.PENDING
    allocated_ball_ids: List[str] = field(default_factory=list)
    filled_ball_ids: List[str] = field(default_factory=list)
    start_tick_us: Optional[int] = None
    complete_tick_us: Optional[int] = None

    @property
    def line(self) -> Optional[int]:
        return self.lines_sequence[0] if self.lines_sequence else None

    @property
    def assigned_line(self) -> Optional[int]:
        return self.line


@dataclass
class OrchestratorOrder:
    order_id: str
    customer_id: str
    requested_items: Dict[str, int]  # product -> count
    order_type: str = "standard"     # "standard" | "rush"
    state: str = "ACCEPTED"          # "ACCEPTED", "IN_PRODUCTION", "COMPLETED", "CANCELLED"
    batches: List[ProductionBatch] = field(default_factory=list)
    created_at_us: int = 0
    deadline_us: int = 0
    completed_at_us: Optional[int] = None
    assigned_box_id: Optional[str] = None

    @property
    def total_balls(self) -> int:
        return sum(self.requested_items.values())

    @property
    def filled_balls(self) -> int:
        return sum(len(b.filled_ball_ids) for b in self.batches)

    @property
    def is_fully_completed(self) -> bool:
        return (
            len(self.batches) > 0
            and all(b.state == BatchState.COMPLETED for b in self.batches)
        )
