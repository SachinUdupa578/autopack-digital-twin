"""SQLite database schema initialization, versioned migrations, and transactional helpers.

Design principles:
- Schema version tracked in `schema_version` table.
- Migrations are idempotent and transactional where possible.
- Empty database initializes completely in one pass.
- Existing databases migrate without deleting rows.
- WAL mode and foreign keys enabled on every connection open.
- Boxes always created BEFORE ALTER TABLE attempts on them.
- Outbox always created BEFORE ALTER TABLE attempts on it.
- app_users role constraint includes all five agreed roles.
- sensor_samples allows NULL for sensors that do not apply to a given asset.
- plan_blocks has permanent semantics: unblocked_at / unblocked_by are
  preserved for audit but ordinary application code must NOT set them;
  permanent blocks must only be lifted by an explicit admin action with
  full audit trail.
"""
from __future__ import annotations

import aiosqlite
import logging
from pathlib import Path
from ..config.settings import get_settings

logger = logging.getLogger(__name__)

# Bump this whenever a new migration is added.
CURRENT_SCHEMA_VERSION = 7


async def get_db_connection(db_path: str | None = None) -> aiosqlite.Connection:
    """Open a WAL-mode foreign-keys-enabled connection."""
    if db_path is None:
        db_path = get_settings().db_path
    conn = await aiosqlite.connect(db_path)
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA foreign_keys=ON")
    return conn


async def init_db(db_path: str | None = None) -> None:
    """Initialize the SQLite WAL database and run versioned migrations.

    Safe to call multiple times (idempotent).
    Uses a separate temporary database when db_path is provided explicitly
    (e.g. in test fixtures) so the production database is never touched.
    """
    if db_path is None:
        settings = get_settings()
        db_path = settings.db_path

    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(db_path) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        await _ensure_schema_version_table(db)
        current_version = await _get_schema_version(db)
        await _run_migrations(db, current_version)
        await db.commit()
        logger.info("Database initialized at schema version %d", CURRENT_SCHEMA_VERSION)


# ---------------------------------------------------------------------------
# Schema version management
# ---------------------------------------------------------------------------

