"""Ball inventory models, containment tracking, and atomic ledger.

Section 12 & Part 2 Requirements:
- Each ball: unique ID, product, colour, source receipt, original hopper,
  current location, lifecycle state, reservation/batch/order association.
- Conservation invariant:
  initial (3,528) = hopper_available + feed_in_transit + box_WIP + delivered + scrap_loss
- 12 hoppers: 294 balls per primary hopper (3 × 4 × 294 = 3,528 total initial balls)
- Ball diameter: 3 mm nominal.
- Atomic multi-SKU reservations: complete rollback if any SKU is unavailable.
- Discrete tracking of balls in transit on chutes and conveyors.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple

from ..config.physical_baseline import get_physical_baseline


class BallState(str, Enum):
    AVAILABLE = "AVAILABLE"
    RESERVED = "RESERVED"
    IN_TRANSFER = "IN_TRANSFER"
    IN_BOX = "IN_BOX"
    SHIPPED = "SHIPPED"
    SCRAPPED = "SCRAPPED"


class Product(str, Enum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"
    P4 = "P4"


PRODUCT_COLOURS = {
    Product.P1: "Red",
    Product.P2: "Yellow",
    Product.P3: "Blue",
    Product.P4: "Green",
}

PRODUCT_HEX = {
    Product.P1: "#ef4444",
    Product.P2: "#eab308",
    Product.P3: "#3b82f6",
    Product.P4: "#22c55e",
}

_BASELINE = get_physical_baseline()
LINES = (1, 2, 3)
POSITIONS = (1, 2, 3, 4)
HOPPER_CAPACITY = _BASELINE.hopper_capacity
INITIAL_BALLS_PER_HOPPER = _BASELINE.initial_balls_per_hopper
TOTAL_HOPPERS = _BASELINE.total_hoppers
TOTAL_INITIAL_BALLS = _BASELINE.total_initial_balls
BALL_DIAMETER_MM = _BASELINE.ball_diameter_mm

POSITION_TO_PRODUCT = {
    1: Product.P1,
    2: Product.P2,
    3: Product.P3,
    4: Product.P4,
}

PRODUCT_TO_POSITION = {
    Product.P1: 1,
    Product.P2: 2,
    Product.P3: 3,
    Product.P4: 4,
}


def make_hopper_id(line: int, position: int) -> str:
    return f"hopper-L{line}-P{position}"


def make_ball_id(hopper_id: str, index: int) -> str:
    raw = f"{hopper_id}:{index:04d}"
    h = hashlib.sha256(raw.encode()).hexdigest()[:8]
    return f"ball-{h}-{index:04d}"


@dataclass
class HopperConfig:
    hopper_id: str
    line: int
    position: int
    product: Product
    capacity: int = HOPPER_CAPACITY
    cad_component_id: Optional[str] = None
    provenance: str = "CAD"


@dataclass
class Ball:
    ball_id: str
    product: Product
    source_receipt_id: str
    original_hopper_id: str
    current_location: str
    state: BallState
    reservation_id: Optional[str] = None
    batch_id: Optional[str] = None
    order_id: Optional[str] = None
    box_id: Optional[str] = None
    created_at_us: int = 0
    updated_at_us: int = 0

    # Physical position in mm for 3D visualization / containment
    x_mm: float = 0.0
    y_mm: float = 0.0
    z_mm: float = 0.0

    @property
    def colour(self) -> str:
        return PRODUCT_COLOURS[self.product]

    @property
    def hex_color(self) -> str:
        return PRODUCT_HEX[self.product]


@dataclass
class BallTransitInfo:
    ball_id: str
    product: Product
    line: int
    position: int
    box_id: str
    stage: str  # "chute" or "belt"
    start_tick_us: int
    duration_us: int
    x_mm: float = 0.0
    y_mm: float = 0.0
    z_mm: float = 0.0


class InventoryLedger:
    """Authoritative inventory ledger with atomic multi-SKU reservations and conservation."""

    def __init__(self) -> None:
        self._balls: Dict[str, Ball] = {}
        self._receipts: List[dict] = []
        self._total_received: int = 0
        self._active_transits: Dict[str, BallTransitInfo] = {}

    def receive_opening_stock(
        self,
        receipt_id: str,
        hopper_configs: List[HopperConfig],
        tick_us: int,
        per_hopper_qty: Optional[int] = None,
    ) -> int:
        baseline = get_physical_baseline()
        qty_each = per_hopper_qty if per_hopper_qty is not None else baseline.initial_balls_per_hopper
        receipt = {
            "id": receipt_id,
            "type": "OPENING_STOCK_BASELINE",
            "quantity": 0,
            "created_at_us": tick_us,
        }
        total = 0
        for hopper in hopper_configs:
            x_pos = baseline.hopper_x_mm.get(hopper.position, 0.0)
            z_line = baseline.line_z_mm.get(hopper.line, 10.0)
            y_hopper = 60.0

            for i in range(qty_each):
                ball_id = make_ball_id(hopper.hopper_id, i)
                ball = Ball(
                    ball_id=ball_id,
                    product=hopper.product,
                    source_receipt_id=receipt_id,
                    original_hopper_id=hopper.hopper_id,
                    current_location=hopper.hopper_id,
                    state=BallState.AVAILABLE,
                    created_at_us=tick_us,
                    updated_at_us=tick_us,
                    x_mm=x_pos,
                    y_mm=y_hopper,
                    z_mm=z_line,
                )
                self._balls[ball_id] = ball
                total += 1

        receipt["quantity"] = total
        self._receipts.append(receipt)
        self._total_received += total
        return total

    def count_by_state(self) -> Dict[BallState, int]:
        counts: Dict[BallState, int] = {s: 0 for s in BallState}
        for ball in self._balls.values():
            counts[ball.state] += 1
        return counts

    def verify_conservation(self) -> bool:
        """Conservation invariant: sum of balls across all states equals configured opening stock."""
        counts = self.count_by_state()
        total = sum(counts.values())
        return total == self._total_received and total > 0

    def record_scrap(self, ball_id: str, reason: str, tick_us: int) -> bool:
        """Explicitly record loss/scrap of a ball so conservation remains exact."""
        ball = self._balls.get(ball_id)
        if not ball or ball.state == BallState.SHIPPED:
            return False
        ball.state = BallState.SCRAPPED
        ball.current_location = f"SCRAP:{reason}"
        ball.box_id = None
        ball.updated_at_us = tick_us
        self._active_transits.pop(ball_id, None)
        return True

    def available_in_hopper(self, hopper_id: str) -> List[Ball]:
        return [
            b for b in self._balls.values()
            if b.current_location == hopper_id and b.state == BallState.AVAILABLE
        ]

    def count_available_by_product(self, product: Product) -> int:
        return sum(
            1 for b in self._balls.values()
            if b.product == product and b.state == BallState.AVAILABLE
        )

    def get_conservation_breakdown(self) -> Dict[str, int]:
        """Exact conservation breakdown: initial == available + reserved + in_transfer + in_box + delivered + scrapped."""
        counts = self.count_by_state()
        return {
            "initial": self._total_received,
            "hopper_available": counts[BallState.AVAILABLE],
            "reserved": counts[BallState.RESERVED],
            "feed_in_transit": counts[BallState.IN_TRANSFER],
            "box_wip": counts[BallState.IN_BOX],
            "delivered": counts[BallState.SHIPPED],
            "scrap_loss": counts[BallState.SCRAPPED],
            "sum_all_states": sum(counts.values()),
            "conserved": self.verify_conservation(),
        }

    def reserve_product_level(
        self,
        reservation_id: str,
        order_id: str,
        product: Product,
        quantity: int,
        tick_us: int,
    ) -> bool:
        """Reserve quantity of a product atomically across available hoppers."""
        available = [
            b for b in self._balls.values()
            if b.product == product and b.state == BallState.AVAILABLE
        ]
        if len(available) < quantity:
            return False

        for ball in available[:quantity]:
            ball.state = BallState.RESERVED
            ball.reservation_id = reservation_id
            ball.order_id = order_id
            ball.updated_at_us = tick_us
        return True

    def reserve_exact_hopper(
        self,
        reservation_id: str,
        order_id: str,
        hopper_id: str,
        quantity: int,
        tick_us: int,
    ) -> List[str]:
        candidates = [
            b for b in self._balls.values()
            if b.current_location == hopper_id
            and b.order_id == order_id
            and b.state == BallState.RESERVED
        ]
        if len(candidates) < quantity:
            return []

        selected = candidates[:quantity]
        for ball in selected:
            ball.updated_at_us = tick_us
        return [b.ball_id for b in selected]

    def release_reservation(self, reservation_id: str, tick_us: int) -> int:
        return self.rollback_reservation(reservation_id, tick_us)

    def reserve_multi_sku(
        self,
        reservation_id: str,
        order_id: str,
        items: Dict[Product, int],
        preferred_line: Optional[int],
        tick_us: int,
    ) -> Optional[Dict[str, List[str]]]:
        """Atomic multi-SKU reservation across lines.
        
        If ANY requested product quantity is unavailable, rolls back completely.
        Never leaves partial reservations stranded.
        Returns mapping {hopper_id: [ball_id, ...]} on success, or None on failure.
        """
        # Step 1: Pre-flight availability check
        for prod, qty in items.items():
            if qty <= 0:
                continue
            total_avail = self.count_available_by_product(prod)
            if total_avail < qty:
                return None  # Total stock across all hoppers insufficient

        # Step 2: Determine line allocations
        # Prefer preferred_line if supplied, otherwise distribute across lines 1..3
        line_order = [preferred_line] if preferred_line else []
        for l in (1, 2, 3):
            if l not in line_order:
                line_order.append(l)

        tentative_allocations: Dict[str, List[str]] = {}
        balls_to_reserve: List[Ball] = []

        for prod, req_qty in items.items():
            if req_qty <= 0:
                continue
            rem_needed = req_qty
            pos = PRODUCT_TO_POSITION[prod]

            for l in line_order:
                hid = make_hopper_id(l, pos)
                avail_balls = self.available_in_hopper(hid)
                take = min(rem_needed, len(avail_balls))
                if take > 0:
                    selected = avail_balls[:take]
                    tentative_allocations.setdefault(hid, []).extend([b.ball_id for b in selected])
                    balls_to_reserve.extend(selected)
                    rem_needed -= take
                if rem_needed == 0:
                    break

            if rem_needed > 0:
                # Could not fulfill this product quantity
                return None

        # Step 3: Commit atomic reservation
        for b in balls_to_reserve:
            b.state = BallState.RESERVED
            b.reservation_id = reservation_id
            b.order_id = order_id
            b.updated_at_us = tick_us

        return tentative_allocations

    def rollback_reservation(self, reservation_id: str, tick_us: int) -> int:
        """Rollback all balls reserved under reservation_id back to AVAILABLE."""
        count = 0
        for b in self._balls.values():
            if b.reservation_id == reservation_id and b.state == BallState.RESERVED:
                b.state = BallState.AVAILABLE
                b.reservation_id = None
                b.order_id = None
                b.batch_id = None
                b.updated_at_us = tick_us
                count += 1
        return count

    def dispatch_ball_to_transfer(
        self,
        ball_id: str,
        box_id: str,
        line: int,
        position: int,
        tick_us: int,
        transit_duration_us: int = 1_500_000,
    ) -> Optional[Ball]:
        """Release ball from hopper into chute/conveyor transit."""
        ball = self._balls.get(ball_id)
        if not ball or ball.state != BallState.RESERVED:
            return None

        x_pos = {1: -60.0, 2: -20.0, 3: 20.0, 4: 60.0}.get(position, 0.0)
        z_line = {1: 10.0, 2: -47.0, 3: -104.0}.get(line, 10.0)

        ball.state = BallState.IN_TRANSFER
        ball.current_location = f"conveyor-PC{line}"
        ball.box_id = box_id
        ball.x_mm = x_pos
        ball.y_mm = 0.0  # Production belt height
        ball.z_mm = z_line
        ball.updated_at_us = tick_us

        self._active_transits[ball_id] = BallTransitInfo(
            ball_id=ball_id,
            product=ball.product,
            line=line,
            position=position,
            box_id=box_id,
            stage="belt",
            start_tick_us=tick_us,
            duration_us=transit_duration_us,
            x_mm=x_pos,
            y_mm=0.0,
            z_mm=z_line,
        )
        return ball

    def confirm_ball_transfer_to_box(
        self,
        ball_id: str,
        box_id: str,
        tick_us: int,
    ) -> Optional[Ball]:
        """Ball drops off production belt discharge into the waiting box."""
        ball = self._balls.get(ball_id)
        if not ball:
            return None

        ball.state = BallState.IN_BOX
        ball.current_location = box_id
        ball.box_id = box_id
        ball.updated_at_us = tick_us

        # Clean up transit tracking
        self._active_transits.pop(ball_id, None)
        return ball

    def deliver_box_balls(
        self,
        box_id: str,
        order_id: str,
        tick_us: int,
    ) -> List[str]:
        """At terminal sink: confirm delivery, move balls from IN_BOX to SHIPPED."""
        delivered_ids = []
        for ball in self._balls.values():
            if ball.box_id == box_id and ball.state == BallState.IN_BOX:
                ball.state = BallState.SHIPPED
                ball.current_location = f"DELIVERED_ORDER_{order_id}"
                ball.box_id = None
                ball.updated_at_us = tick_us
                delivered_ids.append(ball.ball_id)
        return delivered_ids

    def get_active_balls_for_visualization(self, current_tick_us: int) -> List[dict]:
        """Return bounded CAD-aligned positions of balls in chute/conveyor transit for 3D rendering."""
        baseline = get_physical_baseline()
        active = []
        for tid, transit in list(self._active_transits.items()):
            ball = self._balls.get(transit.ball_id)
            if not ball or ball.state != BallState.IN_TRANSFER:
                continue

            elapsed = max(0, current_tick_us - transit.start_tick_us)
            progress = min(1.0, elapsed / max(1, transit.duration_us))

            x_start = baseline.hopper_x_mm.get(transit.position, 0.0)
            x_discharge = baseline.production_discharge_x_mm
            x_box = baseline.filling_x_mm
            z_curr = baseline.line_z_mm.get(transit.line, 10.0)
            y_box = baseline.box_center_y_mm

            if progress < 0.2:
                # Stage 1: Perpendicular drop down own chute from hopper bottom (y=40) onto shared line conveyor
                sub = progress / 0.2
                stage = "chute"
                x_curr = x_start
                y_top = 40.0
                y_belt = baseline.ball_diameter_mm / 2.0
                y_curr = y_top + (y_belt - y_top) * sub
            elif progress < 0.9:
                # Stage 2: Travel along shared production conveyor in +X (hopper -> box) direction
                sub = (progress - 0.2) / 0.7
                stage = "belt"
                x_curr = x_start + (x_discharge - x_start) * sub
                y_curr = baseline.ball_diameter_mm / 2.0
            else:
                # Stage 3: Fall from downstream discharge (x≈81) into aligned box (x≈89.6, y=-29)
                sub = (progress - 0.9) / 0.1
                stage = "drop"
                x_curr = x_discharge + (x_box - x_discharge) * sub
                y_curr = (baseline.ball_diameter_mm / 2.0) + (y_box - (baseline.ball_diameter_mm / 2.0)) * sub

            active.append({
                "ball_id": ball.ball_id,
                "sku": ball.product.value,
                "colour": ball.colour,
                "hex_color": ball.hex_color,
                "line": transit.line,
                "position": transit.position,
                "stage": stage,
                "x_mm": round(x_curr, 2),
                "y_mm": round(y_curr, 2),
                "z_mm": round(z_curr, 2),
                "diameter_mm": baseline.ball_diameter_mm,
                "progress": round(progress, 3),
                "box_id": transit.box_id,
            })
        return active
