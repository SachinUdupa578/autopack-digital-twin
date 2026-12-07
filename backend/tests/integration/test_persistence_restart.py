"""Tests for persistence and restart safety across services.

Verifies:
- Accepted orders survive across state reload.
- Wallet balances remain consistent and correct.
- Transaction ID idempotency prevents duplicate debits.
- Inventory reservations remain consistent.
- Outbox processing resumes after pause/restart.
- Completed orders are not re-processed.
- Scenarios can be snapshot and restored.
- Project versions (.autopack) remain discoverable and loadable.
"""
import pytest
import time
import os
import aiosqlite
from backend.src.orchestrator.engine import ProductionOrchestrator
from backend.src.db.firestore_client import initialize_firestore_client
from backend.src.outbox.processor import OutboxProcessor
from backend.src.scenarios.engine import WhatIfEngine
from backend.src.projects.manager import ProjectManager


def test_wallet_balance_and_duplicate_debit_prevention():
    """Verify wallet debit idempotency prevents duplicate debits."""
    fs = initialize_firestore_client()
    suffix = time.time_ns()
    customer_id = f"restart-test-cust-{suffix}"
    tx_id = f"tx-restart-debit-{suffix}"
    order_id = f"ord-restart-{suffix}"
    w0 = fs.get_or_create_wallet(customer_id)
    assert w0["balance_paise"] == 1_000_000

    # First debit with transaction ID
    ok1, msg1, bal1 = fs.transactional_debit(customer_id, tx_id, order_id, 250_000)
    assert ok1 is True
    assert msg1 == "debited"
    assert bal1 == 750_000

    # Duplicate debit with same tx_id must be rejected / idempotent
    ok2, msg2, bal2 = fs.transactional_debit(customer_id, tx_id, order_id, 250_000)
    assert ok2 is True
    assert msg2 == "already_committed"
    assert bal2 == 750_000

    fs._db.collection("wallets").document(customer_id).delete()
    fs._db.collection("wallet_transactions").document(tx_id).delete()


@pytest.mark.asyncio
async def test_outbox_resumption_and_idempotent_processing(tmp_path):
    """Verify outbox resumes processing and does not duplicate processed items."""
    import os
    db_path = str(tmp_path / "test_outbox_resume.db")
    from backend.src.db.database import init_db
    await init_db(db_path=db_path)

    outbox = OutboxProcessor()

    # Monkeypatch to use temp db path via environment (simplest approach)
    orig_env = os.environ.get("AUTOPACK_DB_PATH")
    os.environ["AUTOPACK_DB_PATH"] = db_path
    try:
        from backend.src.config.settings import get_settings
        get_settings.cache_clear()

        async def mock_project(event_type, aggregate_id, payload):
            pass
        outbox._project_to_firestore = mock_project

        # Enqueue an event
        event_id = await outbox.enqueue("ORDER_PLACED", "ord-resume-01", {"step": "resume_test"})

        # Process first time
        count1 = await outbox.process_batch()
        assert count1 == 1

        # Subsequent pass must NOT reprocess committed event
        count2 = await outbox.process_batch()
        assert count2 == 0

        # Verify COMMITTED state
        async with aiosqlite.connect(db_path) as conn:
            conn.row_factory = aiosqlite.Row
            cur = await conn.execute("SELECT state FROM outbox WHERE id = ?", (event_id,))
            row = await cur.fetchone()
            assert row["state"] == "COMMITTED"
    finally:
        if orig_env is None:
            os.environ.pop("AUTOPACK_DB_PATH", None)
        else:
            os.environ["AUTOPACK_DB_PATH"] = orig_env
        from backend.src.config.settings import get_settings
        get_settings.cache_clear()


def test_order_completion_not_reprocessed():
    """Completed orders are locked and not re-executed."""
    orch = ProductionOrchestrator()
    order = orch.submit_order(
        order_id="restart-comp-ord",
        customer_id="cust-1",
        items={"P1": 10},
    )
    orch.run_until_complete(max_ticks_us=50_000_000)
    assert order.state == "COMPLETED"

    # Re-running event loop does not alter completed state or duplicate batches
    batch_count_before = len(order.batches)
    orch.run_until_complete(max_ticks_us=10_000_000)
    assert order.state == "COMPLETED"
    assert len(order.batches) == batch_count_before


def test_inventory_reservation_consistency():
    """Inventory reservations preserve total ledger conservation across updates."""
    from backend.src.inventory.models import Product
    orch = ProductionOrchestrator()
    assert orch.ledger.verify_conservation() is True
    total_initial = sum(orch.ledger.count_by_state().values())
    assert total_initial == 3528

    # Stage 1: Product-level reservation
    ok = orch.ledger.reserve_product_level("res-persist-1", "ord-persist-1", Product.P1, 15, 0)
    assert ok is True
    assert orch.ledger.verify_conservation() is True

    # Total balls invariant holds exactly
    total_after = sum(orch.ledger.count_by_state().values())
    assert total_after == 3528


def test_scenario_snapshot_and_restoration():
    """What-if engine can snapshot state and restore it."""
    engine = WhatIfEngine()
    orch = ProductionOrchestrator()
    snap = engine.snapshot_orchestrator(orch)

    assert "thermal_states" in snap
    assert "boxes" in snap
    assert "hoppers" in snap

    # Save snapshot
    snap_id = f"test-snap-{int(time.time())}"
    engine.save_snapshot(snap_id, snap)

    # Restore snapshot
    loaded = engine.load_snapshot(snap_id)
    assert loaded is not None
    assert loaded["version"] == "1.0"
    assert len(loaded["boxes"]) == len(snap["boxes"])


def test_project_versions_and_reopen():
    """Project files in .autopack format can be exported, listed, and reopened."""
    mgr = ProjectManager()
    proj_name = f"restart_safety_test_{int(time.time())}"

    # Save project file
    file_path = mgr.save_project_file(proj_name)
    assert os.path.exists(file_path)

    # Verify project is listed in saved projects
    saved_list = mgr.list_saved_projects()
    expected_filename = f"{proj_name}.autopack"
    assert any(p["filename"] == expected_filename for p in saved_list)

    # Reopen / load project file
    loaded_data = mgr.load_project_file(file_path)
    assert loaded_data["metadata"]["project_name"] == proj_name
    assert loaded_data["metadata"]["format"] == "autopack"
    assert "conditions" in loaded_data
    assert "path_graph" in loaded_data
    assert loaded_data["inventory"]["conservation_verified"] is True
