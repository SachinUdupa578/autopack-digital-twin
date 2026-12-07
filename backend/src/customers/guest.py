"""Guest identity management with atomic sequence generation and secure tracking tokens."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Tuple
import aiosqlite

from ..config.settings import get_settings


def hash_tracking_token(token: str) -> str:
    """Hash the private tracking token with SHA-256."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def issue_guest_identity() -> Tuple[str, str]:
    """Atomically issue sequential Guest_N display ID and high-entropy private tracking token."""
    settings = get_settings()
    token = secrets.token_urlsafe(32)
    token_hash = hash_tracking_token(token)
    now_ms = int(time.time() * 1000)

    async with aiosqlite.connect(settings.db_path) as conn:
        # Atomic sequence increment
        await conn.execute("BEGIN IMMEDIATE")
        cursor = await conn.execute("SELECT next_val FROM guest_sequence WHERE id = 1")
        row = await cursor.fetchone()
        next_val = row[0] if row else 1

        display_id = f"Guest_{next_val}"

        await conn.execute("UPDATE guest_sequence SET next_val = next_val + 1 WHERE id = 1")
        await conn.execute("""
            INSERT INTO guests (guest_display_id, token_hash, created_at, last_seen_at)
            VALUES (?, ?, ?, ?)
        """, (display_id, token_hash, now_ms, now_ms))
        await conn.commit()

    return display_id, token


async def verify_guest_token(display_id: str, token: str) -> bool:
    """Verify that the provided token matches the hashed token for display_id."""
    settings = get_settings()
    expected_hash = hash_tracking_token(token)

    async with aiosqlite.connect(settings.db_path) as conn:
        cursor = await conn.execute("""
            SELECT token_hash FROM guests WHERE guest_display_id = ?
        """, (display_id,))
        row = await cursor.fetchone()
        if not row:
            return False
        stored_hash = row[0]
        return hmac.compare_digest(stored_hash, expected_hash)
