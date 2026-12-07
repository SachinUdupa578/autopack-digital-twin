"""Integration tests for Firebase Authentication, RBAC, customer isolation, and WebSocket tickets."""
from __future__ import annotations

import uuid
import pytest
from httpx import ASGITransport, AsyncClient

from backend.src.main import app
from backend.tests.auth_helpers import get_test_token, get_test_headers


@pytest.mark.asyncio
async def test_missing_and_invalid_token_rejected():
    """Unauthenticated requests to protected endpoints must return 401."""
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        # Missing token
        r1 = await client.get("/api/v1/orders")
        assert r1.status_code == 401

        # Missing token on operations route
        r2 = await client.get("/api/v1/cad/components")
        assert r2.status_code == 401

        # Malformed bearer scheme
        r3 = await client.get("/api/v1/orders", headers={"Authorization": "Basic 12345"})
        assert r3.status_code == 401

        # Invalid token
        r4 = await client.get("/api/v1/orders", headers={"Authorization": "Bearer invalid.token.payload"})
        assert r4.status_code == 401


@pytest.mark.asyncio
async def test_role_based_access_control():
    """Verify viewer, operator, admin permissions and least-privilege enforcement."""
    viewer_headers = get_test_headers("viewer")
    operator_headers = get_test_headers("operator")
    admin_headers = get_test_headers("admin")
    customer_headers = get_test_headers("customer")

    # Mint a real user the admin will demote to viewer via claims
    target_uid, _ = get_test_token("viewer", suffix="rbac-claim-target")

    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        # Customer cannot access operations CAD or inventory endpoints
        res_cust_cad = await client.get("/api/v1/cad/components", headers=customer_headers)
        assert res_cust_cad.status_code == 403

        res_cust_inv = await client.get("/api/v1/inventory/hoppers", headers=customer_headers)
        assert res_cust_inv.status_code == 403

        # Viewer CAN read operations data
        res_view_cad = await client.get("/api/v1/cad/components", headers=viewer_headers)
        assert res_view_cad.status_code == 200

        res_view_inv = await client.get("/api/v1/inventory/hoppers", headers=viewer_headers)
        assert res_view_inv.status_code == 200

        res_view_path = await client.get("/api/v1/path-graph", headers=viewer_headers)
        assert res_view_path.status_code == 200

        # Viewer CANNOT perform mutations
        res_view_patch = await client.patch(
            "/api/v1/cad/components/comp_1",
            json={"name": "New Name"},
            headers=viewer_headers,
        )
        assert res_view_patch.status_code == 403

        res_view_estop = await client.post("/api/v1/sessions/emergency-stop", headers=viewer_headers)
        assert res_view_estop.status_code == 403

        # Operator CAN perform operational mutations
        res_op_estop = await client.post("/api/v1/sessions/emergency-stop", headers=operator_headers)
        assert res_op_estop.status_code == 200
        assert res_op_estop.json()["state"] == "EMERGENCY_STOPPED"

        # Resume session
        res_op_resume = await client.post("/api/v1/sessions/resume", headers=operator_headers)
        assert res_op_resume.status_code == 200
        assert res_op_resume.json()["state"] == "ACTIVE"

        # Operator CANNOT perform admin-only claims assignment
        res_op_claim = await client.post(
            "/api/v1/auth/claims",
            json={"uid": target_uid, "role": "admin"},
            headers=operator_headers,
        )
        assert res_op_claim.status_code == 403

        # Admin CAN perform claims assignment on a real emulator user UID
        res_admin_claim = await client.post(
            "/api/v1/auth/claims",
            json={"uid": target_uid, "role": "viewer"},
            headers=admin_headers,
        )
        assert res_admin_claim.status_code == 200


