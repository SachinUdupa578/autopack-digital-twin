"""Production Path Graph API routes.

Exposes the live conveyor path graph from the orchestrator for the graphical
path editor. Enforces admin role for modifications, validates reachability
and directionality, and persists modifications cleanly.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, List, Dict
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...security import require_roles
from ...orchestrator.instance import get_orchestrator
from ...simulation.conveyor.path_graph import (
    build_designed_path_graph,
    ProductionPathGraph,
    PathNode,
    PathEdge,
    EdgeType,
    NodeType,
)

router = APIRouter(prefix="/path-graph", tags=["path-graph"])

_fallback_graph: Optional[ProductionPathGraph] = None
CUSTOM_GRAPH_PATH = Path("cad/scenes/path-graph-custom.json")


def _get_graph() -> ProductionPathGraph:
    global _fallback_graph
    try:
        orch = get_orchestrator()
        return orch.graph
    except Exception:
        if _fallback_graph is None:
            _fallback_graph = build_designed_path_graph()
        return _fallback_graph


def _persist_custom_edges(graph: ProductionPathGraph) -> None:
    CUSTOM_GRAPH_PATH.parent.mkdir(parents=True, exist_ok=True)
    custom_edges = {}
    for eid, edge in graph.edges.items():
        custom_edges[eid] = {
            "speed_mm_per_s": edge.speed_mm_per_s,
            "capacity": edge.capacity,
            "length_mm": edge.length_mm,
        }
    with open(CUSTOM_GRAPH_PATH, "w", encoding="utf-8") as f:
        json.dump({"version": graph.version, "edges": custom_edges}, f, indent=2)


@router.get("")
async def get_path_graph(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Return the current production path graph, conflict zones, and validation status."""
    graph = _get_graph()
    nodes = []
    for node_id, node in graph.nodes.items():
        nodes.append({
            "node_id": node_id,
            "node_type": node.node_type.value if hasattr(node.node_type, "value") else str(node.node_type),
            "line": node.line,
            "position": None,
            "x_mm": node.x_mm,
            "y_mm": node.y_mm,
            "z_mm": node.z_mm,
            "capacity": node.capacity,
            "reserved_by": node.reserved_by,
        })

    edges = []
    for edge_id, edge in graph.edges.items():
        edges.append({
            "edge_id": edge_id,
            "from_node": edge.from_node,
            "to_node": edge.to_node,
            "speed_mm_s": edge.speed_mm_per_s,
            "capacity_boxes": edge.capacity,
            "length_mm": edge.length_mm,
            "edge_type": edge.edge_type.value if hasattr(edge.edge_type, "value") else str(edge.edge_type),
            "reserved_by": edge.reserved_by,
            "traverse_time_s": round(edge.traverse_time_us / 1_000_000, 3),
        })

    conflict_zones = []
    for cz_id, cz in graph.conflict_zones.items():
        conflict_zones.append({
            "zone_id": cz_id,
            "nodes": cz.nodes,
            "edges": cz.edges,
            "capacity": cz.capacity,
            "reserved_by": cz.reserved_by,
        })

    validation_issues = graph.validate()

    return {
        "version": graph.version,
        "is_valid": len(validation_issues) == 0,
        "validation_issues": validation_issues,
        "nodes": nodes,
        "edges": edges,
        "conflict_zones": conflict_zones,
    }


