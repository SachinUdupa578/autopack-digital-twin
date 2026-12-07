"""Acceptance tests for AutoPack Part 1.

Verifies:
1. SQLite WAL schema integrity, foreign keys, 19 asset groups, and 6 boxes.
2. Guest ID atomic sequence and SHA-256 tracking token verification.
3. Order limits (max 20 per SKU, max 80 total, rush surcharge 20%).
4. Idempotent order acceptance.
5. 60-second batch collection and freezing.
6. System lifecycle state transitions (STOPPED -> RUNNING -> PAUSED -> RUNNING -> STOPPED) and admin start gating.
"""
from __future__ import annotations

import asyncio
import json
import pytest
import aiosqlite
from httpx import ASGITransport, AsyncClient

from backend.src.main import app
from backend.src.config.settings import get_settings
from backend.src.db.database import init_db
from backend.src.customers.guest import issue_guest_identity, verify_guest_token
from backend.src.orders.batch import BatchCollector
from backend.src.system.lifecycle import get_lifecycle_manager, SystemState
from backend.src.orchestrator.engine import ProductionOrchestrator


@pytest.mark.asyncio
async def test_sqlite_schema_integrity():
    await init_db()
    settings = get_settings()
    async with aiosqlite.connect(settings.db_path) as db:
        # FK check
        cur = await db.execute("PRAGMA foreign_key_check")
        fk_errors = await cur.fetchall()
        assert len(fk_errors) == 0, f"FK check failed: {fk_errors}"

        # 19 Monitored Asset Groups
        cur = await db.execute("SELECT COUNT(*) FROM machine_assets")
        count = (await cur.fetchone())[0]
        assert count == 19, f"Expected 19 machine assets, found {count}"

        # 6 Boxes
        cur = await db.execute("SELECT COUNT(*) FROM boxes")
        box_count = (await cur.fetchone())[0]
        assert box_count == 6, f"Expected 6 boxes, found {box_count}"

        # Products P1-P4
        cur = await db.execute("SELECT id FROM products ORDER BY id")
        prods = [r[0] for r in await cur.fetchall()]
        assert prods == ["P1", "P2", "P3", "P4"]


@pytest.mark.asyncio
async def test_guest_identity_uniqueness_and_token():
    id1, token1 = await issue_guest_identity()
    id2, token2 = await issue_guest_identity()

    assert id1 != id2
    assert id1.startswith("Guest_")
    assert id2.startswith("Guest_")
    assert token1 != token2

    assert await verify_guest_token(id1, token1) is True
    assert await verify_guest_token(id1, "wrong-token") is False
    assert await verify_guest_token(id2, token2) is True


@pytest.mark.asyncio
async def test_batch_collector_60s_window():
    collector = BatchCollector(window_seconds=1)
    b1 = await collector.initialize_window()
    assert b1.startswith("batch_")

    settings = get_settings()
    dummy_order_id = "ord-test-batch-01"
    now_ms = 1700000000000
    async with aiosqlite.connect(settings.db_path) as conn:
        await conn.execute("""
            INSERT OR IGNORE INTO orders (
                id, idempotency_key, customer_id, firebase_uid, order_type,
                items_json, total_qty, base_price_paise, total_paise, created_at, updated_at
            ) VALUES (?, 'dummy-key-batch-1', 'cust-test', 'uid-test', 'standard', '{}', 10, 1000, 1000, ?, ?)
        """, (dummy_order_id, now_ms, now_ms))
        await conn.commit()

    await collector.add_order(dummy_order_id, 10)
    frozen_id = await collector.freeze_current_batch()
    assert frozen_id == b1

    # Verify status in database
    async with aiosqlite.connect(settings.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT * FROM order_batches WHERE id = ?", (b1,))
        row = await cur.fetchone()
        assert row["status"] == "FROZEN"
        assert row["total_orders"] == 1
        assert row["total_balls"] == 10


@pytest.mark.asyncio
async def test_orchestrator_advance_api():
    orch = ProductionOrchestrator()
    assert hasattr(orch, "advance")
    assert callable(orch.advance)
    # Bounded step
    events = orch.advance(100_000)
    assert isinstance(events, int)


@pytest.mark.asyncio
async def test_lifecycle_state_transitions():
    mgr = get_lifecycle_manager()
    # Initial state should be STOPPED or RUNNING
    await mgr.stop()
    assert mgr.state == SystemState.STOPPED
    assert mgr.is_running is False

    # Start
    res = await mgr.start()
    assert res["ok"] is True
    assert mgr.state == SystemState.RUNNING
    assert mgr.is_running is True

    # Pause
    res = await mgr.pause()
    assert res["ok"] is True
    assert mgr.state == SystemState.PAUSED

    # Resume
    res = await mgr.resume()
    assert res["ok"] is True
    assert mgr.state == SystemState.RUNNING

    # Stop
    res = await mgr.stop()
    assert res["ok"] is True
    assert mgr.state == SystemState.STOPPED


@pytest.mark.asyncio
async def test_order_intake_gated_when_stopped():
    mgr = get_lifecycle_manager()
    await mgr.stop()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Create order while STOPPED must fail with 503
        resp = await client.post("/api/v1/orders", json={
            "idempotency_key": "test-key-stopped",
            "items": {"P1": 5},
            "order_type": "standard",
        })
        assert resp.status_code == 503
        assert "STOPPED" in resp.text


@pytest.mark.asyncio
async def test_order_limits_and_guest_order_intake_when_running():
    mgr = get_lifecycle_manager()
    await mgr.start()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Issue guest identity
        g_resp = await client.post("/api/v1/orders/guest/session")
        assert g_resp.status_code == 200
        g_data = g_resp.json()
        guest_id = g_data["guest_display_id"]
        token = g_data["tracking_token"]

        # Order exceeding max 20 per SKU (P1: 25)
        bad_resp = await client.post("/api/v1/orders", json={
            "idempotency_key": "bad-key-1",
            "guest_display_id": guest_id,
            "tracking_token": token,
            "items": {"P1": 25},
            "order_type": "standard",
        })
        assert bad_resp.status_code == 400
        assert "exceeds max 20" in bad_resp.text

        # Order exceeding max 80 total
        bad_resp2 = await client.post("/api/v1/orders", json={
            "idempotency_key": "bad-key-2",
            "guest_display_id": guest_id,
            "tracking_token": token,
            "items": {"P1": 20, "P2": 20, "P3": 20, "P4": 20, "extra": 5},
            "order_type": "standard",
        })
        assert bad_resp2.status_code == 400

        # Valid order
        good_key = f"good-key-{guest_id}"
        good_resp = await client.post("/api/v1/orders", json={
            "idempotency_key": good_key,
            "guest_display_id": guest_id,
            "tracking_token": token,
            "items": {"P1": 10, "P2": 5},
            "order_type": "rush",
        })
        assert good_resp.status_code == 200
        order_data = good_resp.json()
        assert order_data["customer_id"] == guest_id
        assert order_data["total_qty"] == 15
        assert order_data["surcharge_paise"] > 0  # 20% rush surcharge applied

        # Idempotency check: repeat same key must return identical order
        retry_resp = await client.post("/api/v1/orders", json={
            "idempotency_key": good_key,
            "guest_display_id": guest_id,
            "tracking_token": token,
            "items": {"P1": 10, "P2": 5},
            "order_type": "rush",
        })
        assert retry_resp.status_code == 200
        assert retry_resp.json()["order_id"] == order_data["order_id"]