@pytest.mark.asyncio
async def test_customer_identity_and_isolation():
    """Verify that customer identity is derived from token and cross-customer access is forbidden."""
    cust_a_uid, cust_a_token = get_test_token("customer", suffix="cust_a")
    cust_b_uid, cust_b_token = get_test_token("customer", suffix="cust_b")

    headers_a = {"Authorization": f"Bearer {cust_a_token}"}
    headers_b = {"Authorization": f"Bearer {cust_b_token}"}

    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        # Initialize Customer A wallet
        w_res = await client.get(f"/api/v1/orders/wallet/{cust_a_uid}", headers=headers_a)
        assert w_res.status_code == 200
        assert w_res.json()["customer_id"] == cust_a_uid

        # Customer A places an order, trying to spoof customer_id as cust_b
        order_req = {
            "idempotency_key": f"tx-iso-{uuid.uuid4().hex}",
            "customer_id": cust_b_uid,  # Attempted spoof
            "items": {"P1": 2},
            "order_type": "standard",
            "session_id": "sess-iso",
        }
        order_res = await client.post("/api/v1/orders", json=order_req, headers=headers_a)
        assert order_res.status_code == 200
        order_data = order_res.json()
        # Identity MUST be derived from token (Customer A), ignoring the spoofed body
        assert order_data["customer_id"] == cust_a_uid
        order_id = order_data["order_id"]

        # Customer A can retrieve their own order
        get_res_a = await client.get(f"/api/v1/orders/{order_id}", headers=headers_a)
        assert get_res_a.status_code == 200

        # Customer B CANNOT retrieve Customer A's order
        get_res_b = await client.get(f"/api/v1/orders/{order_id}", headers=headers_b)
        assert get_res_b.status_code == 403

        # Customer B CANNOT view Customer A's wallet
        wallet_b = await client.get(f"/api/v1/orders/wallet/{cust_a_uid}", headers=headers_b)
        assert wallet_b.status_code == 403

        # Customer B CANNOT top up Customer A's wallet
        topup_b = await client.post(
            f"/api/v1/orders/wallet/{cust_a_uid}/topup",
            json={"amount_paise": 50000},
            headers=headers_b,
        )
        assert topup_b.status_code == 403

        # Customer B CANNOT view Customer A's notifications
        notif_b = await client.get(f"/api/v1/orders/notifications/{cust_a_uid}", headers=headers_b)
        assert notif_b.status_code == 403

        # Listing orders as Customer B does not return Customer A's order
        list_b = await client.get("/api/v1/orders", headers=headers_b)
        assert list_b.status_code == 200
        assert all(o["order_id"] != order_id for o in list_b.json())


@pytest.mark.asyncio
async def test_websocket_ticket_issuance_and_single_use():
    """Verify WebSocket single-use ticket issuance and consumption."""
    operator_headers = get_test_headers("operator")
    customer_headers = get_test_headers("customer")

    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        # Customer cannot request operations WebSocket ticket
        r_cust = await client.post("/api/v1/ws/ticket", headers=customer_headers)
        assert r_cust.status_code == 403

        # Operator can request ticket
        r_op = await client.post("/api/v1/ws/ticket", headers=operator_headers)
        assert r_op.status_code == 200
        data = r_op.json()
        assert "ticket" in data
        assert data["ticket"].startswith("wstk_")
        assert data["expires_in_seconds"] == 60
        assert data["role"] == "operator"

        ticket = data["ticket"]

        # Validate ticket consumption via security module
        from backend.src.security import validate_and_consume_ws_ticket
        user = validate_and_consume_ws_ticket(ticket)
        assert user is not None
        assert user["role"] == "operator"

        # Second validation MUST fail (single-use ticket)
        replayed = validate_and_consume_ws_ticket(ticket)
        assert replayed is None


def test_websocket_endpoint_origin_and_ticket_enforcement():
    """Verify live /ws/state rejects missing tickets and unauthorized origins, and accepts valid connections."""
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from backend.src.security import create_ws_ticket

    with TestClient(app) as client:
        # 1. Missing ticket -> rejected with 1008
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/ws/state"):
                pass
        assert exc_info.value.code == 1008

        # 2. Forbidden origin -> rejected with 1008
        ticket_bad_origin = create_ws_ticket({"uid": "op-test", "role": "operator"})
        with pytest.raises(WebSocketDisconnect) as exc_info2:
            with client.websocket_connect(
                f"/ws/state?ticket={ticket_bad_origin}",
                headers={"origin": "http://evil-unauthorized-site.com"}
            ):
                pass
        assert exc_info2.value.code == 1008

        # 3. Valid ticket and allowed origin -> connected successfully and streams plant state
        ticket_valid = create_ws_ticket({"uid": "op-test-ok", "role": "operator"})
        with client.websocket_connect(
            f"/ws/state?ticket={ticket_valid}",
            headers={"origin": "http://localhost:3001"}
        ) as ws:
            frame = ws.receive_json()
            assert frame["twin_model"] == "Lightweight Digital Twin Model"
            assert "lines" in frame
            assert "1" in frame["lines"]
