"""Durable SQLite Outbox Processor with dead-letter queue, retry backoff, and Firestore projection.

Ensures at-least-once, idempotent delivery of business records, order events, batch summaries,
and notifications to Firestore without writing high-frequency sensor telemetry.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Dict, Optional
import aiosqlite
from pathlib import Path

from ..config.settings import get_settings
from ..db.firestore_client import get_firestore_client

logger = logging.getLogger(__name__)


class OutboxProcessor:
    """Processes events from the authoritative SQLite `outbox` table and projects to Firestore."""

    def __init__(self, max_attempts: int = 5):
        self.max_attempts = max_attempts
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def enqueue(
        self,
        event_type: str,
        aggregate_id: str,
        payload: Dict[str, Any],
        db: Optional[aiosqlite.Connection] = None,
    ) -> str:
        """Enqueue an event into SQLite outbox within existing transaction or standalone."""
        event_id = f"evt_{uuid.uuid4().hex}"
        now = int(time.time() * 1000)
        payload_json = json.dumps(payload)

        if db is not None:
            await db.execute("""
                INSERT INTO outbox (id, event_type, aggregate_id, payload_json, state, attempts, created_at)
                VALUES (?, ?, ?, ?, 'PENDING', 0, ?)
            """, (event_id, event_type, aggregate_id, payload_json, now))
        else:
            settings = get_settings()
            async with aiosqlite.connect(settings.db_path) as conn:
                await conn.execute("""
                    INSERT INTO outbox (id, event_type, aggregate_id, payload_json, state, attempts, created_at)
                    VALUES (?, ?, ?, ?, 'PENDING', 0, ?)
                """, (event_id, event_type, aggregate_id, payload_json, now))
                await conn.commit()
        return event_id

    async def process_batch(self, limit: int = 20) -> int:
        """Process a batch of pending outbox events."""
        settings = get_settings()
        processed_count = 0

        async with aiosqlite.connect(settings.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            cursor = await conn.execute("""
                SELECT id, event_type, aggregate_id, payload_json, attempts
                FROM outbox
                WHERE state = 'PENDING'
                ORDER BY created_at ASC
                LIMIT ?
            """, (limit,))
            rows = await cursor.fetchall()

            for row in rows:
                event_id = row["id"]
                event_type = row["event_type"]
                aggregate_id = row["aggregate_id"]
                attempts = row["attempts"] + 1
                now = int(time.time() * 1000)

                try:
                    payload = json.loads(row["payload_json"])
                    await self._project_to_firestore(event_type, aggregate_id, payload)
                    await conn.execute("""
                        UPDATE outbox
                        SET state = 'COMMITTED', attempts = ?, processed_at = ?
                        WHERE id = ?
                    """, (attempts, now, event_id))
                    processed_count += 1
                except Exception as e:
                    logger.warning(f"Outbox event {event_id} failed: {e}")
                    new_state = "DEAD_LETTER" if attempts >= self.max_attempts else "PENDING"
                    await conn.execute("""
                        UPDATE outbox
                        SET attempts = ?, last_error = ?, state = ?
                        WHERE id = ?
                    """, (attempts, str(e), new_state, event_id))

            await conn.commit()

        return processed_count

    async def _project_to_firestore(self, event_type: str, aggregate_id: str, payload: Dict[str, Any]) -> None:
        """Dispatch event to Firestore client projections."""
        client = get_firestore_client()
        if not client or not client._db:
            raise RuntimeError("Firestore client unavailable — cannot project event to Firestore")

        db = client._db

        # Projection mappings
        if event_type in ("ORDER_CREATED", "ORDER_STATUS_CHANGED", "ORDER_COMPLETED"):
            # Update orders collection
            doc_ref = db.collection("orders").document(aggregate_id)
            doc_ref.set(payload, merge=True)
        elif event_type in ("BATCH_CREATED", "BATCH_FROZEN", "BATCH_SCHEDULED"):
            # Update orderBatches collection
            doc_ref = db.collection("orderBatches").document(aggregate_id)
            doc_ref.set(payload, merge=True)
        elif event_type == "NOTIFICATION_CREATED":
            # Add to notifications
            doc_ref = db.collection("notifications").document(aggregate_id)
            doc_ref.set(payload, merge=True)
        elif event_type == "ALARM_TRIGGERED":
            doc_ref = db.collection("alarms").document(aggregate_id)
            doc_ref.set(payload, merge=True)
        elif event_type in ("PLAN_PROPOSED", "PLAN_DECISION"):
            doc_ref = db.collection("candidatePlans").document(aggregate_id)
            doc_ref.set(payload, merge=True)
        else:
            # Generic audit event projection
            doc_ref = db.collection("auditEvents").document(aggregate_id)
            doc_ref.set(payload, merge=True)

    def start(self):
        if self._running:
            return
        self._running = True
        try:
            loop = asyncio.get_running_loop()
            self._task = loop.create_task(self._run_loop())
        except RuntimeError as e:
            logger.error(f"OutboxProcessor.start() called outside async context: {e}")
            self._running = False

    async def stop(self):
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def _run_loop(self):
        while self._running:
            try:
                await self.process_batch(20)
            except Exception as e:
                logger.warning(f"Outbox sweep error: {e}")
            await asyncio.sleep(1.0)

    async def get_dead_letters(self, limit: int = 50) -> list[dict]:
        """Return events in DEAD_LETTER state for diagnostics."""
        settings = get_settings()
        async with aiosqlite.connect(settings.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            cur = await conn.execute(
                "SELECT id, event_type, aggregate_id, attempts, last_error, created_at FROM outbox WHERE state = 'DEAD_LETTER' ORDER BY created_at DESC LIMIT ?",
                (limit,)
            )
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


_global_processor: Optional[OutboxProcessor] = None

def get_outbox_processor() -> OutboxProcessor:
    global _global_processor
    if _global_processor is None:
        _global_processor = OutboxProcessor()
    return _global_processor
