"""Inventory and Hoppers API routes — uses shared orchestrator ledger singleton."""
from __future__ import annotations

import json
from pathlib import Path
from fastapi import APIRouter, Depends

from ...security import require_roles
from ...orchestrator.instance import get_orchestrator

from ...inventory.models import (
    HopperConfig,
    Product,
    TOTAL_INITIAL_BALLS,
    TOTAL_HOPPERS,
)

router = APIRouter(prefix="/inventory", tags=["inventory"])

# Hopper config list (used only for display metadata; source of truth is orchestrator.ledger)
_hopper_configs: list[HopperConfig] = []

cad_mapping_path = Path("cad/cad_mapping.json")
if cad_mapping_path.exists():
    try:
        data = json.loads(cad_mapping_path.read_text())
        for h in data.get("primary_hoppers", []):
            _hopper_configs.append(
                HopperConfig(
                    hopper_id=h["hopper_id"],
                    line=h["line"],
                    position=h["position"],
                    product=Product[h["product"]],
                    capacity=h["capacity"],
                    cad_component_id=h["component_id"]
                )
            )
    except Exception:
        pass

if not _hopper_configs:
    # Default 3 lines x 4 products = 12 hoppers
    for line in (1, 2, 3):
        for pos, prod in [(1, Product.P1), (2, Product.P2), (3, Product.P3), (4, Product.P4)]:
            _hopper_configs.append(
                HopperConfig(
                    hopper_id=f"hopper-L{line}-P{pos}",
                    line=line,
                    position=pos,
                    product=prod
                )
            )


def _get_ledger():
    """Always return the orchestrator's shared singleton ledger."""
    return get_orchestrator().ledger


@router.get("/summary")
async def get_inventory_summary(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    ledger = _get_ledger()
    counts = ledger.count_by_state()
    return {
        "total_balls": TOTAL_INITIAL_BALLS,
        "total_hoppers": TOTAL_HOPPERS,
        "conservation_verified": ledger.verify_conservation(),
        "state_counts": {s.value: c for s, c in counts.items()},
        "product_availability": {
            p.value: ledger.count_available_by_product(p) for p in Product
        }
    }


@router.get("/hoppers")
async def list_hoppers(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> list[dict]:
    ledger = _get_ledger()
    result = []
    for h in _hopper_configs:
        avail = len(ledger.available_in_hopper(h.hopper_id))
        result.append({
            "hopper_id": h.hopper_id,
            "line": h.line,
            "position": h.position,
            "product": h.product.value,
            "capacity": h.capacity,
            "available_balls": avail,
            "cad_component_id": h.cad_component_id
        })
    return result
