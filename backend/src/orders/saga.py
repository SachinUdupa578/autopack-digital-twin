"""Order acceptance saga implementing idempotent two-phase commit.

Section 11 requirements:
- Idempotent saga with stable idempotency key
- Product-level hold in SQLite
- Provisional hold timeout: 120 seconds (configurable)
- COMMITTING state with stable order and transaction IDs
- Firestore idempotency check
- Exactly-once wallet debit
- Durable local product-level reservation
- Outbox event for notification
"""
from __future__ import annotations

import hashlib
from enum import Enum
from typing import Optional


class SagaState(str, Enum):
    PENDING = "PENDING"
    VALIDATING = "VALIDATING"
    HOLDING = "HOLDING"
    COMMITTING = "COMMITTING"
    CONFIRMING = "CONFIRMING"
    ACCEPTED = "ACCEPTED"
    FAILED = "FAILED"
    COMPENSATING = "COMPENSATING"
    COMPENSATED = "COMPENSATED"


PROVISIONAL_HOLD_TIMEOUT_S = 120
COMMITTING_ESCALATION_S = 30

PRODUCT_PRICES_PAISE = {
    "P1": 10_000,   # ₹100
    "P2": 20_000,   # ₹200
    "P3": 30_000,   # ₹300
    "P4": 50_000,   # ₹500
}

INITIAL_WALLET_BALANCE_PAISE = 1_000_000  # ₹10,000


class OrderSaga:
    """Implements the order acceptance saga."""

    def __init__(
        self,
        idempotency_key: str,
        customer_id: str,
        firebase_uid: str,
        items: dict[str, int],
        order_type: str,
        session_id: str,
    ) -> None:
        self.idempotency_key = idempotency_key
        self.customer_id = customer_id
        self.firebase_uid = firebase_uid
        self.items = items
        self.order_type = order_type
        self.session_id = session_id

        self.order_id = f"ord-{hashlib.sha256(idempotency_key.encode()).hexdigest()[:12]}"
        self.transaction_id = f"txn-{self.order_id}"
        
        self.state = SagaState.PENDING
        self.reservation_id: Optional[str] = None
        self.total_paise: int = 0
        self.deadline_us: Optional[int] = None
        self.error: Optional[str] = None

    def validate_items(
        self,
        prices_paise: dict[str, int] = PRODUCT_PRICES_PAISE,
        rush_surcharge_ppm: int = 200_000,
    ) -> tuple[bool, str, int]:
        PRODUCTS = {"P1", "P2", "P3", "P4"}
        MAX_PER_PRODUCT = 20
        MAX_TOTAL = 80

        for product, qty in self.items.items():
            if product not in PRODUCTS:
                return False, f"Unknown product {product}", 0
            if qty < 0:
                return False, f"Negative quantity for {product}", 0
            if qty > MAX_PER_PRODUCT:
                return False, f"Quantity {qty} exceeds max 20 for {product}", 0

        total_qty = sum(self.items.values())
        if total_qty > MAX_TOTAL:
            return False, f"Total {total_qty} exceeds max 80 balls", 0
        if total_qty == 0:
            return False, "Order is empty", 0

        base_paise = sum(prices_paise[p] * qty for p, qty in self.items.items())
        
        if self.order_type == "rush":
            surcharge = (base_paise * rush_surcharge_ppm) // 1_000_000
            total = base_paise + surcharge
        else:
            total = base_paise

        self.total_paise = total
        return True, "ok", total