async def _ensure_schema_version_table(db: aiosqlite.Connection) -> None:
    await db.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            version INTEGER NOT NULL DEFAULT 0,
            applied_at INTEGER NOT NULL DEFAULT 0
        )
    """)
    await db.execute("INSERT OR IGNORE INTO schema_version (id, version, applied_at) VALUES (1, 0, 0)")
    await db.commit()


async def _get_schema_version(db: aiosqlite.Connection) -> int:
    cursor = await db.execute("SELECT version FROM schema_version WHERE id = 1")
    row = await cursor.fetchone()
    return row[0] if row else 0


async def _set_schema_version(db: aiosqlite.Connection, version: int) -> None:
    import time
    now_ms = int(time.time() * 1000)
    await db.execute(
        "UPDATE schema_version SET version = ?, applied_at = ? WHERE id = 1",
        (version, now_ms),
    )


# ---------------------------------------------------------------------------
# Migration dispatcher
# ---------------------------------------------------------------------------

async def _run_migrations(db: aiosqlite.Connection, from_version: int) -> None:
    """Apply all pending migrations in order."""
    migrations = [
        (1, _migration_v1_base_schema),
        (2, _migration_v2_add_viewer_role_and_sensor_nullability),
        (3, _migration_v3_outbox_retry_fields),
        (4, _migration_v4_delivery_and_checkpoints),
        (5, _migration_v5_canonical_19_assets_health_alarms_scenarios),
        (6, _migration_v6_agent_competition_error_log_rl_experience),
        (7, _migration_v7_customer_portal_estimates_and_notifications),
    ]

    for target_version, migration_fn in migrations:
        if from_version < target_version:
            logger.info("Applying database migration v%d…", target_version)
            try:
                await migration_fn(db)
                await _set_schema_version(db, target_version)
                await db.commit()
                logger.info("Migration v%d applied successfully.", target_version)
            except Exception as exc:
                logger.error("Migration v%d failed: %s", target_version, exc)
                raise


# ---------------------------------------------------------------------------
# Migration v1: Complete base schema
# This runs on a fresh empty database OR an older database that pre-dates
# the versioning system (from_version == 0).
# All CREATE TABLE … IF NOT EXISTS statements are safe to run again.
# ---------------------------------------------------------------------------

async def _migration_v1_base_schema(db: aiosqlite.Connection) -> None:
    """Create the full authoritative base schema."""

    # 1. Identity & Guest Sequence
    await db.execute("""
        CREATE TABLE IF NOT EXISTS guest_sequence (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            next_val INTEGER NOT NULL DEFAULT 1
        )
    """)
    await db.execute("INSERT OR IGNORE INTO guest_sequence (id, next_val) VALUES (1, 1)")

    await db.execute("""
        CREATE TABLE IF NOT EXISTS guests (
            guest_display_id TEXT PRIMARY KEY,
            token_hash TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            last_seen_at INTEGER NOT NULL
        )
    """)

    # NOTE: viewer IS included. This is the corrected five-role constraint.
    # We handle the old four-role constraint in migration v2.
    await db.execute("""
        CREATE TABLE IF NOT EXISTS app_users (
            uid TEXT PRIMARY KEY,
            email TEXT,
            role TEXT NOT NULL CHECK(role IN ('admin', 'operator', 'evaluator', 'viewer', 'customer')),
            created_at INTEGER NOT NULL
        )
    """)

    # 2. Product Catalogue
    await db.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY CHECK(id IN ('P1','P2','P3','P4')),
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            price_paise INTEGER NOT NULL,
            color TEXT NOT NULL,
            material TEXT NOT NULL DEFAULT 'transparent_glass',
            max_order_qty INTEGER NOT NULL DEFAULT 20,
            created_at INTEGER NOT NULL
        )
    """)
    now_ms = 1700000000000
    await db.execute("""
        INSERT OR IGNORE INTO products (id, name, description, price_paise, color, material, max_order_qty, created_at)
        VALUES
        ('P1', 'Ruby Marble Sphere', 'Deep red transparent glass marble sphere', 10000, '#EF4444', 'transparent_glass', 20, ?),
        ('P2', 'Amber Marble Sphere', 'Warm amber-yellow transparent glass marble sphere', 20000, '#F59E0B', 'transparent_glass', 20, ?),
        ('P3', 'Cobalt Marble Sphere', 'Vibrant cobalt blue transparent glass marble sphere', 30000, '#3B82F6', 'transparent_glass', 20, ?),
        ('P4', 'Emerald Marble Sphere', 'Lustrous emerald green transparent glass marble sphere', 50000, '#10B981', 'transparent_glass', 20, ?)
    """, (now_ms, now_ms, now_ms, now_ms))

    # 3. Orders
    await db.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            idempotency_key TEXT UNIQUE NOT NULL,
            customer_id TEXT NOT NULL,
            firebase_uid TEXT NOT NULL,
            guest_display_id TEXT,
            order_type TEXT NOT NULL CHECK(order_type IN ('standard','rush')),
            state TEXT NOT NULL DEFAULT 'PENDING',
            customer_status TEXT NOT NULL DEFAULT 'Order Placed',
            items_json TEXT NOT NULL,
            total_qty INTEGER NOT NULL,
            base_price_paise INTEGER NOT NULL,
            surcharge_paise INTEGER NOT NULL DEFAULT 0,
            total_paise INTEGER NOT NULL,
            batch_id TEXT,
            box_id TEXT,
            deadline_us INTEGER,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            completed_at INTEGER
        )
    """)
    await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_batch ON orders(batch_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_state ON orders(state)")
    # Composite index for safe idempotency checks scoped to customer
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_orders_ikey_customer ON orders(idempotency_key, customer_id)"
    )

    # 4. Order Batches (60-second fixed collection windows)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS order_batches (
            id TEXT PRIMARY KEY,
            window_start_ms INTEGER NOT NULL,
            window_end_ms INTEGER NOT NULL,
            total_orders INTEGER NOT NULL DEFAULT 0,
            total_balls INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'COLLECTING'
                CHECK(status IN ('COLLECTING','FROZEN','PLANNING','SCHEDULED','EXECUTING','COMPLETED')),
            winning_plan_id TEXT,
            created_at INTEGER NOT NULL,
            frozen_at INTEGER
        )
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS batch_orders (
            batch_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            added_at INTEGER NOT NULL,
            PRIMARY KEY (batch_id, order_id),
            FOREIGN KEY (batch_id) REFERENCES order_batches(id) ON DELETE CASCADE,
            FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
        )
    """)

    # 5. Inventory & Authoritative Ledger
    await db.execute("""
        CREATE TABLE IF NOT EXISTS inventory_accounts (
            account_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            account_type TEXT NOT NULL
                CHECK(account_type IN ('STORAGE', 'HOPPER', 'LINE_CONVEYOR', 'BOX', 'SINK', 'LOSS', 'RESERVATION'))
        )
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS inventory_balances (
            account_id TEXT NOT NULL,
            product TEXT NOT NULL CHECK(product IN ('P1','P2','P3','P4')),
            quantity INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (account_id, product),
            FOREIGN KEY (account_id) REFERENCES inventory_accounts(account_id)
        )
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS inventory_transactions (
            id TEXT PRIMARY KEY,
            source_account TEXT NOT NULL,
            dest_account TEXT NOT NULL,
            product TEXT NOT NULL CHECK(product IN ('P1','P2','P3','P4')),
            quantity INTEGER NOT NULL CHECK(quantity > 0),
            order_id TEXT,
            box_id TEXT,
            reason TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            FOREIGN KEY (source_account) REFERENCES inventory_accounts(account_id),
            FOREIGN KEY (dest_account) REFERENCES inventory_accounts(account_id)
        )
    """)

    # 5b. Simulated payment/invoice records (Prompt 1 requirement)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS payment_transactions (
            id TEXT PRIMARY KEY,
            idempotency_key TEXT UNIQUE NOT NULL,
            customer_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            amount_paise INTEGER NOT NULL CHECK(amount_paise > 0),
            status TEXT NOT NULL DEFAULT 'PENDING'
                CHECK(status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'REFUNDED')),
            invoice_ref TEXT NOT NULL,
            type TEXT NOT NULL DEFAULT 'CHARGE' CHECK(type IN ('CHARGE', 'REFUND')),
            original_payment_id TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            FOREIGN KEY (order_id) REFERENCES orders(id)
        )
    """)
    await db.execute("CREATE INDEX IF NOT EXISTS idx_payment_customer ON payment_transactions(customer_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_payment_order ON payment_transactions(order_id)")

    # 6. Monitored Assets (19 groups) & Health
    await db.execute("""
        CREATE TABLE IF NOT EXISTS machine_assets (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            asset_type TEXT NOT NULL,
            line_number INTEGER,
            position_index INTEGER,
            is_motorized INTEGER NOT NULL DEFAULT 1,
            health_score REAL NOT NULL DEFAULT 100.0,
            temperature_c REAL NOT NULL DEFAULT 25.0,
            vibration_mms REAL NOT NULL DEFAULT 0.0,
            current_amps REAL NOT NULL DEFAULT 0.0,
            is_operational INTEGER NOT NULL DEFAULT 1,
            last_updated INTEGER NOT NULL
        )
    """)

    # sensor_samples: all three measurement columns are NULLABLE.
    # A NULL value means "sensor not applicable" or "not yet sampled".
    # A measured zero is stored as 0.0 (not NULL).
    # This prevents fabricating inapplicable sensor readings.
    await db.execute("""
        CREATE TABLE IF NOT EXISTS sensor_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id TEXT NOT NULL,
            timestamp_ms INTEGER NOT NULL,
            provenance TEXT NOT NULL DEFAULT 'observed',
            temperature_c REAL,
            vibration_mms REAL,
            current_amps REAL,
            speed_mps REAL,
            level_units INTEGER,
            optical_count INTEGER,
            jam_detected INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (asset_id) REFERENCES machine_assets(id)
        )
    """)
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_sensor_samples_asset_time ON sensor_samples(asset_id, timestamp_ms)"
    )

    # 7. Box Fleet (6 boxes, capacity 80) — MUST be created BEFORE any ALTER attempts
    await db.execute("""
        CREATE TABLE IF NOT EXISTS boxes (
            id TEXT PRIMARY KEY,
            state TEXT NOT NULL DEFAULT 'STORAGE',
            order_id TEXT,
            batch_id TEXT,
            line INTEGER,
            path_position TEXT,
            fill_count INTEGER NOT NULL DEFAULT 0,
            capacity INTEGER NOT NULL DEFAULT 80,
            x REAL NOT NULL DEFAULT 0.0,
            y REAL NOT NULL DEFAULT 0.0,
            z REAL NOT NULL DEFAULT 0.0,
            rotation_deg REAL NOT NULL DEFAULT 0.0,
            current_node TEXT NOT NULL DEFAULT 'NODE_STORAGE',
            target_node TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    # Seed 6 boxes if not present. Do not overwrite existing coordinates/state.
    for i in range(1, 7):
        box_id = f"BOX-0{i}"
        await db.execute("""
            INSERT OR IGNORE INTO boxes (id, state, x, y, z, rotation_deg, current_node,
                fill_count, capacity, created_at, updated_at)
            VALUES (?, 'STORAGE', 0.0, 0.0, 0.0, 0.0, 'NODE_STORAGE', 0, 80, ?, ?)
        """, (box_id, now_ms, now_ms))

    # 8. Candidate Plans, Scores & Decisions (for 3 AI agents)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS candidate_plans (
            plan_id TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL,
            agent_type TEXT NOT NULL,
            plan_signature TEXT NOT NULL,
            plan_json TEXT NOT NULL,
            predicted_makespan_s REAL NOT NULL,
            health_impact_score REAL NOT NULL,
            performance_score REAL NOT NULL,
            final_score REAL NOT NULL,
            is_safe INTEGER NOT NULL DEFAULT 1,
            is_blocked INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            FOREIGN KEY (batch_id) REFERENCES order_batches(id)
        )
    """)
    await db.execute("CREATE INDEX IF NOT EXISTS idx_candidate_plans_sig ON candidate_plans(plan_signature)")

    # plan_blocks: permanent blocking.
    # unblocked_at and unblocked_by exist for audit purposes only.
    # Ordinary application code MUST NOT set them without admin authorization.
    await db.execute("""
        CREATE TABLE IF NOT EXISTS plan_blocks (
            plan_signature TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            original_plan_id TEXT NOT NULL,
            blocked_at INTEGER NOT NULL,
            unblocked_at INTEGER,
            unblocked_by TEXT
        )
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS plan_decisions (
            decision_id TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL,
            winning_plan_id TEXT NOT NULL,
            winning_agent TEXT NOT NULL,
            rule_plan_score REAL NOT NULL,
            rl_plan_score REAL NOT NULL,
            reason TEXT NOT NULL,
            decided_at INTEGER NOT NULL,
            FOREIGN KEY (batch_id) REFERENCES order_batches(id),
            FOREIGN KEY (winning_plan_id) REFERENCES candidate_plans(plan_id)
        )
    """)

    # 9. Alarms & Protective Actions
    await db.execute("""
        CREATE TABLE IF NOT EXISTS alarms (
            id TEXT PRIMARY KEY,
            asset_id TEXT NOT NULL,
            severity TEXT NOT NULL CHECK(severity IN ('INFO','WARNING','ERROR','CRITICAL')),
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            beep_audio_required INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            triggered_at INTEGER NOT NULL,
            acknowledged_at INTEGER,
            resolved_at INTEGER,
            FOREIGN KEY (asset_id) REFERENCES machine_assets(id)
        )
    """)

    # 10. Durable Outbox — MUST be created BEFORE any ALTER attempts
    await db.execute("""
        CREATE TABLE IF NOT EXISTS outbox (
            id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL,
            aggregate_id TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'PENDING'
                CHECK(state IN ('PENDING', 'COMMITTED', 'DEAD_LETTER')),
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            next_attempt_at INTEGER NOT NULL DEFAULT 0,
            leased_until INTEGER,
            lease_holder TEXT,
            last_error TEXT,
            created_at INTEGER NOT NULL,
            processed_at INTEGER
        )
    """)
    await db.execute("CREATE INDEX IF NOT EXISTS idx_outbox_state ON outbox(state, next_attempt_at)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_outbox_aggregate ON outbox(aggregate_id)")

    # 11. Preserve legacy tables
    await db.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            version INTEGER NOT NULL DEFAULT 1,
            state TEXT NOT NULL DEFAULT 'PENDING',
            config_snapshot TEXT NOT NULL,
            started_at INTEGER,
            ended_at INTEGER,
            created_at INTEGER NOT NULL
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS local_orders (
            id TEXT PRIMARY KEY,
            idempotency_key TEXT UNIQUE NOT NULL,
            customer_id TEXT NOT NULL,
            firebase_uid TEXT NOT NULL,
            order_type TEXT NOT NULL CHECK(order_type IN ('standard','rush')),
            state TEXT NOT NULL DEFAULT 'PENDING',
            items_json TEXT NOT NULL,
            total_paise INTEGER NOT NULL,
            deadline_us INTEGER,
            policy_version TEXT,
            session_id TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS balls (
            id TEXT PRIMARY KEY,
            product TEXT NOT NULL CHECK(product IN ('P1','P2','P3','P4')),
            source_receipt TEXT NOT NULL,
            original_hopper TEXT NOT NULL,
            current_location TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'AVAILABLE',
            reservation_id TEXT,
            batch_id TEXT,
            order_id TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS hoppers (
            id TEXT PRIMARY KEY,
            line INTEGER NOT NULL CHECK(line IN (1,2,3)),
            position INTEGER NOT NULL CHECK(position IN (1,2,3,4)),
            product TEXT NOT NULL CHECK(product IN ('P1','P2','P3','P4')),
            capacity INTEGER NOT NULL DEFAULT 294,
            cad_component_id TEXT,
            created_at INTEGER NOT NULL
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS reservations (
            id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            level TEXT NOT NULL CHECK(level IN ('product','exact')),
            product TEXT NOT NULL,
            hopper_id TEXT,
            quantity INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'ACTIVE',
            expires_at INTEGER,
            created_at INTEGER NOT NULL
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS production_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tick_us INTEGER NOT NULL,
            priority INTEGER NOT NULL,
            sequence_num INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            entity_id TEXT,
            payload_json TEXT,
            created_at INTEGER NOT NULL
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS machines (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            line INTEGER,
            position INTEGER,
            state TEXT NOT NULL DEFAULT 'IDLE',
            cad_component_id TEXT,
            config_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS receipts (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            hopper_id TEXT,
            product TEXT,
            quantity INTEGER NOT NULL,
            notes TEXT,
            created_at INTEGER NOT NULL,
            created_by TEXT
        )
    """)

    # 12. Seed the 19 Monitored Asset Groups
    await _seed_19_asset_groups(db, now_ms)


