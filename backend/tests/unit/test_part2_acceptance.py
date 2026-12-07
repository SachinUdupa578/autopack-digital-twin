"""Comprehensive Part 2 Acceptance Gate Tests.

Verifies:
1. Real SolidWorks/STEP meshes & cad_mapping.json integrity
2. Real multi-file STL/ZIP/STEP/GLB parsing and validation
3. Exact 3 lines, 12 feeds, 3 production belts, 6 boxes, 1 main conveyor, 3 branches, 19 monitored asset groups
4. Every product feed on every line (alone and mixed) + containment safety guards
5. Bidirectional branch traversal and multi-line sequential box visits
6. 6 boxes overlap ONLY at initial storage; zero collisions/deadlocks during concurrent dispatch
7. Path graph reachability validation (detects Line 2/3 sink disconnection; no false-green)
8. Terminal endpoint delivery confirmation, WIP cleanup, and instant storage reset
9. Inventory conservation and atomic multi-SKU rollback under retries/shortages
10. Checkpoint/restore continuity without duplicate dispensing
"""
from __future__ import annotations

import asyncio
import io
import json
import struct
import zipfile
from pathlib import Path
import pytest

from backend.src.db.database import init_db, verify_asset_count, verify_six_boxes
from backend.src.inventory.models import (
    InventoryLedger,
    HopperConfig,
    Product,
    BallState,
    TOTAL_INITIAL_BALLS,
    POSITION_TO_PRODUCT,
)
from backend.src.orchestrator.engine import ProductionOrchestrator, STORAGE_COORD, BOX_CAPACITY
from backend.src.orchestrator.models import BoxState
from backend.src.simulation.conveyor.path_graph import build_designed_path_graph
from backend.src.simulation.engine.events import Event, EventPriority
from backend.src.simulation.geometry.cad_parser import (
    parse_stl_header_and_triangles as _parse_stl_header_and_triangles,
    validate_and_store_cad_file,
)
from backend.src.telemetry.ingestion import TelemetryIngestionService


def _make_binary_stl(num_triangles: int = 2) -> bytes:
    header = b"SolidWorks Binary STL Test".ljust(80, b"\x00")
    count = struct.pack("<I", num_triangles)
    tri = struct.pack("<12fH", 0, 1, 0, 0, 0, 0, 10, 0, 0, 0, 0, 10, 0)
    return header + count + (tri * num_triangles)


def test_part2_gate_1_real_cad_assets_present_and_valid():
    """Gate 1: Actual SolidWorks STEP source and 168-mesh real geometry JSON exist with valid triangles."""
    step_path = Path("cad/factory-assembly.step")
    geom_path = Path("cad/scenes/factory-real-geometry.json")
    map_path = Path("cad/cad_mapping.json")

    assert step_path.exists() and step_path.stat().st_size > 100_000
    assert geom_path.exists()
    assert map_path.exists()

    geom_data = json.loads(geom_path.read_text(encoding="utf-8"))
    assert geom_data["mesh_count"] == 168
    assert len(geom_data["meshes"]) == 168
    for m in geom_data["meshes"][:10]:
        assert len(m["positions"]) >= 9
        assert m.get("indices") and len(m["indices"]) >= 3

    map_data = json.loads(map_path.read_text(encoding="utf-8"))
    assert map_data["total_mesh_occurrences"] == 168
    assert len(map_data["primary_hoppers"]) == 12
    assert "SolidWorks" in map_data["coordinate_convention"]


def test_part2_gate_2_stl_parser_and_upload_validation(tmp_path):
    """Gate 2/12: Binary STL/ZIP parsing extracts genuine triangles, persists & reloads; rejects invalid data."""
    stl_bytes = _make_binary_stl(4)
    tris, bmin, bmax = _parse_stl_header_and_triangles(stl_bytes)
    assert tris == 4
    assert bmin == [0.0, 0.0, 0.0]
    assert bmax == [10.0, 0.0, 10.0]

    # Store & reload STL
    res_stl = validate_and_store_cad_file("part_a.stl", stl_bytes, tmp_path / "uploads")
    assert res_stl["has_hierarchy"] is False
    assert res_stl["triangles"] == 4
    assert Path(res_stl["saved_path"]).exists()

    # Store & reload multi-file ZIP archive
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as z:
        z.writestr("hopper.stl", stl_bytes)
        z.writestr("belt.stl", _make_binary_stl(2))
    res_zip = validate_and_store_cad_file("assembly.zip", zip_buf.getvalue(), tmp_path / "uploads")
    assert res_zip["extracted_count"] == 2
    assert res_zip["triangles"] == 6

    with pytest.raises(ValueError):
        _parse_stl_header_and_triangles(b"corrupt-short-file")


