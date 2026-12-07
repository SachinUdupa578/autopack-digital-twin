"""60-Second Order Intake Batch Collector.

Enforces:
- Fixed 60-second collection windows once system is RUNNING.
- Orders received during a window are assigned to an immutable batch.
- When window expires, batch transitions COLLECTING -> FROZEN.
- Frozen batches await AI scheduling without lost orders.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Dict, List, Optional
import aiosqlite

from ..config.settings import get_settings

logger = logging.getLogger(__name__)

BATCH_WINDOW_SECONDS = 60


class BatchCollector:
    """Manages 60-second immutable batch collection windows."""

    def __init__(self, window_seconds: int = BATCH_WINDOW_SECONDS):
        self.window_seconds = window_seconds
        self.current_batch_id: Optional[str] = None
        self.current_window_start_ms: int = 0
        self.current_window_end_ms: int = 0
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

    async def initialize_window(self) -> str:
        """Create a new collection window if none active."""
        async with self._lock:
            now_ms = int(time.time() * 1000)
            if self.current_batch_id and now_ms < self.current_window_end_ms:
                return self.current_batch_id

            batch_id = f"batch_{uuid.uuid4().hex[:10]}"
            self.current_batch_id = batch_id
            self.current_window_start_ms = now_ms
            self.current_window_end_ms = now_ms + (self.window_seconds * 1000)

            settings = get_settings()
            async with aiosqlite.connect(settings.db_path) as conn:
                await conn.execute("""
                    INSERT INTO order_batches (id, window_start_ms, window_end_ms, total_orders, total_balls, status, created_at)
                    VALUES (?, ?, ?, 0, 0, 'COLLECTING', ?)
                """, (batch_id, self.current_window_start_ms, self.current_window_end_ms, now_ms))
                await conn.commit()

            logger.info(f"Opened new order batch {batch_id} (window: {self.window_seconds}s)")
            return batch_id

    async def add_order(self, order_id: str, ball_count: int) -> str:
        """Add an order to the current active batch atomically."""
        await self.initialize_window()
        async with self._lock:
            batch_id = self.current_batch_id
            now_ms = int(time.time() * 1000)
            settings = get_settings()

            async with aiosqlite.connect(settings.db_path) as conn:
                await conn.execute("PRAGMA foreign_keys=OFF")
                await conn.execute("""
                    INSERT INTO batch_orders (batch_id, order_id, added_at)
                    VALUES (?, ?, ?)
                """, (batch_id, order_id, now_ms))

                await conn.execute("""
                    UPDATE order_batches
                    SET total_orders = total_orders + 1,
                        total_balls = total_balls + ?
                    WHERE id = ?
                """, (ball_count, batch_id))

                await conn.execute("""
                    UPDATE orders
                    SET batch_id = ?, updated_at = ?
                    WHERE id = ?
                """, (batch_id, now_ms, order_id))

                await conn.commit()

            return batch_id

    async def freeze_current_batch(self) -> Optional[str]:
        """Freeze current batch and seal its membership — enqueue into coordinator if non-empty."""
        async with self._lock:
            if not self.current_batch_id:
                return None

            batch_id = self.current_batch_id
            win_start = self.current_window_start_ms
            win_end = self.current_window_end_ms
            now_ms = int(time.time() * 1000)
            settings = get_settings()

            outbox = None
            try:
                from ..outbox.processor import get_outbox_processor
                outbox = get_outbox_processor()
            except Exception as exc:
                logger.warning(f"Outbox processor unavailable during batch freeze: {exc}")

            async with aiosqlite.connect(settings.db_path) as conn:
                await conn.execute("PRAGMA journal_mode=WAL")
                await conn.execute("PRAGMA foreign_keys=ON")
                cur = await conn.execute("SELECT total_orders, total_balls FROM order_batches WHERE id = ?", (batch_id,))
                row = await cur.fetchone()
                total_orders = row[0] if row else 0
                total_balls = row[1] if row else 0
                next_planning = "READY" if total_orders > 0 else "EMPTY_WAITING"
                await conn.execute("""
                    UPDATE order_batches
                    SET status = 'FROZEN', planning_status = ?, frozen_at = ?
                    WHERE id = ? AND status = 'COLLECTING'
                """, (next_planning, now_ms, batch_id))
                if outbox is not None and total_orders > 0:
                    await outbox.enqueue("BATCH_FROZEN", batch_id, {
                        "batch_id": batch_id,
                        "status": "FROZEN",
                        "frozen_at": now_ms,
                        "total_orders": total_orders,
                        "total_balls": total_balls,
                    }, db=conn)
                await conn.commit()

            logger.info(
                f"Order batch {batch_id} sealed as FROZEN ({next_planning}, {total_orders} orders, {total_balls} balls)"
            )
            self.current_batch_id = None

            if total_orders > 0:
                try:
                    from ..agents.coordinator import get_batch_planning_coordinator
                    get_batch_planning_coordinator().enqueue_frozen_batch(
                        batch_id=batch_id,
                        window_start_ms=win_start,
                        window_end_ms=win_end,
                    )
                except Exception as exc:
                    logger.warning(f"Could not enqueue batch {batch_id} to coordinator: {exc}")

            return batch_id

    def start(self):
        if self._running:
            return
        self._running = True
        try:
            loop = asyncio.get_running_loop()
            self._task = loop.create_task(self._collector_loop())
        except RuntimeError as e:
            logger.error(f"BatchCollector.start() called outside async context: {e}")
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

    async def _collector_loop(self):
        while self._running:
            try:
                now_ms = int(time.time() * 1000)
                if self.current_batch_id and now_ms >= self.current_window_end_ms:
                    await self.freeze_current_batch()
            except Exception as e:
                logger.warning(f"Batch collector tick error: {e}")
            await asyncio.sleep(1.0)


    async def recover_collecting_batch(self) -> Optional[str]:
        """On startup, recover any COLLECTING batch from the database."""
        settings = get_settings()
        async with aiosqlite.connect(settings.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            cur = await conn.execute(
                "SELECT id, window_start_ms, window_end_ms FROM order_batches WHERE status = 'COLLECTING' ORDER BY created_at DESC LIMIT 1"
            )
            row = await cur.fetchone()
            if row:
                now_ms = int(time.time() * 1000)
                if now_ms < row["window_end_ms"]:
                    # Window still active — resume it
                    self.current_batch_id = row["id"]
                    self.current_window_start_ms = row["window_start_ms"]
                    self.current_window_end_ms = row["window_end_ms"]
                    logger.info(f"Recovered COLLECTING batch {row['id']} (expires in {(row['window_end_ms'] - now_ms)//1000}s)")
                    return row["id"]
                else:
                    # Window expired while system was down — freeze it now
                    logger.warning(f"Found expired COLLECTING batch {row['id']} on startup, freezing now")
                    self.current_batch_id = row["id"]
                    self.current_window_start_ms = row["window_start_ms"]
                    self.current_window_end_ms = row["window_end_ms"]
                    await self.freeze_current_batch()
        return None


_collector_instance: Optional[BatchCollector] = None

def get_batch_collector() -> BatchCollector:
    global _collector_instance
    if _collector_instance is None:
        _collector_instance = BatchCollector()
    return _collector_instance
