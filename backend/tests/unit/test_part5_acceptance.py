"""Part 5 Acceptance Tests — Customer Privacy, Availability Validation, Notifications & Evaluator RBAC."""
from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from backend.src.main import create_app
from backend.src.orchestrator.instance import get_orchestrator
from backend.src.system.lifecycle import get_lifecycle_manager
from backend.tests.auth_helpers import get_test_headers, get_test_token


@pytest.mark.asyncio
async def test_part5_catalogue_availability_and_no_stock_leak():
    app = create_app()
    async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/api/v1/catalogue/products")
        assert res.status_code == 200
        prods = res.json()
        assert len(prods) == 4
        for p in prods:
            assert p["availability_status"] in ("AVAILABLE", "LIMITED", "UNAVAILABLE")
            assert "available_balls" not in p
            assert "exact_stock" not in p
            assert p["image_url"].startswith("/images/")

        # Availability check with rush surcharge
        chk = await client.post(
            "/api/v1/catalogue/check-availability",
            json={"items": {"P1": 5, "P4": 3}, "order_type": "rush"},
        )
        assert chk.status_code == 200
        data = chk.json()
        assert data["available"] is True
        assert data["subtotal_paise"] == 5 * 10_000 + 3 * 50_000
        assert data["rush_surcharge_paise"] == int(data["subtotal_paise"] * 0.20)
        assert data["total_paise"] == data["subtotal_paise"] + data["rush_surcharge_paise"]

        # Reject > 20 per SKU with per-product explanation
        bad = await client.post(
            "/api/v1/catalogue/check-availability",
            json={"items": {"P1": 21, "P2": 2}, "order_type": "standard"},
        )
        assert bad.status_code == 200
        bdata = bad.json()
        assert bdata["available"] is False
        assert any(u["sku"] == "P1" for u in bdata["unavailable_products"])


@pytest.mark.asyncio
async def test_part5_guest_privacy_notifications_and_evaluator_rbac():
    app = create_app()
    async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        admin_h = get_test_headers("admin", suffix=f"p5-adm-{uuid.uuid4().hex[:6]}")
        eval_h = get_test_headers("evaluator", suffix=f"p5-ev-{uuid.uuid4().hex[:6]}")
        op_h = get_test_headers("operator", suffix=f"p5-op-{uuid.uuid4().hex[:6]}")

        # Evaluator & Operator cannot START or STOP system
        assert (await client.post("/api/v1/system/start", headers=eval_h)).status_code == 403
        assert (await client.post("/api/v1/system/start", headers=op_h)).status_code == 403
        assert (await client.post("/api/v1/system/stop", headers=eval_h)).status_code == 403

        # Admin starts system
        assert (await client.post("/api/v1/system/start", headers=admin_h)).status_code == 200

        # Evaluator has full read-only visibility across operational routes
        assert (await client.get("/api/v1/inventory/summary", headers=eval_h)).status_code == 200
        assert (await client.get("/api/v1/system/simulation/state", headers=eval_h)).status_code == 200
        assert (await client.get("/api/v1/cad/components", headers=eval_h)).status_code == 200
        assert (await client.get("/api/v1/path-graph", headers=eval_h)).status_code == 200
        assert (await client.get("/api/v1/agents/overview", headers=eval_h)).status_code == 200

        # Guest checkout + privacy check (no internal box_id / batch_id exposed to guest)
        g_res = await client.post("/api/v1/orders/guest/session")
        assert g_res.status_code == 200
        g_id = g_res.json()["guest_display_id"]
        g_tok = g_res.json()["tracking_token"]
        g_headers = {"X-Guest-ID": g_id, "X-Guest-Token": g_tok}

        ord_res = await client.post(
            "/api/v1/orders",
            json={
                "idempotency_key": f"p5-guest-{uuid.uuid4().hex}",
                "guest_display_id": g_id,
                "tracking_token": g_tok,
                "items": {"P1": 4, "P3": 4},
                "order_type": "standard",
            },
        )
        assert ord_res.status_code == 200
        odata = ord_res.json()
        assert "box_id" not in odata
        assert "batch_id" not in odata
        assert odata["customer_status"] == "Order Placed"
        assert odata["estimated_completion_at_ms"] > odata["created_at"]

        # Guest notifications retrieved & markable as read
        notifs_res = await client.get(f"/api/v1/orders/notifications/{g_id}", headers=g_headers)
        assert notifs_res.status_code == 200
        notifs = notifs_res.json()
        assert len(notifs) >= 1
        nid = notifs[0]["notification_id"]
        read_res = await client.post(f"/api/v1/orders/notifications/{nid}/read", headers=g_headers)
        assert read_res.status_code == 200 and read_res.json()["read"] is True

        # Reject order when SKU feed is made unavailable (never partial accept)
        orch = get_orchestrator()
        orch.asset_states["L1_P1_FEED"].protected_stopped = True
        orch.asset_states["L2_P1_FEED"].protected_stopped = True
        orch.asset_states["L3_P1_FEED"].protected_stopped = True
        rej_res = await client.post(
            "/api/v1/orders",
            json={
                "idempotency_key": f"p5-rej-{uuid.uuid4().hex}",
                "guest_display_id": g_id,
                "tracking_token": g_tok,
                "items": {"P1": 2, "P2": 2},
                "order_type": "standard",
            },
        )
        assert rej_res.status_code == 400
        assert "P1" in rej_res.text
        orch.asset_states["L1_P1_FEED"].protected_stopped = False
        orch.asset_states["L2_P1_FEED"].protected_stopped = False
        orch.asset_states["L3_P1_FEED"].protected_stopped = False

        # Cancel guest order cleanly before production begins
        cancel_res = await client.post(f"/api/v1/orders/{odata['order_id']}/cancel", headers=g_headers)
        assert cancel_res.status_code == 200
        assert cancel_res.json()["state"] == "CANCELLED"

        await get_lifecycle_manager().stop()
