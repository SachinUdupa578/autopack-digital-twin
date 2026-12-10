"""Orders, Saga, Guest Checkout, and Production Dispatch API routes with SQLite WAL and Firestore outbox."""
from __future__ import annotations

import json
import time
import uuid
from typing import Dict, Optional, List
from fastapi import APIRouter, Depends, HTTPException, Header, status
from pydantic import BaseModel, Field
import aiosqlite

from ...orders.saga import OrderSaga, PRODUCT_PRICES_PAISE
from ...orders.deadline import DeadlinePolicy, UnloadedCycleTimeEstimator
from ...orders.batch import get_batch_collector
from ...customers.guest import issue_guest_identity, verify_guest_token
from ...orchestrator.instance import get_orchestrator
from ...db.firestore_client import get_firestore_client
from ...outbox.processor import get_outbox_processor
from ...config.settings import get_settings
from ...security import get_current_user, get_optional_current_user, require_roles
from ...system.lifecycle import get_lifecycle_manager, SystemState
from .catalogue import compute_sku_fulfillable_capacity

router = APIRouter(prefix="/orders", tags=["orders"])

_estimator = UnloadedCycleTimeEstimator()
_policy = DeadlinePolicy()


class RegisterCustomerRequest(BaseModel):
    customer_id: Optional[str] = None
    email: Optional[str] = None
    display_name: Optional[str] = None


@router.post("/customers/register")
async def register_customer(
    req: RegisterCustomerRequest,
    user: dict = Depends(require_roles("customer", "viewer", "evaluator", "operator", "admin")),
) -> dict:
    """Register or update authenticated customer profile and initialize simulated wallet."""
    uid = user["uid"]
    email = req.email or user.get("email") or ""
    display_name = req.display_name or (email.split("@")[0] if email else uid)
    client = get_firestore_client()
    customer = client.register_customer(uid, email=email, display_name=display_name)
    wallet = client.get_or_create_wallet(uid)
    return {
        "status": "ok",
        "customer": customer,
        "wallet": wallet,
    }


class TopupRequest(BaseModel):
    amount_paise: int
    idempotency_key: Optional[str] = None


class GuestSessionResponse(BaseModel):
    guest_display_id: str
    tracking_token: str
    message: str


@router.post("/guest/session", response_model=GuestSessionResponse)
async def create_guest_session() -> GuestSessionResponse:
    """Atomically create a sequential guest display ID (Guest_N) and secret tracking token."""
    display_id, token = await issue_guest_identity()
    return GuestSessionResponse(
        guest_display_id=display_id,
        tracking_token=token,
        message="Keep your tracking_token secure. It is required to view your order.",
    )


class CreateOrderRequest(BaseModel):
    idempotency_key: str
    customer_id: Optional[str] = None
    firebase_uid: Optional[str] = None
    guest_display_id: Optional[str] = None
    tracking_token: Optional[str] = None
    items: Dict[str, int]
    order_type: str = Field(default="standard", pattern="^(standard|rush)$")
    session_id: str = "session-001"


