"""Tests for CAD and Path Graph API endpoints."""
import pytest
from httpx import AsyncClient, ASGITransport
from backend.src.main import create_app
from backend.tests.auth_helpers import get_test_headers


@pytest.mark.asyncio
async def test_cad_components_endpoint():
    app = create_app()
    viewer_headers = get_test_headers("viewer", suffix="cad-test")
    op_headers = get_test_headers("operator", suffix="cad-op-test")
    admin_headers = get_test_headers("admin", suffix="cad-admin-test")
    async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/api/v1/cad/components", headers=viewer_headers)
        assert res.status_code == 200
        data = res.json()
        assert "components" in data
        assert data["total"] == 168

        # Test filtering by role
        res_conv = await client.get("/api/v1/cad/components?role=conveyor", headers=viewer_headers)
        assert res_conv.status_code == 200
        assert res_conv.json()["total"] > 0

        # Test canonical mapping endpoint (§3.3, §22.1)
        res_mapping = await client.get("/api/v1/cad/mapping", headers=viewer_headers)
        assert res_mapping.status_code == 200
        assert res_mapping.json()["total"] == 168

        first_id = data["components"][0]["component_id"]

        # Non-admin operator must be rejected (403)
        res_op_forbidden = await client.put(
            f"/api/v1/cad/mapping/{first_id}",
            json={"approval_state": "APPROVED", "name": "Unauthorized"},
            headers=op_headers,
        )
        assert res_op_forbidden.status_code == 403

        # Admin can update CAD mapping
        res_put = await client.put(
            f"/api/v1/cad/mapping/{first_id}",
            json={"approval_state": "APPROVED", "name": "Canonical Conveyor"},
            headers=admin_headers,
        )
        assert res_put.status_code == 200
        assert res_put.json()["approval_state"] == "APPROVED"
        assert res_put.json()["name"] == "Canonical Conveyor"

        # Test patch endpoint for backward compatibility (admin)
        res_patch = await client.patch(
            f"/api/v1/cad/components/{first_id}",
            json={"approval_state": "APPROVED", "name": "Patched Conveyor"},
            headers=admin_headers,
        )
        assert res_patch.status_code == 200
        assert res_patch.json()["name"] == "Patched Conveyor"


@pytest.mark.asyncio
async def test_path_graph_endpoint():
    app = create_app()
    viewer_headers = get_test_headers("viewer", suffix="path-test")
    op_headers = get_test_headers("operator", suffix="path-op-test")
    admin_headers = get_test_headers("admin", suffix="path-admin-test")
    async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/api/v1/path-graph", headers=viewer_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["is_valid"] is True
        assert "nodes" in data
        assert "edges" in data
        assert len(data["nodes"]) > 0
        assert len(data["edges"]) > 0

        # Non-admin operator must be rejected (403)
        first_edge = data["edges"][0]["edge_id"]
        res_op = await client.put(
            f"/api/v1/path-graph/edges/{first_edge}",
            json={"speed_mm_s": 75.0},
            headers=op_headers,
        )
        assert res_op.status_code == 403

        # Admin updates edge speed, capacity, and length
        res_update = await client.put(
            f"/api/v1/path-graph/edges/{first_edge}",
            json={"speed_mm_s": 75.0, "capacity_boxes": 2, "length_mm": 55.0},
            headers=admin_headers,
        )
        assert res_update.status_code == 200
        applied = res_update.json()["applied"]
        assert applied["speed_mm_s"] == 75.0
        assert applied["capacity_boxes"] == 2
        assert applied["length_mm"] == 55.0

        # Admin creates and deletes custom edge
        first_node = data["nodes"][0]["node_id"]
        second_node = data["nodes"][1]["node_id"]
        res_create = await client.post(
            "/api/v1/path-graph/edges",
            json={
                "edge_id": "test-custom-edge",
                "from_node": first_node,
                "to_node": second_node,
                "speed_mm_s": 60.0,
                "capacity_boxes": 1,
                "length_mm": 35.0,
            },
            headers=admin_headers,
        )
        assert res_create.status_code == 200
        assert res_create.json()["edge_id"] == "test-custom-edge"

        res_del = await client.delete("/api/v1/path-graph/edges/test-custom-edge", headers=admin_headers)
        assert res_del.status_code == 200
        assert res_del.json()["deleted_edge_id"] == "test-custom-edge"

        # Critical edge deletion must be rejected and rolled back
        res_bad_del = await client.delete("/api/v1/path-graph/edges/e-br2-return", headers=admin_headers)
        assert res_bad_del.status_code == 400