@router.get("/validate")
@router.post("/validate")
async def validate_path_graph(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Explicit endpoint verifying complete reachability and directionality."""
    graph = _get_graph()
    issues = graph.validate()
    return {
        "is_valid": len(issues) == 0,
        "status": "PASS" if not issues else "FAIL",
        "node_count": len(graph.nodes),
        "edge_count": len(graph.edges),
        "issues": issues,
    }


class UpdateEdgeRequest(BaseModel):
    speed_mm_s: Optional[float] = Field(None, gt=0, le=500, description="Speed in mm/s (0 < speed <= 500)")
    capacity_boxes: Optional[int] = Field(None, ge=1, le=10, description="Capacity in boxes (1 to 10)")
    length_mm: Optional[float] = Field(None, gt=0, le=2000, description="Edge length in mm")


class CreateEdgeRequest(BaseModel):
    edge_id: str
    from_node: str
    to_node: str
    speed_mm_s: float = Field(50.0, gt=0, le=500)
    capacity_boxes: int = Field(1, ge=1, le=10)
    length_mm: float = Field(50.0, gt=0, le=2000)
    edge_type: str = "branch"


@router.post("/edges")
async def create_edge(
    req: CreateEdgeRequest,
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Add a new edge to the live production path graph (Admin only)."""
    graph = _get_graph()

    if req.edge_id in graph.edges:
        raise HTTPException(status_code=400, detail=f"Edge '{req.edge_id}' already exists")
    if req.from_node not in graph.nodes:
        raise HTTPException(status_code=400, detail=f"from_node '{req.from_node}' does not exist")
    if req.to_node not in graph.nodes:
        raise HTTPException(status_code=400, detail=f"to_node '{req.to_node}' does not exist")

    edge_type_map = {
        "main_conveyor": EdgeType.MAIN_CONVEYOR,
        "branch": EdgeType.BRANCH,
        "return": EdgeType.RETURN,
        "transfer": EdgeType.TRANSFER,
    }
    etype = edge_type_map.get(req.edge_type.lower(), EdgeType.MAIN_CONVEYOR)

    edge = PathEdge(
        edge_id=req.edge_id,
        from_node=req.from_node,
        to_node=req.to_node,
        edge_type=etype,
        length_mm=req.length_mm,
        speed_mm_per_s=req.speed_mm_s,
        capacity=req.capacity_boxes,
        provenance="USER_EDIT",
    )
    graph.add_edge(edge)

    # Validate reachability
    issues = graph.validate()
    if issues:
        graph.remove_edge(req.edge_id)
        raise HTTPException(status_code=400, detail=f"Cannot add edge: Topological validation failed: {issues}")

    _persist_custom_edges(graph)
    return {"status": "ok", "edge_id": req.edge_id}


@router.delete("/edges/{edge_id}")
async def delete_edge(
    edge_id: str,
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Remove an edge from the live production path graph (Admin only)."""
    graph = _get_graph()
    if edge_id not in graph.edges:
        raise HTTPException(status_code=404, detail=f"Edge '{edge_id}' not found")

    removed_edge = graph.edges[edge_id]
    graph.remove_edge(edge_id)

    # Check if deletion breaks critical reachability
    issues = graph.validate()
    if issues:
        # Rollback deletion
        graph.add_edge(removed_edge)
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete critical edge '{edge_id}': Reachability check failed: {issues}"
        )

    _persist_custom_edges(graph)
    return {"status": "ok", "deleted_edge_id": edge_id}


@router.put("/edges/{edge_id}")
async def update_edge(
    edge_id: str,
    req: UpdateEdgeRequest,
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Update an edge's speed, capacity, or length in the live path graph (Admin only)."""
    graph = _get_graph()
    if edge_id not in graph.edges:
        raise HTTPException(status_code=404, detail=f"Edge '{edge_id}' not found")

    edge = graph.edges[edge_id]
    old_speed = edge.speed_mm_per_s
    old_capacity = edge.capacity
    old_length = edge.length_mm

    if req.speed_mm_s is not None:
        edge.speed_mm_per_s = req.speed_mm_s
    if req.capacity_boxes is not None:
        edge.capacity = req.capacity_boxes
    if req.length_mm is not None:
        edge.length_mm = req.length_mm

    issues = graph.validate()
    if issues:
        edge.speed_mm_per_s = old_speed
        edge.capacity = old_capacity
        edge.length_mm = old_length
        raise HTTPException(status_code=400, detail=f"Update rejected: Validation failed: {issues}")

    _persist_custom_edges(graph)
    return {"status": "ok", "edge_id": edge_id, "applied": req.model_dump(exclude_none=True)}