# ---------------------------------------------------------------------------
# Migration v2: Add viewer to app_users role constraint + fix sensor NULLs
# ---------------------------------------------------------------------------

async def _migration_v2_add_viewer_role_and_sensor_nullability(db: aiosqlite.Connection) -> None:
    """
    - Rename app_users to add viewer role (SQLite requires recreate for CHECK).
    - Rename sensor_samples to allow NULL measurements.
    - Migrate existing rows.
    """
    # --- app_users: add viewer to CHECK constraint ---
    cursor = await db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='app_users'")
    row = await cursor.fetchone()
    existing_ddl = row[0] if row else ""

    if "'viewer'" not in existing_ddl:
        logger.info("Migrating app_users to add viewer role...")
        # Temporarily disable foreign keys for the rename dance
        await db.execute("PRAGMA foreign_keys=OFF")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS app_users_new (
                uid TEXT PRIMARY KEY,
                email TEXT,
                role TEXT NOT NULL CHECK(role IN ('admin', 'operator', 'evaluator', 'viewer', 'customer')),
                created_at INTEGER NOT NULL
            )
        """)
        await db.execute("""
            INSERT OR IGNORE INTO app_users_new (uid, email, role, created_at)
            SELECT uid, email, role, created_at FROM app_users
        """)
        await db.execute("DROP TABLE app_users")
        await db.execute("ALTER TABLE app_users_new RENAME TO app_users")
        await db.execute("PRAGMA foreign_keys=ON")

    # --- sensor_samples: make measurement columns nullable ---
    cursor = await db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='sensor_samples'")
    row = await cursor.fetchone()
    if row:
        existing_ddl = row[0]
        # If temperature_c, vibration_mms, current_amps are NOT NULL, recreate
        if "temperature_c REAL NOT NULL" in existing_ddl:
            logger.info("Migrating sensor_samples to allow NULL measurements...")
            await db.execute("PRAGMA foreign_keys=OFF")
            await db.execute("""
                CREATE TABLE IF NOT EXISTS sensor_samples_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asset_id TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    provenance TEXT NOT NULL DEFAULT 'observed',
                    temperature_c REAL,
                    vibration_mms REAL,
                    current_amps REAL,
                    speed_mps REAL,
                    level_units INTEGER,
                    optical_count INTEGER,
                    jam_detected INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (asset_id) REFERENCES machine_assets(id)
                )
            """)
            await db.execute("""
                INSERT OR IGNORE INTO sensor_samples_new
                    (id, asset_id, timestamp_ms, provenance, temperature_c, vibration_mms,
                     current_amps, speed_mps, level_units, optical_count, jam_detected)
                SELECT id, asset_id, timestamp_ms, provenance, temperature_c, vibration_mms,
                       current_amps, speed_mps, level_units, optical_count, jam_detected
                FROM sensor_samples
            """)
            await db.execute("DROP TABLE sensor_samples")
            await db.execute("ALTER TABLE sensor_samples_new RENAME TO sensor_samples")
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_sensor_samples_asset_time ON sensor_samples(asset_id, timestamp_ms)"
            )
            await db.execute("PRAGMA foreign_keys=ON")

    # --- boxes: ensure capacity=80 for all 6 boxes ---
    await db.execute("UPDATE boxes SET capacity = 80 WHERE id LIKE 'BOX-0%' AND capacity != 80")

    # --- Migrate old outbox schema (pre-retry fields) ---
    cursor = await db.execute("PRAGMA table_info(outbox)")
    outbox_cols = {row[1] for row in await cursor.fetchall()}

    if "aggregate_id" not in outbox_cols:
        await db.execute("ALTER TABLE outbox ADD COLUMN aggregate_id TEXT NOT NULL DEFAULT ''")
    if "last_error" not in outbox_cols and "error_msg" in outbox_cols:
        # Rename error_msg -> last_error (SQLite 3.25+: ALTER TABLE RENAME COLUMN)
        try:
            await db.execute("ALTER TABLE outbox RENAME COLUMN error_msg TO last_error")
        except Exception:
            # Older SQLite: add new column, copy data
            await db.execute("ALTER TABLE outbox ADD COLUMN last_error TEXT")
            await db.execute("UPDATE outbox SET last_error = error_msg")
    elif "last_error" not in outbox_cols:
        await db.execute("ALTER TABLE outbox ADD COLUMN last_error TEXT")

    # --- Add payment_transactions if missing ---
    cursor = await db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='payment_transactions'"
    )
    if not await cursor.fetchone():
        import time
        await db.execute("""
            CREATE TABLE payment_transactions (
                id TEXT PRIMARY KEY,
                idempotency_key TEXT UNIQUE NOT NULL,
                customer_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                amount_paise INTEGER NOT NULL CHECK(amount_paise > 0),
                status TEXT NOT NULL DEFAULT 'PENDING'
                    CHECK(status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'REFUNDED')),
                invoice_ref TEXT NOT NULL,
                type TEXT NOT NULL DEFAULT 'CHARGE' CHECK(type IN ('CHARGE', 'REFUND')),
                original_payment_id TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                FOREIGN KEY (order_id) REFERENCES orders(id)
            )
        """)
        await db.execute("CREATE INDEX IF NOT EXISTS idx_payment_customer ON payment_transactions(customer_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_payment_order ON payment_transactions(order_id)")


# ---------------------------------------------------------------------------
# Migration v3: Full outbox retry/backoff/lease fields
# ---------------------------------------------------------------------------

async def _migration_v3_outbox_retry_fields(db: aiosqlite.Connection) -> None:
    """Add retry scheduling and lease fields to outbox if not already present."""
    cursor = await db.execute("PRAGMA table_info(outbox)")
    outbox_cols = {row[1] for row in await cursor.fetchall()}

    new_cols = {
        "max_attempts": "INTEGER NOT NULL DEFAULT 5",
        "next_attempt_at": "INTEGER NOT NULL DEFAULT 0",
        "leased_until": "INTEGER",
        "lease_holder": "TEXT",
    }
    for col_name, col_def in new_cols.items():
        if col_name not in outbox_cols:
            await db.execute(f"ALTER TABLE outbox ADD COLUMN {col_name} {col_def}")

    # Normalize state CHECK — rebuild outbox to tighten constraint if needed
    cursor = await db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='outbox'")
    row = await cursor.fetchone()
    if row and "DEAD_LETTER" not in row[0]:
        logger.info("Rebuilding outbox to add DEAD_LETTER state...")
        cursor = await db.execute("PRAGMA table_info(outbox)")
        existing_cols = {r[1] for r in await cursor.fetchall()}
        err_expr = "last_error" if "last_error" in existing_cols else ("error_msg" if "error_msg" in existing_cols else "NULL")
        max_att_expr = "max_attempts" if "max_attempts" in existing_cols else "5"
        next_att_expr = "next_attempt_at" if "next_attempt_at" in existing_cols else "0"
        leased_expr = "leased_until" if "leased_until" in existing_cols else "NULL"
        holder_expr = "lease_holder" if "lease_holder" in existing_cols else "NULL"
        processed_expr = "processed_at" if "processed_at" in existing_cols else "NULL"

        await db.execute("PRAGMA foreign_keys=OFF")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS outbox_new (
                id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                aggregate_id TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'PENDING'
                    CHECK(state IN ('PENDING', 'COMMITTED', 'DEAD_LETTER')),
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 5,
                next_attempt_at INTEGER NOT NULL DEFAULT 0,
                leased_until INTEGER,
                lease_holder TEXT,
                last_error TEXT,
                created_at INTEGER NOT NULL,
                processed_at INTEGER
            )
        """)
        await db.execute(f"""
            INSERT OR IGNORE INTO outbox_new
                (id, event_type, aggregate_id, payload_json, state, attempts,
                 max_attempts, next_attempt_at, leased_until, lease_holder,
                 last_error, created_at, processed_at)
            SELECT
                id,
                event_type,
                COALESCE(aggregate_id, ''),
                payload_json,
                CASE WHEN state = 'COMMITTED' THEN 'COMMITTED'
                     WHEN state = 'DEAD_LETTER' THEN 'DEAD_LETTER'
                     ELSE 'PENDING' END,
                attempts,
                {max_att_expr},
                {next_att_expr},
                {leased_expr},
                {holder_expr},
                {err_expr},
                created_at,
                {processed_expr}
            FROM outbox
        """)
        await db.execute("DROP TABLE outbox")
        await db.execute("ALTER TABLE outbox_new RENAME TO outbox")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_outbox_state ON outbox(state, next_attempt_at)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_outbox_aggregate ON outbox(aggregate_id)")
        await db.execute("PRAGMA foreign_keys=ON")

    # Composite idempotency index on orders (customer-scoped)
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_orders_ikey_customer ON orders(idempotency_key, customer_id)"
    )


