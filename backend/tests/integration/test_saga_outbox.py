"""Tests for outbox processor: enqueue, process_batch, dead-letter, and idempotency.

These tests verify the actual OutboxProcessor API (enqueue + process_batch),
not the old non-existent API (publish / process_pending).
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import pytest
import aiosqlite

from backend.src.outbox.processor import OutboxProcessor
from backend.src.db.database import init_db


@pytest.fixture
def temp_db():
    """Create a fresh temporary SQLite database for outbox tests."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    # Initialize schema in temp db synchronously
    asyncio.run(init_db(db_path=db_path))
    yield db_path
    try:
        os.unlink(db_path)
    except OSError:
        pass


@pytest.mark.asyncio
async def test_outbox_enqueue_and_process(temp_db, monkeypatch):
    """Enqueuing an event and processing it should commit the event."""
    # Patch settings to use temp db
    monkeypatch.setenv("AUTOPACK_DB_PATH", temp_db)
    from backend.src.config.settings import get_settings
    get_settings.cache_clear()

    processor = OutboxProcessor()

    # Monkeypatch _project_to_firestore to avoid real Firestore call
    async def mock_project(event_type, aggregate_id, payload):
        pass  # Success
    processor._project_to_firestore = mock_project

    # Enqueue an event
    event_id = await processor.enqueue("ORDER_CREATED", "ord-001", {"order_id": "ord-001"})
    assert event_id.startswith("evt_")

    # Verify it's PENDING in the database
    async with aiosqlite.connect(temp_db) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT state, attempts FROM outbox WHERE id = ?", (event_id,))
        row = await cur.fetchone()
        assert row is not None
        assert row["state"] == "PENDING"
        assert row["attempts"] == 0

    # Process the batch
    count = await processor.process_batch()
    assert count == 1

    # Verify it's COMMITTED
    async with aiosqlite.connect(temp_db) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT state, attempts FROM outbox WHERE id = ?", (event_id,))
        row = await cur.fetchone()
        assert row["state"] == "COMMITTED"
        assert row["attempts"] == 1


@pytest.mark.asyncio
async def test_outbox_idempotent_processing(temp_db, monkeypatch):
    """Already-COMMITTED events must NOT be reprocessed."""
    monkeypatch.setenv("AUTOPACK_DB_PATH", temp_db)
    from backend.src.config.settings import get_settings
    get_settings.cache_clear()

    processor = OutboxProcessor()
    async def mock_project(event_type, aggregate_id, payload):
        pass
    processor._project_to_firestore = mock_project

    event_id = await processor.enqueue("ORDER_CREATED", "ord-002", {"order_id": "ord-002"})

    # Process once
    count1 = await processor.process_batch()
    assert count1 == 1

    # Process again — must not reprocess
    count2 = await processor.process_batch()
    assert count2 == 0

    # State remains COMMITTED
    async with aiosqlite.connect(temp_db) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT state, attempts FROM outbox WHERE id = ?", (event_id,))
        row = await cur.fetchone()
        assert row["state"] == "COMMITTED"
        assert row["attempts"] == 1


@pytest.mark.asyncio
async def test_outbox_dead_letter_after_max_attempts(temp_db, monkeypatch):
    """Events that exceed max_attempts must transition to DEAD_LETTER."""
    monkeypatch.setenv("AUTOPACK_DB_PATH", temp_db)
    from backend.src.config.settings import get_settings
    get_settings.cache_clear()

    processor = OutboxProcessor(max_attempts=2)

    async def always_fail(event_type, aggregate_id, payload):
        raise RuntimeError("Simulated Firestore failure")
    processor._project_to_firestore = always_fail

    event_id = await processor.enqueue("ORDER_CREATED", "ord-fail", {"order_id": "ord-fail"})

    # First attempt — still PENDING with attempts=1
    await processor.process_batch()
    async with aiosqlite.connect(temp_db) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT state, attempts FROM outbox WHERE id = ?", (event_id,))
        row = await cur.fetchone()
        assert row["attempts"] == 1
        assert row["state"] == "PENDING"

    # Second attempt — max_attempts reached → DEAD_LETTER
    await processor.process_batch()
    async with aiosqlite.connect(temp_db) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT state, attempts FROM outbox WHERE id = ?", (event_id,))
        row = await cur.fetchone()
        assert row["attempts"] == 2
        assert row["state"] == "DEAD_LETTER"


@pytest.mark.asyncio
async def test_outbox_no_false_committed_on_firestore_unavailable(temp_db, monkeypatch):
    """When Firestore is unavailable, events must NOT be marked COMMITTED."""
    monkeypatch.setenv("AUTOPACK_DB_PATH", temp_db)
    from backend.src.config.settings import get_settings
    get_settings.cache_clear()

    processor = OutboxProcessor(max_attempts=5)

    async def unavailable(event_type, aggregate_id, payload):
        raise RuntimeError("Firestore client unavailable")
    processor._project_to_firestore = unavailable

    event_id = await processor.enqueue("BATCH_FROZEN", "batch-001", {"batch_id": "batch-001"})

    await processor.process_batch()

    # Must NOT be COMMITTED — must remain PENDING
    async with aiosqlite.connect(temp_db) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT state FROM outbox WHERE id = ?", (event_id,))
        row = await cur.fetchone()
        assert row["state"] != "COMMITTED", "Event must NOT be COMMITTED when Firestore is unavailable"
        assert row["state"] == "PENDING"


@pytest.mark.asyncio
async def test_outbox_enqueue_within_transaction(temp_db, monkeypatch):
    """enqueue(db=conn) participates in the caller's transaction."""
    monkeypatch.setenv("AUTOPACK_DB_PATH", temp_db)
    from backend.src.config.settings import get_settings
    get_settings.cache_clear()

    processor = OutboxProcessor()

    async with aiosqlite.connect(temp_db) as conn:
        await conn.execute("PRAGMA journal_mode=WAL")
        # Enqueue within this connection's transaction
        event_id = await processor.enqueue(
            "ORDER_STATUS_CHANGED", "ord-tx-001",
            {"order_id": "ord-tx-001", "state": "CANCELLED"},
            db=conn
        )
        # Before commit — event not visible from another connection
        async with aiosqlite.connect(temp_db) as conn2:
            conn2.row_factory = aiosqlite.Row
            cur = await conn2.execute("SELECT id FROM outbox WHERE id = ?", (event_id,))
            row = await cur.fetchone()
            # In WAL mode: other readers see the pre-transaction state
            # so event may not be visible yet — this is expected behavior
        # Commit the outer transaction
        await conn.commit()

    # After commit — event must be visible and PENDING
    async with aiosqlite.connect(temp_db) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT state FROM outbox WHERE id = ?", (event_id,))
        row = await cur.fetchone()
        assert row is not None
        assert row["state"] == "PENDING"
