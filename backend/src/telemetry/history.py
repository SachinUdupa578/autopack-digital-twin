"""Historical telemetry storage — unified 1 Hz SQLite WAL time-series across all 19 assets.

Consumes the unified TelemetryIngestionService.snapshot() schema directly,
storing per-asset, per-signal rows with quality, provenance, and model_version.
Missing/dropped values are stored as NULL honestly (never fabricated).
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Dict, List, Optional

import aiosqlite

from ..assets.registry import get_asset_definition, resolve_asset_id
from ..config.settings import get_settings

_TABLE_READY_FOR_PATH: set[str] = set()
_RECORD_INTERVAL_S = 1.0  # Nominal 1 Hz persistence
_last_record_time: float = 0.0

NUMERIC_PERSISTED_SIGNALS = {
    "vibration_mms",
    "temperature_c",
    "current_amps",
    "conveyor_speed",
    "conveyor_position",
    "hopper_level",
    "hopper_fill_pct",
    "dispenser_rate",
    "optical_ball_count",
    "box_presence",
    "box_position_mm",
    "branch_occupancy",
    "jam_detected",
    "health_score",
}

RANGE_SECONDS_MAP: Dict[str, float] = {
    "1m": 60.0,
    "5m": 300.0,
    "15m": 900.0,
    "30m": 1800.0,
}

AGGREGATION_BUCKET_S: Dict[str, int] = {
    "raw": 0,
    "1s": 1,
    "10s": 10,
    "1m": 60,
}


async def _ensure_table(db: aiosqlite.Connection, db_key: str) -> None:
    if db_key in _TABLE_READY_FOR_PATH:
        return
    await db.execute("""
        CREATE TABLE IF NOT EXISTS telemetry_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recorded_at REAL NOT NULL,
            signal TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            value REAL,
            unit TEXT NOT NULL DEFAULT '',
            asset_id TEXT,
            quality TEXT NOT NULL DEFAULT 'FRESH',
            provenance TEXT NOT NULL DEFAULT 'observed',
            model_version TEXT NOT NULL DEFAULT 'health-model-v1.0.0'
        )
    """)
    cur = await db.execute("PRAGMA table_info(telemetry_history)")
    cols = {r[1] for r in await cur.fetchall()}
    for col, ddl in {
        "asset_id": "TEXT",
        "quality": "TEXT NOT NULL DEFAULT 'FRESH'",
        "provenance": "TEXT NOT NULL DEFAULT 'observed'",
        "model_version": "TEXT NOT NULL DEFAULT 'health-model-v1.0.0'",
    }.items():
        if col not in cols:
            await db.execute(f"ALTER TABLE telemetry_history ADD COLUMN {col} {ddl}")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_th_signal_entity_time "
        "ON telemetry_history(signal, entity_id, recorded_at)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_th_asset_signal_time "
        "ON telemetry_history(asset_id, signal, recorded_at)"
    )
    await db.commit()
    _TABLE_READY_FOR_PATH.add(db_key)


async def record_telemetry_snapshot(
    snapshot: dict,
    db_path_override: Optional[str] = None,
    force: bool = False,
) -> int:
    """Write a unified telemetry snapshot to SQLite WAL at nominal 1 Hz.

    Returns the number of rows persisted.
    """
    global _last_record_time
    now = float(snapshot.get("timestamp") or time.time())
    if not force and (now - _last_record_time < _RECORD_INTERVAL_S):
        return 0
    _last_record_time = now

    db_path = Path(db_path_override or get_settings().db_path)
    model_version = str(snapshot.get("model_version", "health-model-v1.0.0"))
    rows = []

    assets = snapshot.get("assets", {})
    if isinstance(assets, dict) and assets:
        for aid, adata in assets.items():
            signals = adata.get("signals", {})
            for sig_name, sig_obj in signals.items():
                if sig_name not in NUMERIC_PERSISTED_SIGNALS:
                    continue
                raw_val = sig_obj.get("value")
                num_val = float(raw_val) if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool) else None
                rows.append((
                    now,
                    sig_name,
                    aid,
                    num_val,
                    str(sig_obj.get("unit", "")),
                    aid,
                    str(sig_obj.get("quality", "FRESH")),
                    str(sig_obj.get("provenance", "observed")),
                    str(sig_obj.get("model_version", model_version)),
                ))
    else:
        # Legacy snapshot fallback if invoked directly by old callers
        for line_key, line_data in snapshot.get("lines", {}).items():
            mt = line_data.get("motor_temperature", {})
            val = mt.get("value") if isinstance(mt, dict) else line_data.get("temperature_c")
            num_val = float(val) if isinstance(val, (int, float)) else None
            rows.append((now, "temperature_c", line_key, num_val, "°C", line_key, "FRESH", "observed", model_version))

    if not rows:
        return 0

    try:
        async with aiosqlite.connect(db_path) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await _ensure_table(db, str(db_path.resolve()))
            await db.executemany(
                "INSERT INTO telemetry_history"
                "(recorded_at, signal, entity_id, value, unit, asset_id, quality, provenance, model_version) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                rows,
            )
            await db.commit()
        return len(rows)
    except Exception:
        return 0


async def query_history(
    signal: Optional[str] = None,
    entity_id: Optional[str] = None,
    asset_id: Optional[str] = None,
    line: Optional[str] = None,
    from_ts: Optional[float] = None,
    to_ts: Optional[float] = None,
    range_str: Optional[str] = None,
    aggregation: str = "raw",
    limit: int = 2000,
    db_path_override: Optional[str] = None,
) -> List[dict]:
    """Query persisted telemetry history with filtering and optional bucket aggregation."""
    db_path = Path(db_path_override or get_settings().db_path)
    if not db_path.exists():
        return []

    # Resolve signal aliases
    sig_filter = signal
    if sig_filter == "motor_temp":
        sig_filter = "temperature_c"

    conditions: List[str] = []
    params: list = []

    if sig_filter:
        conditions.append("signal = ?")
        params.append(sig_filter)

    target_asset = asset_id or entity_id
    if target_asset:
        canonical = resolve_asset_id(target_asset) or target_asset
        conditions.append("(asset_id = ? OR entity_id = ?)")
        params.extend([canonical, target_asset])

    if line and line != "all":
        if line == "shared":
            conditions.append("(asset_id = 'MAIN_BOX_CONVEYOR')")
        else:
            try:
                ln = int(line)
                conditions.append("(asset_id LIKE ?)")
                params.append(f"L{ln}_%")
            except ValueError:
                pass

    if range_str and range_str in RANGE_SECONDS_MAP and from_ts is None:
        from_ts = time.time() - RANGE_SECONDS_MAP[range_str]

    if from_ts is not None:
        conditions.append("recorded_at >= ?")
        params.append(from_ts)
    if to_ts is not None:
        conditions.append("recorded_at <= ?")
        params.append(to_ts)

    where = " AND ".join(conditions) if conditions else "1=1"
    bucket_s = AGGREGATION_BUCKET_S.get(aggregation, 0)

    try:
        async with aiosqlite.connect(db_path) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await _ensure_table(db, str(db_path.resolve()))

            if bucket_s > 0:
                sql = (
                    f"SELECT CAST(recorded_at / ? AS INTEGER) * ? AS bucket_ts, "
                    f"signal, COALESCE(asset_id, entity_id) AS aid, "
                    f"AVG(value), MIN(value), MAX(value), MAX(unit), MAX(quality), MAX(provenance), MAX(model_version) "
                    f"FROM telemetry_history WHERE {where} "
                    f"GROUP BY bucket_ts, signal, aid "
                    f"ORDER BY bucket_ts DESC LIMIT ?"
                )
                qparams = [bucket_s, bucket_s] + params + [limit]
                async with db.execute(sql, qparams) as cursor:
                    rows = await cursor.fetchall()
                return [
                    {
                        "ts": r[0],
                        "timestamp_ms": int(r[0] * 1000),
                        "signal": r[1],
                        "entity_id": r[2],
                        "asset_id": r[2],
                        "value": round(r[3], 4) if r[3] is not None else None,
                        "min_value": round(r[4], 4) if r[4] is not None else None,
                        "max_value": round(r[5], 4) if r[5] is not None else None,
                        "unit": r[6],
                        "quality": r[7],
                        "provenance": r[8],
                        "model_version": r[9],
                        "label": "SIMULATED",
                    }
                    for r in reversed(rows)
                ]
            else:
                sql = (
                    f"SELECT recorded_at, signal, entity_id, value, unit, "
                    f"COALESCE(asset_id, entity_id), quality, provenance, model_version "
                    f"FROM telemetry_history WHERE {where} "
                    f"ORDER BY recorded_at DESC LIMIT ?"
                )
                qparams = params + [limit]
                async with db.execute(sql, qparams) as cursor:
                    rows = await cursor.fetchall()
                return [
                    {
                        "ts": r[0],
                        "timestamp_ms": int(r[0] * 1000),
                        "signal": r[1],
                        "entity_id": r[2],
                        "asset_id": r[5],
                        "value": r[3],
                        "unit": r[4],
                        "quality": r[6],
                        "provenance": r[7],
                        "model_version": r[8],
                        "label": "SIMULATED",
                    }
                    for r in reversed(rows)
                ]
    except Exception:
        return []


async def available_signals(db_path_str: str) -> List[dict]:
    """List distinct (asset_id, signal, entity_id, unit) combinations in the history."""
    db_path = Path(db_path_str)
    if not db_path.exists():
        return []
    try:
        async with aiosqlite.connect(db_path) as db:
            await _ensure_table(db, str(db_path.resolve()))
            async with db.execute(
                "SELECT DISTINCT COALESCE(asset_id, entity_id) AS aid, signal, entity_id, unit "
                "FROM telemetry_history ORDER BY aid, signal"
            ) as cursor:
                rows = await cursor.fetchall()
            out = []
            for r in rows:
                defn = get_asset_definition(r[0])
                out.append({
                    "asset_id": r[0],
                    "asset_name": defn.name if defn else r[0],
                    "signal": r[1],
                    "entity_id": r[2],
                    "unit": r[3],
                })
            return out
    except Exception:
        return []
