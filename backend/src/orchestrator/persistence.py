"""Transactional SQLite persistence for order delivery completion and simulation checkpoints.

Uses single-transaction SQLite WAL operations (BEGIN IMMEDIATE ... COMMIT) so
delivery completion, inventory postings, box reset, audit events, and outbox
notifications succeed or fail atomically without partial state.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from ..config.physical_baseline import get_physical_baseline


def _ensure_v4_tables_sync(conn: sqlite3.Connection) -> None:
    """Ensure delivery_records and simulation_checkpoints exist if DB wasn't pre-migrated."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS delivery_records (
            delivery_id TEXT PRIMARY KEY,
            order_id TEXT UNIQUE NOT NULL,
            customer_id TEXT NOT NULL,
            box_id TEXT NOT NULL,
            delivered_items_json TEXT NOT NULL,
            delivered_qty INTEGER NOT NULL CHECK(delivered_qty > 0),
            elapsed_s REAL NOT NULL,
            sim_completed_at_us INTEGER NOT NULL,
            completed_at_ms INTEGER NOT NULL,
            idempotency_key TEXT UNIQUE NOT NULL,
            created_at INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS simulation_checkpoints (
            checkpoint_id TEXT PRIMARY KEY,
            version INTEGER NOT NULL DEFAULT 1,
            sim_tick_us INTEGER NOT NULL,
            event_sequence INTEGER NOT NULL,
            checkpoint_json TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
    """)


def persist_order_delivery_sync(
    db_path: str,
    order_id: str,
    customer_id: str,
    box_id: str,
    delivered_items: Dict[str, int],
    elapsed_s: float,
    sim_completed_at_us: int,
    completed_at_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Atomically commit terminal-sink order delivery, inventory postings, box reset, and outbox events.
    
    Idempotent by order_id / idempotency_key: repeated calls return the existing
    confirmed delivery record without duplicating inventory postings or notifications.
    """
    now_ms = completed_at_ms or int(time.time() * 1000)
    delivered_qty = sum(int(v) for v in delivered_items.values() if int(v) > 0)
    if delivered_qty <= 0:
        raise ValueError(f"Cannot persist delivery for order '{order_id}' with 0 delivered balls")

    baseline = get_physical_baseline()
    if delivered_qty > baseline.box_capacity:
        raise ValueError(
            f"Delivered quantity {delivered_qty} exceeds box capacity {baseline.box_capacity}"
        )

    delivery_ikey = f"delivery:{order_id}"
    delivery_id = f"del-{order_id}"
    sx, sy, sz = baseline.storage_coord_mm

    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _ensure_v4_tables_sync(conn)
        conn.execute("BEGIN IMMEDIATE")

        # 1. Idempotency check
        existing = conn.execute(
            "SELECT * FROM delivery_records WHERE order_id = ? OR idempotency_key = ?",
            (order_id, delivery_ikey),
        ).fetchone()
        if existing:
            conn.commit()
            return {
                "already_committed": True,
                "delivery_id": existing["delivery_id"],
                "order_id": existing["order_id"],
                "customer_id": existing["customer_id"],
                "box_id": existing["box_id"],
                "delivered_items": json.loads(existing["delivered_items_json"]),
                "delivered_qty": existing["delivered_qty"],
                "elapsed_s": existing["elapsed_s"],
                "completed_at": existing["completed_at_ms"],
            }

        # 2. Update authoritative order row if present (preserving history & payment records)
        conn.execute("""
            UPDATE orders
            SET state = 'COMPLETED',
                customer_status = 'Completed',
                box_id = ?,
                completed_at = ?,
                updated_at = ?
            WHERE id = ? AND state != 'COMPLETED'
        """, (box_id, now_ms, now_ms, order_id))

        # 3. Insert durable delivery record
        items_json = json.dumps(delivered_items, sort_keys=True)
        conn.execute("""
            INSERT INTO delivery_records (
                delivery_id, order_id, customer_id, box_id,
                delivered_items_json, delivered_qty, elapsed_s,
                sim_completed_at_us, completed_at_ms, idempotency_key, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            delivery_id, order_id, customer_id, box_id,
            items_json, delivered_qty, elapsed_s,
            sim_completed_at_us, now_ms, delivery_ikey, now_ms,
        ))

        # 4. Inventory accounts & idempotent delivery postings
        box_acc = f"BOX:{box_id}"
        sink_acc = "SINK:DELIVERED"
        conn.execute(
            "INSERT OR IGNORE INTO inventory_accounts (account_id, name, account_type) VALUES (?, ?, 'BOX')",
            (box_acc, f"Box {box_id} WIP"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO inventory_accounts (account_id, name, account_type) VALUES (?, ?, 'SINK')",
            (sink_acc, "Terminal Delivered Sink"),
        )

        for sku, qty in sorted(delivered_items.items()):
            q = int(qty)
            if q <= 0:
                continue
            tx_id = f"inv-del-{order_id}-{sku}"
            conn.execute("""
                INSERT OR IGNORE INTO inventory_transactions (
                    id, source_account, dest_account, product, quantity,
                    order_id, box_id, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'TERMINAL_DELIVERY', ?)
            """, (tx_id, box_acc, sink_acc, sku, q, order_id, box_id, now_ms))
            conn.execute("""
                INSERT INTO inventory_balances (account_id, product, quantity)
                VALUES (?, ?, ?)
                ON CONFLICT(account_id, product) DO UPDATE SET quantity = quantity + excluded.quantity
            """, (sink_acc, sku, q))

        # 5. Record terminal delivery and box reset events
        conn.execute("""
            INSERT INTO production_events (tick_us, priority, sequence_num, event_type, entity_id, payload_json, created_at)
            VALUES (?, 60, 0, 'DELIVERY_CONFIRMED', ?, ?, ?)
        """, (sim_completed_at_us, box_id, json.dumps({
            "order_id": order_id, "box_id": box_id, "delivered_items": delivered_items, "elapsed_s": elapsed_s
        }), now_ms))
        conn.execute("""
            INSERT INTO production_events (tick_us, priority, sequence_num, event_type, entity_id, payload_json, created_at)
            VALUES (?, 60, 1, 'BOX_RESET', ?, ?, ?)
        """, (sim_completed_at_us, box_id, json.dumps({"storage_coord": [sx, sy, sz]}), now_ms))

        # 6. Reset box in SQLite to common storage coordinates
        conn.execute("""
            UPDATE boxes
            SET state = 'STORAGE',
                order_id = NULL,
                batch_id = NULL,
                line = NULL,
                fill_count = 0,
                current_node = 'node-storage',
                target_node = NULL,
                x = ?, y = ?, z = ?,
                updated_at = ?
            WHERE id = ?
        """, (sx, sy, sz, now_ms, box_id))

        # 7. Enqueue durable outbox events (ORDER_COMPLETED + NOTIFICATION_CREATED) in SAME transaction
        outbox_order_id = f"evt_ord_comp_{order_id}"
        order_payload = {
            "order_id": order_id,
            "customer_id": customer_id,
            "state": "COMPLETED",
            "customer_status": "Completed",
            "box_id": box_id,
            "delivered_items": delivered_items,
            "delivered_qty": delivered_qty,
            "elapsed_s": elapsed_s,
            "completed_at": now_ms,
        }
        conn.execute("""
            INSERT OR IGNORE INTO outbox (id, event_type, aggregate_id, payload_json, state, attempts, created_at)
            VALUES (?, 'ORDER_COMPLETED', ?, ?, 'PENDING', 0, ?)
        """, (outbox_order_id, order_id, json.dumps(order_payload), now_ms))

        notif_id = f"notif-complete-{order_id}"
        outbox_notif_id = f"evt_notif_comp_{order_id}"
        notif_payload = {
            "notification_id": notif_id,
            "customer_id": customer_id,
            "order_id": order_id,
            "type": "ORDER_COMPLETED",
            "title": "Order Completed",
            "message": f"Your AutoPack order ({delivered_qty} spheres) has completed production and been packed for delivery.",
            "read": False,
            "created_at": now_ms,
        }
        conn.execute("""
            INSERT OR IGNORE INTO outbox (id, event_type, aggregate_id, payload_json, state, attempts, created_at)
            VALUES (?, 'NOTIFICATION_CREATED', ?, ?, 'PENDING', 0, ?)
        """, (outbox_notif_id, notif_id, json.dumps(notif_payload), now_ms))

        conn.execute("""
            CREATE TABLE IF NOT EXISTS customer_notifications (
                notification_id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                order_id TEXT,
                type TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                read INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            )
        """)
        conn.execute("""
            INSERT OR IGNORE INTO customer_notifications (
                notification_id, customer_id, order_id, type, title, message, read, created_at
            ) VALUES (?, ?, ?, 'ORDER_COMPLETED', ?, ?, 0, ?)
        """, (
            notif_id,
            customer_id,
            order_id,
            notif_payload["title"],
            notif_payload["message"],
            now_ms,
        ))

        conn.commit()
        return {
            "already_committed": False,
            "delivery_id": delivery_id,
            "order_id": order_id,
            "customer_id": customer_id,
            "box_id": box_id,
            "delivered_items": delivered_items,
            "delivered_qty": delivered_qty,
            "elapsed_s": elapsed_s,
            "completed_at": now_ms,
            "outbox_events": [outbox_order_id, outbox_notif_id],
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def save_simulation_checkpoint_sync(db_path: str, checkpoint_data: Dict[str, Any]) -> str:
    """Persist full simulation checkpoint atomically into SQLite simulation_checkpoints."""
    now_ms = int(time.time() * 1000)
    sim_tick_us = int(checkpoint_data.get("sim_tick_us", 0))
    event_seq = int(checkpoint_data.get("event_sequence", 0))
    ckpt_json = json.dumps(checkpoint_data)

    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_v4_tables_sync(conn)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            INSERT INTO simulation_checkpoints (checkpoint_id, version, sim_tick_us, event_sequence, checkpoint_json, created_at)
            VALUES ('latest', 1, ?, ?, ?, ?)
            ON CONFLICT(checkpoint_id) DO UPDATE SET
                sim_tick_us = excluded.sim_tick_us,
                event_sequence = excluded.event_sequence,
                checkpoint_json = excluded.checkpoint_json,
                created_at = excluded.created_at
        """, (sim_tick_us, event_seq, ckpt_json, now_ms))
        conn.commit()
        return "latest"
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def load_simulation_checkpoint_sync(db_path: str, checkpoint_id: str = "latest") -> Optional[Dict[str, Any]]:
    """Load persisted simulation checkpoint from SQLite."""
    if not Path(db_path).exists():
        return None
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        _ensure_v4_tables_sync(conn)
        row = conn.execute(
            "SELECT checkpoint_json FROM simulation_checkpoints WHERE checkpoint_id = ?",
            (checkpoint_id,),
        ).fetchone()
        if not row:
            return None
        return json.loads(row["checkpoint_json"])
    finally:
        conn.close()
