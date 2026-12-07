"""Integration tests for FastAPI endpoints."""
import pytest
import uuid
from httpx import ASGITransport, AsyncClient
from backend.src.main import app
from backend.tests.auth_helpers import get_test_token, get_test_headers


@pytest.mark.asyncio
async def test_health_endpoint():
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["lines"] == 3
        assert data["hoppers"] == 12
        assert data["balls"] == 3528


@pytest.mark.asyncio
async def test_catalogue_endpoints():
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/catalogue/products")
        assert response.status_code == 200
        products = response.json()
        assert len(products) == 4
        ids = [p["id"] for p in products]
        assert ids == ["P1", "P2", "P3", "P4"]


@pytest.mark.asyncio
async def test_order_creation_and_wallet_flow():
    suffix = uuid.uuid4().hex
    # Use a real emulator token so the backend derives customer_id from the token uid
    uid, _ = get_test_token("customer", suffix=f"order-flow-{suffix}")
    customer_id = uid
    cust_headers = get_test_headers("customer", suffix=f"order-flow-{suffix}")
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        # Check initial wallet — customer may only access their own wallet
        w_res = await client.get(f"/api/v1/orders/wallet/{customer_id}", headers=cust_headers)
        assert w_res.status_code == 200
        init_balance = w_res.json()["balance_paise"]
        assert init_balance == 1_000_000  # ₹10,000

        # Create valid order — customer_id in body is ignored; derived from token
        req = {
            "idempotency_key": f"unique-tx-{suffix}",
            "customer_id": customer_id,
            "items": {"P1": 5, "P2": 2},
            "order_type": "standard",
            "session_id": "sess-test"
        }
        res = await client.post("/api/v1/orders", json=req, headers=cust_headers)
        assert res.status_code == 200
        order = res.json()
        assert order["state"] == "ACCEPTED"
        expected_cost = (5 * 10_000) + (2 * 20_000)  # 90,000 paise
        assert order["total_paise"] == expected_cost

        # Verify idempotency
        res_idempotent = await client.post("/api/v1/orders", json=req, headers=cust_headers)
        assert res_idempotent.status_code == 200
        assert res_idempotent.json()["order_id"] == order["order_id"]

        # Check remaining wallet balance
        w_res2 = await client.get(f"/api/v1/orders/wallet/{customer_id}", headers=cust_headers)
        assert w_res2.json()["balance_paise"] == init_balance - expected_cost


@pytest.mark.asyncio
async def test_agent_evaluation():
    op_headers = get_test_headers("operator", suffix="agent-eval")
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/api/v1/agents/evaluate", json={
            "order_id": "ord-test-01",
            "product": "P1",
            "candidate_batch": 40
        }, headers=op_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["action"] in ["LINE_1", "LINE_2", "LINE_3", "DEFER"]


@pytest.mark.asyncio
async def test_order_cancellation_and_refund():
    suffix = uuid.uuid4().hex
    # Admin can cancel orders; customer for creating
    uid, _ = get_test_token("customer", suffix=f"cancel-{suffix}")
    customer_id = uid
    cust_headers = get_test_headers("customer", suffix=f"cancel-{suffix}")
    admin_headers = get_test_headers("admin", suffix=f"cancel-admin-{suffix}")
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        # Create an order
        req = {
            "idempotency_key": f"cancel-tx-{suffix}",
            "customer_id": customer_id,
            "items": {"P1": 2},
            "order_type": "standard",
            "session_id": "sess-test"
        }
        res = await client.post("/api/v1/orders", json=req, headers=cust_headers)
        assert res.status_code == 200
        order = res.json()
        order_id = order["order_id"]
        total_cost = order["total_paise"]

        # Check reduced wallet
        w1 = (await client.get(f"/api/v1/orders/wallet/{customer_id}", headers=cust_headers)).json()["balance_paise"]
        assert w1 == 1_000_000 - total_cost

        # Cancel the order (admin role required)
        c_res = await client.post(f"/api/v1/orders/{order_id}/cancel", headers=admin_headers)
        assert c_res.status_code == 200
        c_data = c_res.json()
        assert c_data["state"] == "CANCELLED"
        assert c_data["refunded_paise"] == total_cost

        # Check restored wallet
        w2 = (await client.get(f"/api/v1/orders/wallet/{customer_id}", headers=cust_headers)).json()["balance_paise"]
        assert w2 == 1_000_000


@pytest.mark.asyncio
async def test_wallet_top_up_idempotency_and_conflicting_reuse():
    suffix = uuid.uuid4().hex
    # Mint a token; use that uid as the customer_id so ownership check passes
    uid, _ = get_test_token("customer", suffix=f"topup-{suffix}")
    customer_id = uid
    idempotency_key = f"topup-key-{suffix}"
    cust_headers = get_test_headers("customer", suffix=f"topup-{suffix}")
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app), AsyncClient(transport=transport, base_url="http://test") as client:
        # Check initial wallet (1,000,000 paise)
        init_res = await client.get(f"/api/v1/orders/wallet/{customer_id}", headers=cust_headers)
        assert init_res.status_code == 200
        assert init_res.json()["balance_paise"] == 1_000_000

        # 1. First top-up request: credit 300,000 paise
        res1 = await client.post(
            f"/api/v1/orders/wallet/{customer_id}/topup",
            json={"amount_paise": 300_000, "idempotency_key": idempotency_key},
            headers=cust_headers,
        )
        assert res1.status_code == 200
        assert res1.json()["new_balance_paise"] == 1_300_000

        # 2. Repeated HTTP request with same idempotency key and same amount (network retry)
        # Must return 200 without crediting the wallet a second time
        res2 = await client.post(
            f"/api/v1/orders/wallet/{customer_id}/topup",
            json={"amount_paise": 300_000, "idempotency_key": idempotency_key},
            headers=cust_headers,
        )
        assert res2.status_code == 200
        assert res2.json()["new_balance_paise"] == 1_300_000

        # Verify wallet balance in Firestore is strictly 1,300,000 (not 1,600,000)
        wallet_check = await client.get(f"/api/v1/orders/wallet/{customer_id}", headers=cust_headers)
        assert wallet_check.status_code == 200
        assert wallet_check.json()["balance_paise"] == 1_300_000

        # 3. Conflicting reuse: same idempotency key with different amount must be rejected with 409
        res_conflict = await client.post(
            f"/api/v1/orders/wallet/{customer_id}/topup",
            json={"amount_paise": 500_000, "idempotency_key": idempotency_key},
            headers=cust_headers,
        )
        assert res_conflict.status_code == 409
        assert "already used" in res_conflict.json()["detail"]

        # Balance remains unchanged after rejected conflicting request
        wallet_check2 = await client.get(f"/api/v1/orders/wallet/{customer_id}", headers=cust_headers)
        assert wallet_check2.json()["balance_paise"] == 1_300_000

        # 4. Invalid amount (<= 0) returns 400 Bad Request
        res_invalid = await client.post(
            f"/api/v1/orders/wallet/{customer_id}/topup",
            json={"amount_paise": 0, "idempotency_key": f"invalid-{suffix}"},
            headers=cust_headers,
        )
        assert res_invalid.status_code == 400