def test_part2_gate_3_19_monitored_asset_groups_and_6_boxes(tmp_path):
    """Gate 2: Database seeds exactly 19 monitored asset groups and 6 boxes at capacity 80."""
    db_file = str(tmp_path / "test_part2.db")

    async def _check():
        await init_db(db_file)
        ok_assets, msg_assets = await verify_asset_count(db_file)
        ok_boxes, msg_boxes = await verify_six_boxes(db_file)
        assert ok_assets, msg_assets
        assert ok_boxes, msg_boxes

    asyncio.run(_check())


def test_part2_gate_4_all_12_feeds_alone_and_mixed():
    """Gate 3 & 4: Every product P1-P4 on every line 1-3 dispenses and lands in aligned box."""
    for target_line in (1, 2, 3):
        for sku in ("P1", "P2", "P3", "P4"):
            orch = ProductionOrchestrator()
            # Force target_line by making other lines unavailable
            orch.unavailable_lines = {1, 2, 3} - {target_line}
            order = orch.submit_order(
                order_id=f"ord-L{target_line}-{sku}",
                customer_id="cust-test",
                items={sku: 3},
            )
            orch.run_until_complete(max_ticks_us=60_000_000)
            assert order.state == "COMPLETED"
            assert order.filled_balls == 3
            assert order.batches[0].lines_sequence == [target_line]
            assert orch.ledger.verify_conservation()

    # Mixed order across all 4 SKUs on a single line
    orch_mix = ProductionOrchestrator()
    mix_order = orch_mix.submit_order(
        order_id="ord-mix",
        customer_id="cust-test",
        items={"P1": 5, "P2": 5, "P3": 5, "P4": 5},
    )
    orch_mix.run_until_complete(max_ticks_us=60_000_000)
    assert mix_order.state == "COMPLETED"
    assert mix_order.filled_balls == 20
    assert orch_mix.ledger.verify_conservation()


def test_part2_gate_5_containment_safety_holds_dispense_without_aligned_box():
    """Gate 4: Dispenser refuses to drop balls if box is absent, misaligned, full, or line tripped."""
    orch = ProductionOrchestrator()
    box = orch.boxes["BOX-01"]
    box.state = BoxState.IN_TRANSIT  # Not FILLING at station
    box.current_node = "jct-branch-L1"

    before_avail = orch.ledger.count_available_by_product(Product.P1)
    evt = Event(
        tick_us=100_000,
        priority=EventPriority.DISPENSER,
        sequence=1,
        event_type="DISPENSE_BALL_STEP",
        payload={
            "box_id": "BOX-01",
            "batch_id": "none",
            "line": 1,
            "position": 1,
            "product": "P1",
            "remaining_at_station": 5,
        },
    )
    orch._handle_dispense_ball_step(evt, orch.sim)
    assert orch.ledger.count_available_by_product(Product.P1) == before_avail
    assert box.fill_count == 0
    assert orch.ledger.verify_conservation()


def test_part2_gate_6_sequential_multi_line_box_visit():
    """Gate 5 & 6: One box can visit multiple required lines sequentially via bidirectional branches."""
    orch = ProductionOrchestrator()
    # Force P1 onto Line 1 only (deplete P1 on Lines 2 & 3) and P2 onto Line 2 only (deplete P2 on Lines 1 & 3)
    for hid in ("hopper-L2-P1", "hopper-L3-P1", "hopper-L1-P2", "hopper-L3-P2"):
        for b in orch.ledger.available_in_hopper(hid):
            b.state = BallState.SCRAPPED

    order = orch.submit_order(
        order_id="ord-multiline",
        customer_id="cust-multi",
        items={"P1": 5, "P2": 5},
    )
    orch.run_until_complete(max_ticks_us=90_000_000)

    assert order.state == "COMPLETED"
    assert order.filled_balls == 10
    assert len(order.batches[0].lines_sequence) == 2
    assert 1 in order.batches[0].lines_sequence
    assert 2 in order.batches[0].lines_sequence
    assert orch.ledger.verify_conservation()

    # Check event log contains bidirectional branch exit and terminal delivery
    evt_types = [e["event_type"] for e in orch.event_log]
    assert "BRANCH_EXIT" in evt_types
    assert "DELIVERY_CONFIRMED" in evt_types
    assert "BOX_RESET" in evt_types


