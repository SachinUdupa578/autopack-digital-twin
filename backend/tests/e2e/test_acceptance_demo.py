"""End-to-End Integrated Acceptance Demonstration Test Suite (Part 1–5 Architecture)."""
from __future__ import annotations

import os
import time
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from backend.src.agents.coordinator import BatchPlanningCoordinator
from backend.src.agents.error_log import SharedErrorLogService
from backend.src.agents.plan_contracts import PlanningOrderSpec
from backend.src.db.firestore_client import get_firestore_client
from backend.src.main import create_app
from backend.src.orchestrator.engine import ProductionOrchestrator
from backend.src.orchestrator.models import BatchState, BoxState
from backend.src.outbox.processor import get_outbox_processor
from backend.src.projects.manager import get_project_manager
from backend.src.scenarios.engine import get_whatif_engine
from backend.src.system.lifecycle import get_lifecycle_manager
from backend.src.telemetry.ingestion import get_ingestion_service
from backend.tests.auth_helpers import get_test_headers, get_test_token


@pytest.mark.asyncio
async def test_30_step_integrated_acceptance_demonstration(tmp_path):
    app = create_app()
    async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        firestore = get_firestore_client()
        outbox = get_outbox_processor()
        project_mgr = get_project_manager()
        mgr = get_lifecycle_manager()

        uid, _ = get_test_token("customer", suffix=f"acc-{uuid.uuid4().hex[:6]}")
        customer_id = uid
        cust_headers = get_test_headers("customer", suffix=f"acc-{customer_id}")
        # Reuse same uid token via suffix matching uid
        cust_uid, cust_tok = get_test_token("customer", suffix=f"demo-{uuid.uuid4().hex[:6]}")
        customer_id = cust_uid
        cust_headers = {"Authorization": f"Bearer {cust_tok}"}
        op_headers = get_test_headers("operator", suffix="acceptance-demo-op")
        admin_headers = get_test_headers("admin", suffix="acceptance-demo-admin")

        # Ensure system is RUNNING for order intake
        start_res = await client.post("/api/v1/system/start", headers=admin_headers)
        assert start_res.status_code == 200

        # STEP 1–3: Register customer & verify ₹10,000 initial wallet
        res_reg = await client.post(
            "/api/v1/orders/customers/register",
            json={
                "customer_id": customer_id,
                "email": "demo.acceptance@autopack.local",
                "display_name": "Demo Acceptance Inspector",
            },
            headers=cust_headers,
        )
        assert res_reg.status_code == 200
        reg_data = res_reg.json()
        assert reg_data["customer"]["customer_id"] == customer_id
        assert reg_data["customer"]["status"] == "ACTIVE"
        assert reg_data["wallet"]["balance_paise"] == 1_000_000

        res_wallet = await client.get(f"/api/v1/orders/wallet/{customer_id}", headers=cust_headers)
        assert res_wallet.status_code == 200
        assert res_wallet.json()["balance_paise"] == 1_000_000

        # STEP 4–7: Place rush order (20 balls), check server-side price, surcharge, idempotency, wallet debit
        idempotency_key = f"tx-demo-{time.time_ns()}"
        order_items = {"P1": 5, "P2": 5, "P3": 5, "P4": 5}
        res_order = await client.post(
            "/api/v1/orders",
            json={
                "idempotency_key": idempotency_key,
                "items": order_items,
                "order_type": "rush",
                "session_id": "session-acceptance-01",
            },
            headers=cust_headers,
        )
        assert res_order.status_code == 200
        order_data = res_order.json()
        order_id = order_data["order_id"]
        assert order_data["state"] == "ACCEPTED"
        assert sum(order_data["items"].values()) == 20
        assert order_data["total_paise"] == 660_000
        assert order_data["order_type"] == "rush"
        assert order_data["deadline_us"] > order_data["unloaded_cycle_time_us"]

        expected_remaining = 1_000_000 - order_data["total_paise"]
        assert firestore.get_or_create_wallet(customer_id)["balance_paise"] == expected_remaining

        # Idempotent retry does not double-debit
        res_dup = await client.post(
            "/api/v1/orders",
            json={"idempotency_key": idempotency_key, "items": order_items, "order_type": "rush"},
            headers=cust_headers,
        )
        assert res_dup.status_code == 200
        assert res_dup.json()["order_id"] == order_id
        assert firestore.get_or_create_wallet(customer_id)["balance_paise"] == expected_remaining

        # Outbox projection processes cleanly to Firestore
        processed = await outbox.process_batch(limit=20)
        assert processed >= 1

        # STEP 8–16: Single-box 80-ball mixed order execution across CAD path graph (node-storage -> fill-L1..L3 -> terminal-sink)
        from backend.src.db.database import init_db
        db_path = str(tmp_path / "e2e_demo.db")
        await init_db(db_path)
        orch = ProductionOrchestrator(db_path=db_path)
        assert len(orch.boxes) == 6
        assert all(b.capacity == 80 for b in orch.boxes.values())

        idle_box = next((b for b in orch.boxes.values() if b.state == BoxState.STORAGE), None)
        assert idle_box is not None and idle_box.state == BoxState.STORAGE
        path = orch.graph.find_path("node-storage", "fill-L1")
        assert path is not None and len(path) > 0

        order80 = orch.submit_order(
            order_id="acceptance-80ball-order",
            customer_id=customer_id,
            items={"P1": 20, "P2": 20, "P3": 20, "P4": 20},
        )
        assert len(order80.batches) == 1  # 1 box (capacity 80) per order
        assert sum(order80.batches[0].items_to_fill.values()) == 80
        events_processed = orch.run_until_complete(max_ticks_us=200_000_000)
        assert events_processed > 0
        assert order80.state == "COMPLETED"
        assert order80.batches[0].state == BatchState.COMPLETED
        assert orch.ledger.verify_conservation() is True
        assert sum(orch.ledger.count_by_state().values()) == 3528

        # STEP 17–22: Virtual telemetry, observation-only Twin, thermal trip protection & line reallocation
        telem_svc = get_ingestion_service()
        telem_svc.refresh(orchestrator=orch, force=True)
        snap = telem_svc.snapshot()
        assert snap["label"] == "SIMULATED"
        assert "line_1" in snap["lines"]

        twin_data = telem_svc.twin_state(orchestrator=orch)
        assert twin_data["lines"]["1"]["condition"] in ["HEALTHY", "DERATED", "WARNING"]

        orch.thermal_states[1].tripped = True
        orch.thermal_states[1].t_motor_mdeg = 96_000
        orch.asset_states["L1_PRODUCT_CONVEYOR"].protected_stopped = True
        orch.asset_states["L1_PRODUCT_CONVEYOR"].fault_state = "PROTECTED_STOP"
        orch.asset_states["L1_PRODUCT_CONVEYOR"].temperature_c = 96.0
        telem_svc.refresh(orchestrator=orch, force=True)
        fault_twin = telem_svc.twin_state(orchestrator=orch)
        assert fault_twin["lines"]["1"]["condition"] == "TRIPPED"
        assert fault_twin["lines"]["1"]["status"] == "FAULTED"

        realloc_order = orch.submit_order(
            order_id="realloc-test",
            customer_id=customer_id,
            items={"P1": 10},
        )
        orch.run_until_complete(max_ticks_us=120_000_000)
        assert realloc_order.state == "COMPLETED"
        assert all(ln in (2, 3) for ln in realloc_order.batches[0].lines_sequence)

        # STEP 23–25: Firestore completion persistence & notification
        firestore.persist_order({"order_id": order80.order_id, "state": "COMPLETED", "completed_at": time.time()})
        assert firestore.get_order(order80.order_id)["state"] == "COMPLETED"
        firestore.queue_notification(
            customer_id=customer_id,
            title="Order Completed",
            message=f"Order {order80.order_id} (80 spheres) completed.",
        )
        assert any(n["title"] == "Order Completed" for n in firestore.get_notifications(customer_id))

        # STEP 26–27: Isolated What-if shadow & 3-agent sequential Twin arbitration
        whatif = get_whatif_engine()
        scen_res = whatif.run_isolated_shadow(preset_id="high_ambient", ambient_temp_c=45.0, order_count=4)
        assert scen_res["total_orders"] == 4

        eval_res = await client.post(
            "/api/v1/agents/evaluate",
            json={"order_id": "cmp-1", "product": "P1", "candidate_batch": 20},
            headers=op_headers,
        )
        assert eval_res.status_code == 200
        assert "rule_based_decision" in eval_res.json()
        assert "rl_agent_decision" in eval_res.json()

        coord = BatchPlanningCoordinator()
        coord.error_log = SharedErrorLogService(db_path=db_path)
        arb = coord.process_batch_sync(
            orchestrator=ProductionOrchestrator(db_path=db_path),
            batch_id="batch-demo-e2e",
            orders=[
                PlanningOrderSpec(
                    order_id="ord-arb-1",
                    customer_id=customer_id,
                    items={"P1": 5, "P3": 5},
                    order_type="standard",
                    created_at_us=0,
                    deadline_us=0,
                )
            ],
        )
        assert arb["status"] == "WINNER_SELECTED"

        # STEP 28–30: Project save/reopen, cancellation & wallet refund, checkpoint recovery
        saved_path = project_mgr.save_project_file("acceptance_demo_run")
        assert os.path.exists(saved_path)
        loaded = project_mgr.load_project_file(saved_path)
        assert loaded["inventory"]["conservation_verified"] is True

        res_cancel = await client.post(f"/api/v1/orders/{order_id}/cancel", headers=admin_headers)
        assert res_cancel.status_code == 200
        cancel_data = res_cancel.json()
        assert cancel_data["state"] == "CANCELLED"
        assert cancel_data["refunded_paise"] == order_data["total_paise"]
        assert firestore.get_or_create_wallet(customer_id)["balance_paise"] == 1_000_000

        ckpt = orch.checkpoint()
        restored = ProductionOrchestrator(db_path=db_path)
        restored.restore_checkpoint(ckpt)
        assert restored.ledger.verify_conservation() is True

        await mgr.stop()