# ---------------------------------------------------------------------------
# Migration v4: Durable delivery records & persistent simulation checkpoints
# ---------------------------------------------------------------------------

async def _migration_v4_delivery_and_checkpoints(db: aiosqlite.Connection) -> None:
    """Add delivery_records and simulation_checkpoints tables additively."""
    await db.execute("""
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
    await db.execute("CREATE INDEX IF NOT EXISTS idx_delivery_order ON delivery_records(order_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_delivery_customer ON delivery_records(customer_id)")

    await db.execute("""
        CREATE TABLE IF NOT EXISTS simulation_checkpoints (
            checkpoint_id TEXT PRIMARY KEY,
            version INTEGER NOT NULL DEFAULT 1,
            sim_tick_us INTEGER NOT NULL,
            event_sequence INTEGER NOT NULL,
            checkpoint_json TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
    """)


async def _migration_v5_canonical_19_assets_health_alarms_scenarios(db: aiosqlite.Connection) -> None:
    """Normalize the 19 monitored asset group IDs, add health/alarm/protection/scenario tables."""
    import time
    from ..assets.registry import list_asset_definitions

    now_ms = int(time.time() * 1000)

    legacy_to_canonical = {}
    for line in (1, 2, 3):
        for pos in (1, 2, 3, 4):
            legacy_to_canonical[f"H{line}_{pos}"] = f"L{line}_P{pos}_FEED"
        legacy_to_canonical[f"PC{line}"] = f"L{line}_PRODUCT_CONVEYOR"
        legacy_to_canonical[f"BR{line}"] = f"L{line}_BOX_BRANCH"
    legacy_to_canonical["MC1"] = "MAIN_BOX_CONVEYOR"

    for defn in list_asset_definitions():
        await db.execute("""
            INSERT OR IGNORE INTO machine_assets
                (id, name, asset_type, line_number, position_index, is_motorized, health_score, last_updated)
            VALUES (?, ?, ?, ?, ?, ?, 100.0, ?)
        """, (defn.asset_id, defn.name, defn.asset_type, defn.line_number, defn.position_index, 1 if defn.is_motorized else 0, now_ms))

    for old_id, new_id in legacy_to_canonical.items():
        cur = await db.execute(
            "SELECT health_score, temperature_c, vibration_mms, current_amps, is_operational, last_updated FROM machine_assets WHERE id = ?",
            (old_id,),
        )
        old_row = await cur.fetchone()
        if old_row:
            await db.execute("""
                UPDATE machine_assets
                SET health_score = ?, temperature_c = ?, vibration_mms = ?, current_amps = ?, is_operational = ?, last_updated = ?
                WHERE id = ?
            """, (*old_row, new_id))
            await db.execute("UPDATE sensor_samples SET asset_id = ? WHERE asset_id = ?", (new_id, old_id))
            await db.execute("UPDATE alarms SET asset_id = ? WHERE asset_id = ?", (new_id, old_id))
            await db.execute("DELETE FROM machine_assets WHERE id = ?", (old_id,))

    cur = await db.execute("PRAGMA table_info(alarms)")
    alarm_cols = {r[1] for r in await cur.fetchall()}
    for col, ddl in {
        "alarm_type": "TEXT NOT NULL DEFAULT 'DISPENSER_FAULT'",
        "state": "TEXT NOT NULL DEFAULT 'ACTIVE'",
        "beeps": "INTEGER NOT NULL DEFAULT 0",
        "dedup_key": "TEXT",
        "diagnosis": "TEXT",
        "action_taken": "TEXT",
    }.items():
        if col not in alarm_cols:
            await db.execute(f"ALTER TABLE alarms ADD COLUMN {col} {ddl}")

    await db.execute("""
        CREATE TABLE IF NOT EXISTS telemetry_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recorded_at REAL NOT NULL,
            signal TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            value REAL,
            unit TEXT NOT NULL DEFAULT ''
        )
    """)
    cur_th = await db.execute("PRAGMA table_info(telemetry_history)")
    th_cols = {r[1] for r in await cur_th.fetchall()}
    for col, ddl in {
        "asset_id": "TEXT",
        "quality": "TEXT NOT NULL DEFAULT 'FRESH'",
        "provenance": "TEXT NOT NULL DEFAULT 'observed'",
        "model_version": "TEXT NOT NULL DEFAULT 'health-model-v1.0.0'",
    }.items():
        if col not in th_cols:
            await db.execute(f"ALTER TABLE telemetry_history ADD COLUMN {col} {ddl}")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_th_asset_signal_time ON telemetry_history(asset_id, signal, recorded_at)"
    )

    await db.execute("""
        CREATE TABLE IF NOT EXISTS protective_actions (
            action_id TEXT PRIMARY KEY,
            asset_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            reason TEXT NOT NULL,
            diagnosis TEXT,
            recommended_recovery TEXT,
            escalated_zone TEXT,
            actor_id TEXT,
            actor_role TEXT,
            status TEXT NOT NULL DEFAULT 'PENDING_APPROVAL',
            created_at INTEGER NOT NULL,
            resolved_at INTEGER
        )
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS scenario_audit_log (
            audit_id TEXT PRIMARY KEY,
            scenario_id TEXT NOT NULL,
            target_asset_id TEXT,
            phase TEXT NOT NULL,
            severity TEXT NOT NULL,
            details_json TEXT NOT NULL,
            actor_id TEXT,
            actor_role TEXT,
            created_at INTEGER NOT NULL
        )
    """)


async def _migration_v6_agent_competition_error_log_rl_experience(db: aiosqlite.Connection) -> None:
    """Add additive Part 4 tables/columns for 3-agent competition, permanent blocks, and RL experience."""
    # Extend order_batches additively
    cur_ob = await db.execute("PRAGMA table_info(order_batches)")
    ob_cols = {r[1] for r in await cur_ob.fetchall()}
    for col, ddl in {
        "planning_status": "TEXT NOT NULL DEFAULT 'PENDING'",
        "planning_attempts": "INTEGER NOT NULL DEFAULT 0",
        "planning_error": "TEXT",
    }.items():
        if col not in ob_cols:
            await db.execute(f"ALTER TABLE order_batches ADD COLUMN {col} {ddl}")

    # Extend candidate_plans additively
    cur_cp = await db.execute("PRAGMA table_info(candidate_plans)")
    cp_cols = {r[1] for r in await cur_cp.fetchall()}
    for col, ddl in {
        "agent_version": "TEXT NOT NULL DEFAULT ''",
        "baseline_version": "TEXT NOT NULL DEFAULT ''",
        "predicted_completion_pct": "REAL NOT NULL DEFAULT 0.0",
        "predicted_orders_per_s": "REAL NOT NULL DEFAULT 0.0",
        "score_breakdown_json": "TEXT",
        "safety_violations_json": "TEXT",
        "rejection_reason": "TEXT",
    }.items():
        if col not in cp_cols:
            await db.execute(f"ALTER TABLE candidate_plans ADD COLUMN {col} {ddl}")

    # Extend plan_blocks additively (permanent blocks; unblocked_at/by set only by admin)
    cur_pb = await db.execute("PRAGMA table_info(plan_blocks)")
    pb_cols = {r[1] for r in await cur_pb.fetchall()}
    for col, ddl in {
        "batch_id": "TEXT",
        "winning_plan_id": "TEXT",
        "rejection_category": "TEXT NOT NULL DEFAULT 'SCORE_REJECTED'",
        "context_json": "TEXT",
        "constraints_json": "TEXT",
        "rejected_plan_json": "TEXT",
        "winning_plan_json": "TEXT",
        "unblock_reason": "TEXT",
    }.items():
        if col not in pb_cols:
            await db.execute(f"ALTER TABLE plan_blocks ADD COLUMN {col} {ddl}")

    # Extend plan_decisions additively (tracks winner, rejected, baseline, and post-production actuals)
    cur_pd = await db.execute("PRAGMA table_info(plan_decisions)")
    pd_cols = {r[1] for r in await cur_pd.fetchall()}
    for col, ddl in {
        "rejected_plan_id": "TEXT",
        "winning_agent": "TEXT NOT NULL DEFAULT ''",
        "rule_plan_id": "TEXT",
        "rl_plan_id": "TEXT",
        "winning_signature": "TEXT",
        "rejected_signature": "TEXT",
        "baseline_json": "TEXT",
        "tie_broken_by_time": "INTEGER NOT NULL DEFAULT 0",
        "actual_recorded_at": "INTEGER",
        "actual_makespan_s": "REAL",
        "actual_completion_pct": "REAL",
        "actual_orders_per_s": "REAL",
        "actual_health_delta": "REAL",
        "prediction_error_json": "TEXT",
    }.items():
        if col not in pd_cols:
            await db.execute(f"ALTER TABLE plan_decisions ADD COLUMN {col} {ddl}")

    # Genuine RL experience log separating ACTUAL_PRODUCTION vs COUNTERFACTUAL_TWIN
    await db.execute("""
        CREATE TABLE IF NOT EXISTS rl_experience_log (
            exp_id TEXT PRIMARY KEY,
            experience_type TEXT NOT NULL CHECK(experience_type IN ('ACTUAL_PRODUCTION', 'COUNTERFACTUAL_TWIN')),
            batch_id TEXT NOT NULL,
            plan_id TEXT NOT NULL,
            state_vec_json TEXT NOT NULL,
            action_idx INTEGER NOT NULL,
            reward REAL NOT NULL,
            outcome_json TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
    """)
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_rl_exp_type_time ON rl_experience_log(experience_type, created_at)"
    )

    # RL model promotion & rollback registry
    await db.execute("""
        CREATE TABLE IF NOT EXISTS rl_model_registry (
            model_version TEXT PRIMARY KEY,
            checkpoint_path TEXT NOT NULL,
            training_steps INTEGER NOT NULL,
            held_out_mean_reward REAL NOT NULL,
            action_mask_violations INTEGER NOT NULL DEFAULT 0,
            is_promoted INTEGER NOT NULL DEFAULT 0,
            promoted_at INTEGER,
            notes TEXT,
            created_at INTEGER NOT NULL
        )
    """)


async def _migration_v7_customer_portal_estimates_and_notifications(db: aiosqlite.Connection) -> None:
    """Add customer-facing estimate/invoice columns and website notifications ledger."""
    cur = await db.execute("PRAGMA table_info(orders)")
    ord_cols = {row[1] for row in await cur.fetchall()}
    for col, ddl in {
        "estimated_completion_at_ms": "INTEGER",
        "invoice_ref": "TEXT",
    }.items():
        if col not in ord_cols:
            await db.execute(f"ALTER TABLE orders ADD COLUMN {col} {ddl}")

    await db.execute("""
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
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_cust_notif_customer ON customer_notifications(customer_id, created_at)"
    )


# ---------------------------------------------------------------------------
# Asset group seeding
# ---------------------------------------------------------------------------

async def _seed_19_asset_groups(db: aiosqlite.Connection, now_ms: int) -> None:
    """Ensure exactly the 19 authoritative monitored asset groups are present."""
    from ..assets.registry import list_asset_definitions

    for defn in list_asset_definitions():
        await db.execute("""
            INSERT OR IGNORE INTO machine_assets
                (id, name, asset_type, line_number, position_index, is_motorized, health_score, last_updated)
            VALUES (?, ?, ?, ?, ?, ?, 100.0, ?)
        """, (defn.asset_id, defn.name, defn.asset_type, defn.line_number, defn.position_index, 1 if defn.is_motorized else 0, now_ms))


# ---------------------------------------------------------------------------
# Validation helpers used by lifecycle readiness
# ---------------------------------------------------------------------------

async def verify_asset_count(db_path: str | None = None) -> tuple[bool, str]:
    """Verify exactly 19 active asset groups are configured."""
    if db_path is None:
        db_path = get_settings().db_path
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute("SELECT COUNT(*) FROM machine_assets")
        total = (await cursor.fetchone())[0]

        cursor = await db.execute(
            "SELECT COUNT(*) FROM machine_assets WHERE asset_type = 'hopper_chute_dispenser'"
        )
        hoppers = (await cursor.fetchone())[0]

        cursor = await db.execute(
            "SELECT COUNT(*) FROM machine_assets WHERE asset_type = 'production_conveyor'"
        )
        prod_conveyors = (await cursor.fetchone())[0]

        cursor = await db.execute(
            "SELECT COUNT(*) FROM machine_assets WHERE asset_type = 'main_conveyor'"
        )
        main_conveyor = (await cursor.fetchone())[0]

        cursor = await db.execute(
            "SELECT COUNT(*) FROM machine_assets WHERE asset_type = 'transfer_branch'"
        )
        branches = (await cursor.fetchone())[0]

    if total != 19:
        return False, f"Expected 19 asset groups, found {total}"
    if hoppers != 12:
        return False, f"Expected 12 hopper groups, found {hoppers}"
    if prod_conveyors != 3:
        return False, f"Expected 3 production conveyors, found {prod_conveyors}"
    if main_conveyor != 1:
        return False, f"Expected 1 main conveyor, found {main_conveyor}"
    if branches != 3:
        return False, f"Expected 3 transfer branches, found {branches}"
    return True, "19 asset groups verified"


async def verify_six_boxes(db_path: str | None = None) -> tuple[bool, str]:
    """Verify exactly 6 boxes with capacity 80."""
    if db_path is None:
        db_path = get_settings().db_path
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute("SELECT COUNT(*) FROM boxes WHERE capacity = 80")
        count = (await cursor.fetchone())[0]

    if count != 6:
        return False, f"Expected 6 boxes with capacity=80, found {count}"
    return True, "6 boxes (capacity=80) verified"


async def verify_schema_version(db_path: str | None = None) -> tuple[bool, str, int]:
    """Check the current schema version."""
    if db_path is None:
        db_path = get_settings().db_path
    async with aiosqlite.connect(db_path) as db:
        try:
            cursor = await db.execute("SELECT version FROM schema_version WHERE id = 1")
            row = await cursor.fetchone()
            version = row[0] if row else 0
        except Exception:
            version = 0
    ok = version >= CURRENT_SCHEMA_VERSION
    return ok, f"Schema version {version} (required {CURRENT_SCHEMA_VERSION})", version