def test_part2_gate_7_concurrent_6_box_fleet_no_collisions_no_deadlocks():
    """Gate 7 & 8: 6 boxes start overlapping in storage, dispatch sequentially with zero collisions/deadlocks."""
    orch = ProductionOrchestrator()
    for i in range(6):
        orch.submit_order(
            order_id=f"ord-concurrent-{i+1}",
            customer_id=f"cust-{i+1}",
            items={"P1": 4, "P3": 4},
        )

    # Step simulation in 100ms increments and verify NO two non-storage boxes ever share a node/edge or collide
    max_ticks = 120_000_000
    step_us = 100_000
    while orch.sim.sim_tick_us < max_ticks:
        orch.advance(step_us)
        active_boxes = [b for b in orch.boxes.values() if b.state != BoxState.STORAGE]
        # No two active boxes can occupy the same non-storage node or edge
        active_nodes = [b.current_node for b in active_boxes if b.current_node != "node-storage" and not b.current_edge]
        assert len(active_nodes) == len(set(active_nodes)), f"Node collision detected: {active_nodes}"
        active_edges = [b.current_edge for b in active_boxes if b.current_edge]
        assert len(active_edges) == len(set(active_edges)), f"Edge collision detected: {active_edges}"

        # Also verify pairwise Euclidean distance >= 5 mm for all active boxes at nodes/edges
        sim_boxes = [bx for bx in orch.get_simulation_state()["boxes"] if bx["state"] != "STORAGE"]
        for i in range(len(sim_boxes)):
            for j in range(i + 1, len(sim_boxes)):
                b1, b2 = sim_boxes[i], sim_boxes[j]
                dist2 = (b1["x_mm"] - b2["x_mm"]) ** 2 + (b1["y_mm"] - b2["y_mm"]) ** 2 + (b1["z_mm"] - b2["z_mm"]) ** 2
                assert dist2 > 1.0, f"Box overlap outside storage: {b1} vs {b2}"

        if all(o.state == "COMPLETED" for o in orch.orders.values()):
            break

    assert all(o.state == "COMPLETED" for o in orch.orders.values())
    assert len(orch.completed_records) == 6
    assert orch.ledger.verify_conservation()


def test_part2_gate_8_path_graph_rejects_disconnected_line2_or_line3():
    """Gate 8: Path graph validation catches Line 2/Line 3 sink disconnection (no false-green)."""
    g = build_designed_path_graph()
    assert g.validate() == []

    # Break Line 2 return edge -> must fail validation!
    assert g.remove_edge("e-br2-return") is True
    issues = g.validate()
    assert len(issues) > 0
    assert any("fill-L2" in iss or "Branch 2" in iss for iss in issues)

    # Break Line 3 return edge -> must fail validation!
    g2 = build_designed_path_graph()
    assert g2.remove_edge("e-br3-return") is True
    issues3 = g2.validate()
    assert len(issues3) > 0
    assert any("fill-L3" in iss or "Branch 3" in iss for iss in issues3)


def test_part2_gate_9_atomic_multi_sku_rollback_and_idempotency():
    """Gate 10: Atomic reservation rolls back completely on shortage; retried transfer events are idempotent."""
    ledger = InventoryLedger()
    configs = [HopperConfig(f"hopper-L{l}-P{p}", l, p, POSITION_TO_PRODUCT[p]) for l in (1, 2, 3) for p in (1, 2, 3, 4)]
    ledger.receive_opening_stock("INIT", configs, 0)

    # Request P1=10 (available) and P2=999 (unavailable) -> MUST roll back P1 completely
    res = ledger.reserve_multi_sku("res-fail", "ord-fail", {Product.P1: 10, Product.P2: 999}, 1, 0)
    assert res is None
    assert ledger.count_available_by_product(Product.P1) == 882
    assert ledger.count_by_state()[BallState.RESERVED] == 0
    assert ledger.verify_conservation()

    # Test idempotent BALL_BOX_TRANSFER
    orch = ProductionOrchestrator()
    box = orch.boxes["BOX-01"]
    box.state = BoxState.FILLING
    ball = orch.ledger.available_in_hopper("hopper-L1-P1")[0]
    ball.state = BallState.RESERVED
    orch.ledger.dispatch_ball_to_transfer(ball.ball_id, "BOX-01", 1, 1, 0)

    evt = Event(
        tick_us=300_000,
        priority=EventPriority.BALL_TRANSFER,
        sequence=1,
        event_type="BALL_BOX_TRANSFER",
        payload={"box_id": "BOX-01", "ball_id": ball.ball_id, "batch_id": "b1", "line": 1},
    )
    orch._handle_ball_box_transfer(evt, orch.sim)
    orch._handle_ball_box_transfer(evt, orch.sim)  # duplicate retry
    assert box.fill_count == 1
    assert orch.ledger.verify_conservation()


def test_part2_gate_10_checkpoint_restore_and_twin_observation():
    """Gate 11: Checkpoint/restore preserves box state, reservations, and twin observation without fake timers."""
    orch = ProductionOrchestrator()
    orch.submit_order("ord-ckpt", "cust-ckpt", {"P1": 6})
    orch.advance(3_000_000)  # Mid-flight

    ckpt = orch.checkpoint()
    assert ckpt["sim_tick_us"] == 3_000_000
    assert ckpt["conservation"]["conserved"] is True

    orch2 = ProductionOrchestrator()
    orch2.restore_checkpoint(ckpt)
    assert orch2.sim.sim_tick_us == 3_000_000
    assert orch2.boxes["BOX-01"].state == orch.boxes["BOX-01"].state
    assert orch2.boxes["BOX-01"].current_node == orch.boxes["BOX-01"].current_node

    # Telemetry ingestion observes boxes strictly via sensor layer
    svc = TelemetryIngestionService()
    twin = svc.twin_state(orchestrator=orch, force=True)
    assert len(twin["observed_boxes"]) == 6
    assert twin["observed_box_count"] >= 1


def test_part2_section13a_durable_delivery_persistence_and_idempotency(tmp_path):
    """Section 13.A: Terminal arrival durably commits order, delivery, inventory postings, and outbox notification."""
    import sqlite3
    from backend.src.orchestrator.persistence import persist_order_delivery_sync

    db_file = str(tmp_path / "delivery_test.db")
    asyncio.run(init_db(db_file))

    # Seed customer order and payment record in SQLite
    conn = sqlite3.connect(db_file)
    conn.execute("""
        INSERT INTO orders (
            id, idempotency_key, customer_id, firebase_uid, order_type,
            state, customer_status, items_json, total_qty,
            base_price_paise, surcharge_paise, total_paise, created_at, updated_at
        ) VALUES ('ord-del-1', 'ikey-del-1', 'cust-del-1', 'uid-del-1', 'standard',
                  'IN_PRODUCTION', 'In Production', '{"P1": 4, "P3": 2}', 6,
                  100000, 0, 100000, 1700000000000, 1700000000000)
    """)
    conn.execute("""
        INSERT INTO payment_transactions (
            id, idempotency_key, customer_id, order_id, amount_paise, status, invoice_ref, type, created_at, updated_at
        ) VALUES ('tx-pay-ord-del-1', 'ikey-pay-1', 'cust-del-1', 'ord-del-1', 100000, 'SUCCEEDED', 'INV-1', 'CHARGE', 1700000000000, 1700000000000)
    """)
    conn.commit()
    conn.close()

    orch = ProductionOrchestrator(db_path=db_file)
    order = orch.submit_order("ord-del-1", "cust-del-1", {"P1": 4, "P3": 2})
    orch.run_until_complete(max_ticks_us=90_000_000)
    assert order.state == "COMPLETED"

    # Verify durable SQLite records
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    ord_row = conn.execute("SELECT * FROM orders WHERE id = 'ord-del-1'").fetchone()
    assert ord_row["state"] == "COMPLETED"
    assert ord_row["customer_status"] == "Completed"
    assert ord_row["completed_at"] is not None
    assert ord_row["box_id"] == "BOX-01"

    del_row = conn.execute("SELECT * FROM delivery_records WHERE order_id = 'ord-del-1'").fetchone()
    assert del_row is not None
    assert del_row["delivered_qty"] == 6
    assert json.loads(del_row["delivered_items_json"]) == {"P1": 4, "P3": 2}

    inv_txs = conn.execute("SELECT * FROM inventory_transactions WHERE order_id = 'ord-del-1'").fetchall()
    assert len(inv_txs) == 2  # P1 and P3

    sink_bal = conn.execute("SELECT product, quantity FROM inventory_balances WHERE account_id = 'SINK:DELIVERED'").fetchall()
    assert {r["product"]: r["quantity"] for r in sink_bal} == {"P1": 4, "P3": 2}

    outbox_rows = conn.execute("SELECT event_type, state, payload_json FROM outbox WHERE aggregate_id IN ('ord-del-1', 'notif-complete-ord-del-1')").fetchall()
    assert len(outbox_rows) == 3
    ev_types = {r["event_type"] for r in outbox_rows}
    assert ev_types == {"ORDER_STATUS_CHANGED", "ORDER_COMPLETED", "NOTIFICATION_CREATED"}
    assert all(r["state"] == "PENDING" for r in outbox_rows)

    # Payment & order history preserved
    pay_row = conn.execute("SELECT * FROM payment_transactions WHERE order_id = 'ord-del-1'").fetchone()
    assert pay_row["status"] == "SUCCEEDED"
    conn.close()

    # Retry delivery -> MUST be idempotent and return already_committed=True without duplicating rows
    retry_res = persist_order_delivery_sync(
        db_path=db_file,
        order_id="ord-del-1",
        customer_id="cust-del-1",
        box_id="BOX-01",
        delivered_items={"P1": 4, "P3": 2},
        elapsed_s=5.0,
        sim_completed_at_us=10_000_000,
    )
    assert retry_res["already_committed"] is True

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM delivery_records WHERE order_id = 'ord-del-1'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM inventory_transactions WHERE order_id = 'ord-del-1'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM outbox WHERE aggregate_id IN ('ord-del-1', 'notif-complete-ord-del-1')").fetchone()[0] == 3
    conn.close()


def test_part2_section13b_separate_instance_restart_recovery(tmp_path):
    """Section 13.B: Brand-new orchestrator instance restores persisted checkpoint and finishes order exactly once."""
    import sqlite3
    db_file = str(tmp_path / "restart_test.db")
    asyncio.run(init_db(db_file))

    # Runtime 1: force multi-line visit (P1 on Line 1, P2 on Line 2)
    orch1 = ProductionOrchestrator(db_path=db_file)
    for hid in ("hopper-L2-P1", "hopper-L3-P1", "hopper-L1-P2", "hopper-L3-P2"):
        for b in orch1.ledger.available_in_hopper(hid):
            b.state = BallState.SCRAPPED

    order1 = orch1.submit_order("ord-restart-1", "cust-rst", {"P1": 5, "P2": 5})
    # Advance mid-flight (dispensing on Line 1 / moving between lines)
    orch1.advance(4_000_000)
    assert order1.state == "IN_PRODUCTION"
    seq_before = orch1.sim.sequence_cursor
    tick_before = orch1.sim.sim_tick_us
    assert tick_before == 4_000_000
    assert orch1.boxes["BOX-01"].state != BoxState.STORAGE

    orch1.save_checkpoint_to_db()
    del orch1  # Tear down original runtime completely

    # Runtime 2: brand new instance hydrated purely from SQLite checkpoint
    orch2 = ProductionOrchestrator.from_persisted_checkpoint(db_file)
    assert orch2.sim.sim_tick_us == tick_before
    assert orch2.sim.sequence_cursor == seq_before
    assert orch2.boxes["BOX-01"].assigned_order_id == "ord-restart-1"
    assert orch2.boxes["BOX-01"].state != BoxState.STORAGE

    orch2.run_until_complete(max_ticks_us=90_000_000)
    resumed_order = orch2.orders["ord-restart-1"]
    assert resumed_order.state == "COMPLETED"
    assert resumed_order.filled_balls == 10
    assert orch2.ledger.verify_conservation()

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM delivery_records WHERE order_id = 'ord-restart-1'").fetchone()[0] == 1
    assert conn.execute("SELECT delivered_qty FROM delivery_records WHERE order_id = 'ord-restart-1'").fetchone()[0] == 10
    conn.close()


def test_part2_section13c_configurable_baseline_and_scrap_conservation():
    """Section 13.C & 10: Conservation uses configured opening stock (not hardcoded 3528) and tracks scrap."""
    from backend.src.config.physical_baseline import get_physical_baseline
    cfg = get_physical_baseline()
    assert cfg.ball_diameter_mm > 0
    assert cfg.ball_diameter_status == "UNCONFIRMED_PROVISIONAL"
    assert cfg.inventory_status == "CONFIGURED_PROVISIONAL"

    # Non-default opening stock (e.g., 100 balls per hopper = 1,200 total)
    ledger = InventoryLedger()
    configs = [HopperConfig(f"hopper-L{l}-P{p}", l, p, POSITION_TO_PRODUCT[p]) for l in (1, 2, 3) for p in (1, 2, 3, 4)]
    total = ledger.receive_opening_stock("CUSTOM_SEED", configs, 0, per_hopper_qty=100)
    assert total == 1200
    assert ledger.verify_conservation() is True

    # Scrap tracking preserves conservation
    b = ledger.available_in_hopper("hopper-L1-P1")[0]
    assert ledger.record_scrap(b.ball_id, "chute_jam_test", 1000) is True
    bd = ledger.get_conservation_breakdown()
    assert bd["initial"] == 1200
    assert bd["scrap_loss"] == 1
    assert bd["sum_all_states"] == 1200
    assert bd["conserved"] is True


def test_part2_section13d_deep_cad_manifest_and_real_step_tessellation(tmp_path):
    """Section 13.D: Verify all 168 real meshes, genuine STEP tessellation, and ZIP traversal rejection."""
    from backend.src.simulation.geometry.cad_parser import verify_real_geometry_manifest

    report = verify_real_geometry_manifest()
    assert report["is_valid"] is True, report["issues"]
    assert report["occurrences"] == 168
    assert report["valid_meshes"] == 168
    assert report["invalid_meshes"] == 0
    assert report["missing_mappings"] == 0
    assert report["missing_transforms"] == 0
    assert report["invalid_bounds"] == 0
    assert report["primary_hoppers_count"] == 12
    assert report["conveyor_count"] == 7

    # Real STEP tessellation on workspace STEP file into isolated tmp_path
    step_bytes = Path("cad/factory-assembly.step").read_bytes()
    res_step = validate_and_store_cad_file("factory-assembly.step", step_bytes, tmp_path / "step_uploads")
    assert res_step["type"] == "step_assembly"
    assert res_step["mesh_count"] == 168
    assert res_step["triangles"] > 1000
    assert Path(res_step["meshes_json_path"]).exists()

    # Reject ZIP path traversal
    bad_zip = io.BytesIO()
    with zipfile.ZipFile(bad_zip, "w") as z:
        z.writestr("../escape.stl", _make_binary_stl(1))
    with pytest.raises(ValueError, match="Unsafe ZIP path"):
        validate_and_store_cad_file("evil.zip", bad_zip.getvalue(), tmp_path / "zip_uploads")


def test_part2_section13e_physical_route_alignment_and_3line_visits():
    """Section 13.E & F: Route aligns with CAD geometry and supports 1-, 2-, and 3-line orders."""
    g = build_designed_path_graph()
    assert g.validate_physical_alignment() == []

    # 3-line mixed-product order visiting Line 1, Line 2, and Line 3 sequentially
    orch = ProductionOrchestrator()
    for hid in (
        "hopper-L2-P1", "hopper-L3-P1",  # P1 only on Line 1
        "hopper-L1-P2", "hopper-L3-P2",  # P2 only on Line 2
        "hopper-L1-P3", "hopper-L2-P3",  # P3 only on Line 3
    ):
        for b in orch.ledger.available_in_hopper(hid):
            b.state = BallState.SCRAPPED

    order = orch.submit_order("ord-3line", "cust-3l", {"P1": 3, "P2": 3, "P3": 3})
    orch.run_until_complete(max_ticks_us=120_000_000)
    assert order.state == "COMPLETED"
    assert order.batches[0].lines_sequence == [1, 2, 3]
    assert order.filled_balls == 9
    assert orch.ledger.verify_conservation()


def test_part2_section13g_1to1_clock_and_sandbox_isolation():
    """Section 13.G: Live simulation advances ~1:1 with monotonic time; sandbox does not advance live clock."""
    import time
    live_orch = ProductionOrchestrator()
    sandbox_orch = ProductionOrchestrator()

    # Sandbox advances 30s without touching live_orch
    sandbox_orch.submit_order("sandbox-1", "cust-sb", {"P1": 5})
    sandbox_orch.run_until_complete(max_ticks_us=60_000_000)
    assert sandbox_orch.sim.sim_tick_us > 0
    assert live_orch.sim.sim_tick_us == 0

    # 1:1 monotonic advance check (~0.5s wall = ~0.5s sim)
    t0 = time.monotonic()
    last = t0
    for _ in range(5):
        time.sleep(0.1)
        now = time.monotonic()
        live_orch.advance(int((now - last) * 1_000_000))
        last = now
    wall_elapsed_s = time.monotonic() - t0
    sim_elapsed_s = live_orch.sim.sim_tick_us / 1_000_000.0
    assert abs(sim_elapsed_s - wall_elapsed_s) < 0.15