@router.post("")
async def create_order(
    req: CreateOrderRequest,
    user: Optional[dict] = Depends(get_optional_current_user),
) -> dict:
    # 1. Gate: orders accepted only when system is RUNNING
    lifecycle = get_lifecycle_manager()
    if lifecycle.state != SystemState.RUNNING:
        raise HTTPException(
            status_code=503,
            detail=f"Production system is {lifecycle.state.value}. Orders accepted only when RUNNING.",
        )

    # 2. Determine and verify identity (Auth User vs Verified Guest)
    guest_id: Optional[str] = None
    if user and user.get("uid"):
        customer_id = user["uid"]
        firebase_uid = user["uid"]
    elif req.guest_display_id and req.tracking_token:
        is_valid = await verify_guest_token(req.guest_display_id, req.tracking_token)
        if not is_valid:
            raise HTTPException(status_code=401, detail="Invalid guest display ID or tracking token")
        customer_id = req.guest_display_id
        firebase_uid = f"guest-{req.guest_display_id}"
        guest_id = req.guest_display_id
    else:
        raise HTTPException(
            status_code=401,
            detail="Authentication required: sign in as customer or provide guest credentials (guest_display_id & tracking_token)",
        )

    saga = OrderSaga(
        idempotency_key=req.idempotency_key,
        customer_id=customer_id,
        firebase_uid=firebase_uid,
        items=req.items,
        order_type=req.order_type,
        session_id=req.session_id,
    )

    settings = get_settings()

    # 3. SQLite WAL check for existing idempotency key — SCOPED to customer
    async with aiosqlite.connect(settings.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            "SELECT * FROM orders WHERE idempotency_key = ? AND customer_id = ?",
            (req.idempotency_key, customer_id),
        )
        existing_row = await cur.fetchone()
        if existing_row:
            return {
                "order_id": existing_row["id"],
                "idempotency_key": existing_row["idempotency_key"],
                "customer_id": existing_row["customer_id"],
                "customer_status": existing_row["customer_status"],
                "items": json.loads(existing_row["items_json"]),
                "order_type": existing_row["order_type"],
                "total_paise": existing_row["total_paise"],
                "total_inr": existing_row["total_paise"] / 100,
                "batch_id": existing_row["batch_id"],
                "created_at": existing_row["created_at"],
            }
        # Also block idempotency_key collision from a DIFFERENT customer (don't disclose existing order)
        cur2 = await conn.execute(
            "SELECT id FROM orders WHERE idempotency_key = ? AND customer_id != ?",
            (req.idempotency_key, customer_id),
        )
        collision = await cur2.fetchone()
        if collision:
            raise HTTPException(
                status_code=409,
                detail="Idempotency key conflict. Use a unique key per request.",
            )

    # 4. Validate order limits (max 20 per SKU, max 80 total, rush surcharge = 20%)
    # Reject bool quantities — Python bool is a subclass of int
    for sku, qty in req.items.items():
        if isinstance(qty, bool):
            raise HTTPException(status_code=400, detail=f"Item quantity for {sku} must be an integer, not bool")
        if not isinstance(qty, int) or qty < 1:
            raise HTTPException(status_code=400, detail=f"Item quantity for {sku} must be a positive integer")
    valid, reason, total_paise = saga.validate_items(PRODUCT_PRICES_PAISE)
    if not valid:
        raise HTTPException(status_code=400, detail=reason)

    # 4b. Live availability verification (reject any unavailable SKU cleanly without partial acceptance)
    sku_titles = {
        "P1": "Ruby Marble Sphere (P1)",
        "P2": "Amber Marble Sphere (P2)",
        "P3": "Cobalt Marble Sphere (P3)",
        "P4": "Emerald Marble Sphere (P4)",
    }
    unavailable_msgs: List[str] = []
    for sku, qty in req.items.items():
        avail_cap, _ = compute_sku_fulfillable_capacity(sku)
        if qty > avail_cap:
            label = sku_titles.get(sku, sku)
            if avail_cap <= 0:
                unavailable_msgs.append(f"{label} is currently unavailable.")
            else:
                unavailable_msgs.append(f"Requested quantity ({qty}) for {label} is currently unavailable.")
    if unavailable_msgs:
        raise HTTPException(
            status_code=400,
            detail="Order rejected — unavailable product quantities: " + " ".join(unavailable_msgs),
        )

    total_qty = sum(req.items.values())
    base_paise = sum(PRODUCT_PRICES_PAISE[p] * q for p, q in req.items.items())
    surcharge_paise = total_paise - base_paise
    now_ms = int(time.time() * 1000)

    # 5. Cycle time & deadline estimation
    cycle_time_us, deadline_us = _estimator.estimate(req.items, _policy, req.order_type)
    est_wait_s = max(15, round(cycle_time_us / 1_000_000) + (15 if req.order_type == "rush" else 45))
    estimated_completion_at_ms = now_ms + est_wait_s * 1000
    invoice_ref = f"INV-{saga.order_id}"

    # 5b. Debit customer wallet if authenticated user
    payment_tx_id = f"tx-pay-{saga.order_id}"
    if not guest_id and total_paise > 0:
        client = get_firestore_client()
        client.get_or_create_wallet(customer_id)
        ok, msg, _ = client.transactional_debit(customer_id, payment_tx_id, saga.order_id, total_paise)
        if not ok and msg != "already_committed":
            raise HTTPException(status_code=400, detail=f"Wallet debit failed: {msg}")

    # 6. Commit order, payment transaction, and initial notification to SQLite WAL
    placed_notif_id = f"notif-placed-{saga.order_id}"
    placed_notif = {
        "notification_id": placed_notif_id,
        "customer_id": customer_id,
        "order_id": saga.order_id,
        "type": "ORDER_PLACED",
        "title": "Order Placed",
        "message": f"Order {saga.order_id} ({total_qty} spheres) received and queued for the current 60s planning window.",
        "read": False,
        "created_at": now_ms,
    }
    async with aiosqlite.connect(settings.db_path) as conn:
        await conn.execute("""
            INSERT INTO orders (
                id, idempotency_key, customer_id, firebase_uid, guest_display_id,
                order_type, state, customer_status, items_json, total_qty,
                base_price_paise, surcharge_paise, total_paise, deadline_us,
                estimated_completion_at_ms, invoice_ref, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'ACCEPTED', 'Order Placed', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            saga.order_id, req.idempotency_key, customer_id, firebase_uid, guest_id,
            req.order_type, json.dumps(req.items), total_qty,
            base_paise, surcharge_paise, total_paise, deadline_us,
            estimated_completion_at_ms, invoice_ref, now_ms, now_ms
        ))
        if total_paise > 0:
            await conn.execute("""
                INSERT OR IGNORE INTO payment_transactions (
                    id, idempotency_key, customer_id, order_id, amount_paise,
                    status, invoice_ref, type, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'SUCCEEDED', ?, 'CHARGE', ?, ?)
            """, (
                payment_tx_id, req.idempotency_key, customer_id, saga.order_id,
                total_paise, invoice_ref, now_ms, now_ms
            ))
        await conn.execute("""
            INSERT OR IGNORE INTO customer_notifications (
                notification_id, customer_id, order_id, type, title, message, read, created_at
            ) VALUES (?, ?, ?, 'ORDER_PLACED', ?, ?, 0, ?)
        """, (
            placed_notif_id, customer_id, saga.order_id,
            placed_notif["title"], placed_notif["message"], now_ms
        ))
        await conn.commit()

    # 7. Add to 60-second batch collector
    collector = get_batch_collector()
    batch_id = await collector.add_order(saga.order_id, total_qty)

    order_record = {
        "order_id": saga.order_id,
        "idempotency_key": req.idempotency_key,
        "customer_id": customer_id,
        "firebase_uid": firebase_uid,
        "guest_display_id": guest_id,
        "items": req.items,
        "order_type": req.order_type,
        "customer_status": "Order Placed",
        "state": "ACCEPTED",
        "total_qty": total_qty,
        "base_price_paise": base_paise,
        "surcharge_paise": surcharge_paise,
        "total_paise": total_paise,
        "total_inr": total_paise / 100,
        "estimated_completion_at_ms": estimated_completion_at_ms,
        "unloaded_cycle_time_us": cycle_time_us,
        "invoice_ref": invoice_ref,
        "can_cancel": True,
        "deadline_us": deadline_us,
        "created_at": now_ms,
    }

    # 8. Queue outbox projection for Firestore
    outbox = get_outbox_processor()
    await outbox.enqueue("ORDER_CREATED", saga.order_id, {**order_record, "batch_id": batch_id})
    await outbox.enqueue("NOTIFICATION_CREATED", placed_notif_id, placed_notif)

    return order_record


@router.get("/batches/active")
async def get_active_batch(
    user: dict = Depends(require_roles("evaluator", "operator", "admin")),
) -> dict:
    """Inspect active 60-second order batch collector state."""
    collector = get_batch_collector()
    return {
        "batch_id": collector.current_batch_id,
        "window_start_ms": collector.current_window_start_ms,
        "window_end_ms": collector.current_window_end_ms,
        "remaining_seconds": max(0, int((collector.current_window_end_ms - time.time() * 1000) / 1000)) if collector.current_batch_id else 0,
    }


def _serialize_order_row(r: aiosqlite.Row, is_ops_privileged: bool) -> dict:
    """Serialize order row, stripping internal machine/box/batch fields from customer/guest callers."""
    keys = r.keys()
    est_ms = r["estimated_completion_at_ms"] if "estimated_completion_at_ms" in keys else None
    inv_ref = r["invoice_ref"] if "invoice_ref" in keys and r["invoice_ref"] else f"INV-{r['id']}"
    payload = {
        "order_id": r["id"],
        "idempotency_key": r["idempotency_key"],
        "customer_id": r["customer_id"],
        "customer_status": r["customer_status"],
        "state": r["state"],
        "order_type": r["order_type"],
        "items": json.loads(r["items_json"]),
        "total_qty": r["total_qty"],
        "base_price_paise": r["base_price_paise"],
        "surcharge_paise": r["surcharge_paise"],
        "total_paise": r["total_paise"],
        "total_inr": r["total_paise"] / 100,
        "estimated_completion_at_ms": est_ms,
        "invoice_ref": inv_ref,
        "can_cancel": r["state"] in ("PENDING", "ACCEPTED"),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
        "completed_at": r["completed_at"],
    }
    if is_ops_privileged:
        payload["batch_id"] = r["batch_id"]
        payload["box_id"] = r["box_id"]
    return payload


async def get_live_orders_snapshot(
    orchestrator=None,
    status_filter: Optional[str] = None,
    include_ops_merge: bool = True,
) -> dict:
    """Return merged live orders and real-time queue counts across SQLite WAL and orchestrator."""
    settings = get_settings()
    merged: dict[str, dict] = {}

    async with aiosqlite.connect(settings.db_path, timeout=10.0) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT * FROM orders ORDER BY created_at DESC LIMIT 200")
        rows = await cur.fetchall()
        for r in rows:
            merged[r["id"]] = _serialize_order_row(r, is_ops_privileged=True)

    if include_ops_merge and orchestrator is not None:
        for oid, ord_obj in list(orchestrator.orders.items()):
            existing = merged.get(oid)
            if existing:
                if existing.get("state") != "CANCELLED":
                    existing["state"] = ord_obj.state
                if ord_obj.assigned_box_id:
                    existing["box_id"] = ord_obj.assigned_box_id
                if ord_obj.batches and not existing.get("batch_id"):
                    existing["batch_id"] = ord_obj.batches[0].batch_id
            else:
                merged[oid] = {
                    "order_id": oid,
                    "customer_id": ord_obj.customer_id,
                    "state": ord_obj.state,
                    "order_type": ord_obj.order_type,
                    "items": dict(ord_obj.requested_items),
                    "total_qty": sum(ord_obj.requested_items.values()),
                    "total_paise": 0,
                    "total_inr": 0.0,
                    "batch_id": ord_obj.batches[0].batch_id if ord_obj.batches else None,
                    "box_id": ord_obj.assigned_box_id,
                    "created_at": int(ord_obj.created_at_us // 1000) if ord_obj.created_at_us else int(time.time() * 1000),
                }

    waiting_states = {"PENDING", "ACCEPTED", "QUEUED", "SCHEDULED"}
    waiting = 0
    in_progress = 0
    completed = 0
    cancelled = 0
    for o in merged.values():
        st = str(o.get("state", "")).upper()
        if st in waiting_states:
            waiting += 1
        elif st == "IN_PRODUCTION":
            in_progress += 1
        elif st == "COMPLETED":
            completed += 1
        elif st == "CANCELLED":
            cancelled += 1

    all_orders = list(merged.values())
    if status_filter == "active":
        filtered = [o for o in all_orders if str(o.get("state", "")).upper() not in ("COMPLETED", "CANCELLED")]
    elif status_filter == "completed":
        filtered = [o for o in all_orders if str(o.get("state", "")).upper() == "COMPLETED"]
    else:
        filtered = all_orders

    active_orders = [
        {
            "order_id": o["order_id"],
            "items": o["items"],
            "order_type": o.get("order_type", "standard"),
            "state": o["state"],
            "batch_id": o.get("batch_id"),
            "box_id": o.get("box_id"),
            "created_at": o.get("created_at", 0),
        }
        for o in all_orders
        if str(o.get("state", "")).upper() not in ("COMPLETED", "CANCELLED")
    ]

    return {
        "orders": filtered,
        "active_orders": active_orders,
        "orders_summary": {
            "waiting": waiting,
            "in_progress": in_progress,
            "completed": completed,
            "cancelled": cancelled,
            "total": len(merged),
        },
    }


@router.get("")
async def list_orders(
    status_filter: Optional[str] = None,
    user: Optional[dict] = Depends(get_optional_current_user),
    x_guest_id: Optional[str] = Header(None, alias="X-Guest-ID"),
    x_guest_token: Optional[str] = Header(None, alias="X-Guest-Token"),
) -> list[dict]:
    settings = get_settings()
    where_extra = ""
    if status_filter == "active":
        where_extra = " AND state NOT IN ('COMPLETED', 'CANCELLED')"
    elif status_filter == "completed":
        where_extra = " AND state = 'COMPLETED'"

    is_ops_privileged = bool(user and user.get("role") in ("admin", "operator", "evaluator"))

    if is_ops_privileged:
        try:
            orch = get_orchestrator()
        except Exception:
            orch = None
        snap = await get_live_orders_snapshot(
            orchestrator=orch,
            status_filter=status_filter,
            include_ops_merge=True,
        )
        return snap["orders"]

    async with aiosqlite.connect(settings.db_path) as conn:
        conn.row_factory = aiosqlite.Row

        if user and user.get("uid"):
            cur = await conn.execute(f"SELECT * FROM orders WHERE customer_id = ?{where_extra} ORDER BY created_at DESC", (user["uid"],))
            rows = await cur.fetchall()
        elif x_guest_id and x_guest_token:
            if not await verify_guest_token(x_guest_id, x_guest_token):
                raise HTTPException(status_code=401, detail="Invalid guest credentials")
            cur = await conn.execute(f"SELECT * FROM orders WHERE customer_id = ?{where_extra} ORDER BY created_at DESC", (x_guest_id,))
            rows = await cur.fetchall()
        else:
            raise HTTPException(status_code=401, detail="Authentication required: sign in or provide guest credentials")

        return [_serialize_order_row(r, is_ops_privileged) for r in rows]


@router.get("/history/deliveries")
async def list_completed_deliveries(
    limit: int = 100,
    user: dict = Depends(require_roles("evaluator", "operator", "admin")),
) -> list[dict]:
    """Return durable completed delivery history without exposing active production queue."""
    settings = get_settings()
    async with aiosqlite.connect(settings.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            "SELECT * FROM delivery_records ORDER BY completed_at_ms DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
        return [
            {
                "delivery_id": r["delivery_id"],
                "order_id": r["order_id"],
                "customer_id": r["customer_id"],
                "box_id": r["box_id"],
                "delivered_items": json.loads(r["delivered_items_json"]),
                "delivered_qty": r["delivered_qty"],
                "elapsed_s": r["elapsed_s"],
                "completed_at_ms": r["completed_at_ms"],
            }
            for r in rows
        ]


@router.get("/{order_id}")
async def get_order(
    order_id: str,
    user: Optional[dict] = Depends(get_optional_current_user),
    x_guest_id: Optional[str] = Header(None, alias="X-Guest-ID"),
    x_guest_token: Optional[str] = Header(None, alias="X-Guest-Token"),
) -> dict:
    settings = get_settings()
    async with aiosqlite.connect(settings.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
        r = await cur.fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="Order not found")

        # Identity authorization
        cust_id = r["customer_id"]
        is_authorized = False
        if user and user.get("role") in ("admin", "operator", "evaluator"):
            is_authorized = True
        elif user and user.get("uid") == cust_id:
            is_authorized = True
        elif x_guest_id == cust_id and x_guest_token:
            if await verify_guest_token(x_guest_id, x_guest_token):
                is_authorized = True

        if not is_authorized:
            raise HTTPException(status_code=403, detail="Forbidden: You cannot access this order")

        is_ops_privileged = bool(user and user.get("role") in ("admin", "operator", "evaluator"))
        return _serialize_order_row(r, is_ops_privileged)


@router.post("/{order_id}/cancel")
async def cancel_order(
    order_id: str,
    reason: str = "Customer requested cancellation",
    user: Optional[dict] = Depends(get_optional_current_user),
    x_guest_id: Optional[str] = Header(None, alias="X-Guest-ID"),
    x_guest_token: Optional[str] = Header(None, alias="X-Guest-Token"),
) -> dict:
    """Order cancellation permitted only before production starts.

    Authorization:
    - Privileged roles (admin, operator, evaluator): may cancel any order.
    - Authenticated customer: may cancel only their own order.
    - Guest: may cancel their own order if X-Guest-ID + X-Guest-Token verify.
    """
    settings = get_settings()
    now_ms = int(time.time() * 1000)
    outbox = get_outbox_processor()

    async with aiosqlite.connect(settings.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA foreign_keys=ON")

        cur = await conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
        r = await cur.fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="Order not found")

        cust_id = r["customer_id"]

        # Determine authorization
        is_privileged = user and user.get("role") in ("admin", "operator", "evaluator")
        is_owner = user and user.get("uid") == cust_id
        is_guest_owner = False
        if x_guest_id == cust_id and x_guest_token:
            if await verify_guest_token(x_guest_id, x_guest_token):
                is_guest_owner = True

        if not (is_privileged or is_owner or is_guest_owner):
            raise HTTPException(status_code=403, detail="Forbidden: You cannot cancel this order")

        # Idempotency: already cancelled → return success
        if r["state"] == "CANCELLED":
            return {
                "status": "ok",
                "order_id": order_id,
                "state": "CANCELLED",
                "customer_status": r["customer_status"],
                "detail": "Order was already cancelled",
            }

        if r["state"] in ("IN_PRODUCTION", "COMPLETED"):
            raise HTTPException(
                status_code=400,
                detail=f"Cannot cancel order in state {r['state']}. Production has already begun.",
            )

        # Also check live orchestrator state boundary before cancelling
        try:
            orch = get_orchestrator()
            live_ord = orch.orders.get(order_id)
            if live_ord and live_ord.state in ("IN_PRODUCTION", "COMPLETED"):
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot cancel order in state {live_ord.state}. Production has already begun.",
                )
            if live_ord:
                live_ord.state = "CANCELLED"
                orch.pending_batches = [b for b in orch.pending_batches if b.order_id != order_id]
        except HTTPException:
            raise
        except Exception:
            pass

        # Atomic: update state AND enqueue outbox in ONE transaction
        await conn.execute(
            "UPDATE orders SET state = 'CANCELLED', customer_status = 'Cancelled', updated_at = ? WHERE id = ? AND state NOT IN ('IN_PRODUCTION','COMPLETED','CANCELLED')",
            (now_ms, order_id),
        )

        cancel_notif_id = f"notif-cancel-{order_id}"
        await conn.execute("""
            INSERT OR IGNORE INTO customer_notifications (
                notification_id, customer_id, order_id, type, title, message, read, created_at
            ) VALUES (?, ?, ?, 'ORDER_CANCELLED', 'Order Cancelled', ?, 0, ?)
        """, (
            cancel_notif_id,
            cust_id,
            order_id,
            f"Order {order_id} was cancelled before production began.",
            now_ms,
        ))

        refund_amount = r["total_paise"] if r["total_paise"] and r["total_paise"] > 0 else 0
        if refund_amount > 0:
            refund_tx_id = f"tx-ref-{order_id}"
            await conn.execute("""
                INSERT OR IGNORE INTO payment_transactions (
                    id, idempotency_key, customer_id, order_id, amount_paise,
                    status, invoice_ref, type, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'REFUNDED', ?, 'REFUND', ?, ?)
            """, (
                refund_tx_id, f"ref-key-{order_id}-{now_ms}", cust_id, order_id,
                refund_amount, f"REF-{order_id}", now_ms, now_ms
            ))

        # Enqueue outbox inside the same connection (same transaction)
        await outbox.enqueue(
            "ORDER_STATUS_CHANGED",
            order_id,
            {
                "order_id": order_id,
                "state": "CANCELLED",
                "customer_status": "Cancelled",
                "reason": reason,
                "updated_at": now_ms,
            },
            db=conn,
        )
        await conn.commit()

    # Refund customer wallet in Firestore if applicable
    if not r["guest_display_id"] and refund_amount > 0:
        try:
            client = get_firestore_client()
            if client and client._db:
                original_tx_id = f"tx-pay-{order_id}"
                client.transactional_refund(cust_id, original_tx_id, order_id, refund_amount, reason=reason)
        except Exception as e:
            pass

    return {
        "status": "ok",
        "order_id": order_id,
        "state": "CANCELLED",
        "customer_status": "Cancelled",
        "refunded_paise": r["total_paise"] if r["total_paise"] and r["total_paise"] > 0 else 0,
    }


@router.get("/wallet/{customer_id}")
async def get_wallet(
    customer_id: str,
    user: Optional[dict] = Depends(get_optional_current_user),
) -> dict:
    """Get or create wallet for customer. Ownership enforced."""
    is_privileged = user and user.get("role") in ("admin", "operator", "evaluator")
    is_owner = user and user.get("uid") == customer_id
    if not (is_privileged or is_owner):
        raise HTTPException(status_code=403, detail="Forbidden: cannot view another customer's wallet")
    client = get_firestore_client()
    wallet = client.get_or_create_wallet(customer_id)
    return wallet


@router.post("/wallet/{customer_id}/topup")
async def topup_wallet(
    customer_id: str,
    req: TopupRequest,
    user: Optional[dict] = Depends(get_optional_current_user),
) -> dict:
    """Credit wallet (customer top-up). Ownership enforced. Idempotent by idempotency_key."""
    is_privileged = user and user.get("role") in ("admin", "operator", "evaluator")
    is_owner = user and user.get("uid") == customer_id
    if not (is_privileged or is_owner):
        raise HTTPException(status_code=403, detail="Forbidden: cannot top up another customer's wallet")
    if req.amount_paise <= 0:
        raise HTTPException(status_code=400, detail="amount_paise must be a positive integer")
    client = get_firestore_client()
    ikey = req.idempotency_key or f"topup-{uuid.uuid4().hex}"
    try:
        result = client.transactional_credit(customer_id, ikey, req.amount_paise)
    except Exception as e:
        err_str = str(e)
        if "already used" in err_str.lower() or "conflict" in err_str.lower():
            raise HTTPException(status_code=409, detail=str(e))
        raise HTTPException(status_code=500, detail=str(e))
    if result.get("status") == "conflict":
        raise HTTPException(status_code=409, detail=result.get("detail", "Idempotency key already used with different amount"))
    return result


@router.get("/notifications/{customer_id}")
async def get_notifications(
    customer_id: str,
    user: Optional[dict] = Depends(get_optional_current_user),
    x_guest_id: Optional[str] = Header(None, alias="X-Guest-ID"),
    x_guest_token: Optional[str] = Header(None, alias="X-Guest-Token"),
) -> list:
    """Get website notifications for an authenticated customer or verified guest."""
    is_privileged = user and user.get("role") in ("admin", "operator", "evaluator")
    is_owner = user and user.get("uid") == customer_id
    is_guest_owner = False
    if x_guest_id == customer_id and x_guest_token:
        if await verify_guest_token(x_guest_id, x_guest_token):
            is_guest_owner = True

    if not (is_privileged or is_owner or is_guest_owner):
        raise HTTPException(status_code=403, detail="Forbidden: cannot view another customer's notifications")

    merged: Dict[str, dict] = {}
    settings = get_settings()
    try:
        async with aiosqlite.connect(settings.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            cur = await conn.execute(
                "SELECT * FROM customer_notifications WHERE customer_id = ? ORDER BY created_at DESC LIMIT 50",
                (customer_id,),
            )
            for r in await cur.fetchall():
                nid = r["notification_id"]
                merged[nid] = {
                    "notification_id": nid,
                    "customer_id": r["customer_id"],
                    "order_id": r["order_id"],
                    "type": r["type"],
                    "title": r["title"],
                    "message": r["message"],
                    "read": bool(r["read"]),
                    "created_at": r["created_at"],
                }
    except Exception:
        pass

    try:
        client = get_firestore_client()
        if client and client._db:
            docs = client._db.collection("notifications").where("customer_id", "==", customer_id).limit(50).get()
            for d in docs:
                data = d.to_dict() or {}
                nid = data.get("notification_id") or d.id
                if nid not in merged:
                    ts_val = data.get("created_at") or int(float(data.get("timestamp", 0)) * 1000)
                    merged[nid] = {
                        "notification_id": nid,
                        "customer_id": data.get("customer_id", customer_id),
                        "order_id": data.get("order_id"),
                        "type": data.get("type", "SYSTEM"),
                        "title": data.get("title", "Order Update"),
                        "message": data.get("message", ""),
                        "read": bool(data.get("read", False)),
                        "created_at": ts_val,
                    }
    except Exception:
        pass

    result = list(merged.values())
    result.sort(key=lambda x: int(x.get("created_at") or 0), reverse=True)
    return result[:50]


@router.post("/notifications/{notification_id}/read")
async def mark_notification_read(
    notification_id: str,
    user: Optional[dict] = Depends(get_optional_current_user),
    x_guest_id: Optional[str] = Header(None, alias="X-Guest-ID"),
    x_guest_token: Optional[str] = Header(None, alias="X-Guest-Token"),
) -> dict:
    """Mark a customer or guest notification as read."""
    settings = get_settings()
    async with aiosqlite.connect(settings.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            "SELECT customer_id FROM customer_notifications WHERE notification_id = ?",
            (notification_id,),
        )
        row = await cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Notification not found")
        owner_id = row["customer_id"]
        is_privileged = user and user.get("role") in ("admin", "operator", "evaluator")
        is_owner = user and user.get("uid") == owner_id
        is_guest_owner = bool(
            x_guest_id == owner_id and x_guest_token and await verify_guest_token(x_guest_id, x_guest_token)
        )
        if not (is_privileged or is_owner or is_guest_owner):
            raise HTTPException(status_code=403, detail="Forbidden")
        await conn.execute(
            "UPDATE customer_notifications SET read = 1 WHERE notification_id = ?",
            (notification_id,),
        )
        await conn.commit()
    return {"status": "ok", "notification_id": notification_id, "read": True}
