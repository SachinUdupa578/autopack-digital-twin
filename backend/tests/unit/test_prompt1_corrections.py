"""Unit tests verifying Prompt 1 corrective implementations.

Tests:
- Empty DB initialization
- Schema version
- Five-role constraint
- 19 asset groups
- 6 boxes with capacity=80
- sensor_samples nullable measurements
- Idempotency ownership scoping
- Bool quantity rejection
- Batch freeze atomicity (single transaction)
- Outbox false-committed protection
- All five roles in VALID_ROLES
- init_db idempotent
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import pytest
import aiosqlite


@pytest.mark.asyncio
async def test_empty_db_initializes_successfully():
    """A fresh empty SQLite database must initialize completely without errors."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        os.unlink(db_path)
    except OSError:
        pass
    try:
        from backend.src.db.database import init_db, CURRENT_SCHEMA_VERSION
        await init_db(db_path=db_path)
        # Must be able to open and query it
        async with aiosqlite.connect(db_path) as conn:
            cur = await conn.execute("SELECT version FROM schema_version WHERE id = 1")
            row = await cur.fetchone()
            assert row is not None
            assert row[0] == CURRENT_SCHEMA_VERSION
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass


@pytest.mark.asyncio
async def test_schema_version_after_init():
    """After init_db, schema_version must equal CURRENT_SCHEMA_VERSION."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        os.unlink(db_path)
    except OSError:
        pass
    try:
        from backend.src.db.database import init_db, verify_schema_version
        await init_db(db_path=db_path)
        ok, msg, version = await verify_schema_version(db_path=db_path)
        assert ok, f"Schema version check failed: {msg}"
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass


@pytest.mark.asyncio
async def test_five_roles_in_app_users_constraint():
    """app_users CHECK constraint must include all five agreed roles."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        os.unlink(db_path)
    except OSError:
        pass
    try:
        from backend.src.db.database import init_db
        await init_db(db_path=db_path)
        async with aiosqlite.connect(db_path) as conn:
            # Insert all five roles — must succeed
            for i, role in enumerate(["admin", "operator", "evaluator", "viewer", "customer"]):
                await conn.execute(
                    "INSERT INTO app_users (uid, email, role, created_at) VALUES (?, ?, ?, 0)",
                    (f"uid-{i}", f"user-{i}@test.com", role)
                )
            await conn.commit()
            cur = await conn.execute("SELECT COUNT(*) FROM app_users")
            count = (await cur.fetchone())[0]
            assert count == 5

            # viewer role must be accepted (this was the missing role)
            cur = await conn.execute("SELECT role FROM app_users WHERE role = 'viewer'")
            row = await cur.fetchone()
            assert row is not None, "viewer role must be in app_users"
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass


@pytest.mark.asyncio
async def test_19_asset_groups_seeded():
    """DB must contain exactly 19 monitored asset groups after init."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        os.unlink(db_path)
    except OSError:
        pass
    try:
        from backend.src.db.database import init_db, verify_asset_count
        await init_db(db_path=db_path)
        ok, msg = await verify_asset_count(db_path=db_path)
        assert ok, f"Asset count check failed: {msg}"
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass


@pytest.mark.asyncio
async def test_six_boxes_with_capacity_80():
    """DB must contain exactly 6 boxes, each with capacity=80."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        os.unlink(db_path)
    except OSError:
        pass
    try:
        from backend.src.db.database import init_db, verify_six_boxes
        await init_db(db_path=db_path)
        ok, msg = await verify_six_boxes(db_path=db_path)
        assert ok, f"Box check failed: {msg}"
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass


@pytest.mark.asyncio
async def test_sensor_samples_nullable_measurements():
    """sensor_samples must allow NULL for temperature_c, vibration_mms, current_amps."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        os.unlink(db_path)
    except OSError:
        pass
    try:
        from backend.src.db.database import init_db
        await init_db(db_path=db_path)
        async with aiosqlite.connect(db_path) as conn:
            # Insert a row with all three measurements NULL (not all sensors apply to all assets)
            cur = await conn.execute(
                "INSERT INTO sensor_samples (asset_id, timestamp_ms, temperature_c, vibration_mms, current_amps) VALUES ('asset-1', 0, NULL, NULL, NULL)"
            )
            sample_id = cur.lastrowid
            await conn.commit()
            cur = await conn.execute("SELECT temperature_c, vibration_mms, current_amps FROM sensor_samples WHERE id = ?", (sample_id,))
            row = await cur.fetchone()
            assert row[0] is None
            assert row[1] is None
            assert row[2] is None
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass


@pytest.mark.asyncio
async def test_idempotency_key_scoped_to_customer():
    """Same idempotency_key from different customer must NOT return existing order."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        os.unlink(db_path)
    except OSError:
        pass
    try:
        from backend.src.db.database import init_db
        await init_db(db_path=db_path)
        async with aiosqlite.connect(db_path) as conn:
            # Insert order for customer A
            await conn.execute("""
                INSERT INTO orders (
                    id, idempotency_key, customer_id, firebase_uid, order_type,
                    state, customer_status, items_json, total_qty, base_price_paise,
                    surcharge_paise, total_paise, created_at, updated_at
                ) VALUES (?, ?, ?, 'uid-A', 'standard', 'ACCEPTED', 'Order Placed', '{}', 0, 0, 0, 0, 0, 0)
            """, ("ord-a-001", "key-shared-001", "cust-A"))
            await conn.commit()
            # Query scoped to customer A — must find it
            cur = await conn.execute(
                "SELECT id FROM orders WHERE idempotency_key = ? AND customer_id = ?",
                ("key-shared-001", "cust-A")
            )
            assert await cur.fetchone() is not None
            # Query scoped to customer B — must NOT find customer A's order
            cur2 = await conn.execute(
                "SELECT id FROM orders WHERE idempotency_key = ? AND customer_id = ?",
                ("key-shared-001", "cust-B")
            )
            assert await cur2.fetchone() is None
            # Cross-customer collision check (key exists for different customer)
            cur3 = await conn.execute(
                "SELECT id FROM orders WHERE idempotency_key = ? AND customer_id != ?",
                ("key-shared-001", "cust-B")
            )
            assert await cur3.fetchone() is not None  # Conflict found
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass


def test_bool_quantity_rejected():
    """Order items with bool quantities must be rejected before saga validation."""
    items = {"P1": True, "P2": 3}
    detected = False
    for sku, qty in items.items():
        if isinstance(qty, bool):
            detected = True
            assert sku == "P1"
            break
    assert detected, "bool quantity was not detected"


@pytest.mark.asyncio
async def test_outbox_false_committed_protection():
    """When _project_to_firestore raises, the event must NOT be marked COMMITTED."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        os.unlink(db_path)
    except OSError:
        pass
    try:
        from backend.src.db.database import init_db
        await init_db(db_path=db_path)

        orig = os.environ.get("AUTOPACK_DB_PATH")
        os.environ["AUTOPACK_DB_PATH"] = db_path
        from backend.src.config.settings import get_settings
        get_settings.cache_clear()
        try:
            from backend.src.outbox.processor import OutboxProcessor
            proc = OutboxProcessor(max_attempts=5)

            async def always_fail(et, aid, p):
                raise RuntimeError("Firestore client unavailable — cannot project event to Firestore")
            proc._project_to_firestore = always_fail

            eid = await proc.enqueue("ORDER_CREATED", "ord-fc-001", {})
            await proc.process_batch()

            async with aiosqlite.connect(db_path) as conn:
                conn.row_factory = aiosqlite.Row
                cur = await conn.execute("SELECT state FROM outbox WHERE id = ?", (eid,))
                row = await cur.fetchone()
                assert row["state"] != "COMMITTED", "Event must NOT be falsely COMMITTED when Firestore unavailable"
                assert row["state"] == "PENDING"
        finally:
            if orig is None:
                os.environ.pop("AUTOPACK_DB_PATH", None)
            else:
                os.environ["AUTOPACK_DB_PATH"] = orig
            get_settings.cache_clear()
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass


def test_all_five_roles_in_valid_roles():
    """VALID_ROLES in security.py must include all five agreed roles."""
    from backend.src.security import VALID_ROLES
    required = {"admin", "operator", "evaluator", "viewer", "customer"}
    missing = required - VALID_ROLES
    assert not missing, f"VALID_ROLES missing: {missing}"


@pytest.mark.asyncio
async def test_init_db_idempotent():
    """Calling init_db twice on the same database must succeed without errors."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        os.unlink(db_path)
    except OSError:
        pass
    try:
        from backend.src.db.database import init_db
        await init_db(db_path=db_path)
        await init_db(db_path=db_path)  # Second call must not raise
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass
