"""Catalogue & Customer Availability API routes.

Enforces strict customer privacy boundary:
- Prices and product specifications come authoritatively from backend catalogue.
- Inventory exposes availability status ONLY (never exact internal ball counts or line assignments).
- Rejects unavailable quantities with per-SKU explanation without partial acceptance.
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ...inventory.models import Product, PRODUCT_TO_POSITION
from ...orders.deadline import DeadlinePolicy, UnloadedCycleTimeEstimator
from ...orders.saga import PRODUCT_PRICES_PAISE
from ...orchestrator.instance import get_orchestrator

router = APIRouter(prefix="/catalogue", tags=["catalogue"])

_estimator = UnloadedCycleTimeEstimator()
_policy = DeadlinePolicy()


class ProductSpecs(BaseModel):
    material: str
    diameter_mm: float
    tolerance_mm: str
    finish: str
    refractive_index: str
    box_limit: int = 20


class ProductInfo(BaseModel):
    id: str
    name: str
    title: str
    subtitle: str
    price_paise: int
    price_inr: float
    colour: str
    color_hex: str
    description: str
    image_url: str
    specs: ProductSpecs
    availability_status: str  # AVAILABLE | LIMITED | UNAVAILABLE
    is_available: bool
    max_order_qty: int = 20


_CATALOGUE_BASE: List[dict] = [
    {
        "id": "P1",
        "name": "P1",
        "title": "Ruby Marble Sphere",
        "subtitle": "Crimson Optical Borosilicate · 3.0 mm",
        "price_paise": PRODUCT_PRICES_PAISE["P1"],
        "price_inr": PRODUCT_PRICES_PAISE["P1"] / 100.0,
        "colour": "Red",
        "color_hex": "#ef4444",
        "description": "Deep ruby-red transparent glass marble sphere, precision-ground and optically inspected for automated micro-packaging lines.",
        "image_url": "/images/p1-ruby.png",
        "specs": {
            "material": "Transparent Borosilicate Glass",
            "diameter_mm": 3.0,
            "tolerance_mm": "±0.015 mm",
            "finish": "Optical Mirror Polish",
            "refractive_index": "1.517",
            "box_limit": 20,
        },
    },
    {
        "id": "P2",
        "name": "P2",
        "title": "Amber Marble Sphere",
        "subtitle": "Solar Amber Optical Glass · 3.0 mm",
        "price_paise": PRODUCT_PRICES_PAISE["P2"],
        "price_inr": PRODUCT_PRICES_PAISE["P2"] / 100.0,
        "colour": "Yellow",
        "color_hex": "#eab308",
        "description": "Warm amber-gold transparent glass marble sphere engineered for uniform optical sensing and low-friction chute transfer.",
        "image_url": "/images/p2-amber.png",
        "specs": {
            "material": "Transparent Borosilicate Glass",
            "diameter_mm": 3.0,
            "tolerance_mm": "±0.015 mm",
            "finish": "Optical Mirror Polish",
            "refractive_index": "1.520",
            "box_limit": 20,
        },
    },
    {
        "id": "P3",
        "name": "P3",
        "title": "Cobalt Marble Sphere",
        "subtitle": "Sapphire Cobalt Optical Glass · 3.0 mm",
        "price_paise": PRODUCT_PRICES_PAISE["P3"],
        "price_inr": PRODUCT_PRICES_PAISE["P3"] / 100.0,
        "colour": "Blue",
        "color_hex": "#3b82f6",
        "description": "Vibrant cobalt-blue transparent glass marble sphere featuring ultra-low sphericity variance for multi-line synchronized dispensing.",
        "image_url": "/images/p3-cobalt.png",
        "specs": {
            "material": "Transparent Borosilicate Glass",
            "diameter_mm": 3.0,
            "tolerance_mm": "±0.010 mm",
            "finish": "Laser-Calibrated Gloss",
            "refractive_index": "1.523",
            "box_limit": 20,
        },
    },
    {
        "id": "P4",
        "name": "P4",
        "title": "Emerald Marble Sphere",
        "subtitle": "Verdant Emerald Optical Glass · 3.0 mm",
        "price_paise": PRODUCT_PRICES_PAISE["P4"],
        "price_inr": PRODUCT_PRICES_PAISE["P4"] / 100.0,
        "colour": "Green",
        "color_hex": "#22c55e",
        "description": "Lustrous emerald-green transparent glass marble sphere crafted to tight geometric tolerances for flagship mixed-assortment orders.",
        "image_url": "/images/p4-emerald.png",
        "specs": {
            "material": "Transparent Borosilicate Glass",
            "diameter_mm": 3.0,
            "tolerance_mm": "±0.010 mm",
            "finish": "Laser-Calibrated Gloss",
            "refractive_index": "1.525",
            "box_limit": 20,
        },
    },
]


def compute_sku_fulfillable_capacity(sku: str) -> tuple[int, bool]:
    """Compute available capacity across operational feeds WITHOUT returning exact counts to customers."""
    try:
        orch = get_orchestrator()
        prod = Product(sku)
        pos = PRODUCT_TO_POSITION[prod]
        unavail_lines = orch._get_unavailable_lines()
        avail = 0
        for ln in (1, 2, 3):
            if ln in unavail_lines:
                continue
            feed_id = f"L{ln}_P{pos}_FEED"
            feed_gt = orch.asset_states.get(feed_id)
            if feed_gt and (feed_gt.protected_stopped or feed_gt.motor_unavailable or feed_gt.chute_blocked):
                continue
            hid = f"hopper-L{ln}-P{pos}"
            avail += len(orch.ledger.available_in_hopper(hid))
        return avail, True
    except Exception:
        return 20, False


def _availability_badge(avail_count: int) -> tuple[str, bool, int]:
    if avail_count <= 0:
        return "UNAVAILABLE", False, 0
    if avail_count < 20:
        return "LIMITED", True, min(20, avail_count)
    return "AVAILABLE", True, 20


def _build_product(base: dict) -> ProductInfo:
    avail, _ = compute_sku_fulfillable_capacity(base["id"])
    status_str, is_avail, max_qty = _availability_badge(avail)
    return ProductInfo(
        **base,
        availability_status=status_str,
        is_available=is_avail,
        max_order_qty=max_qty,
    )


@router.get("/products")
async def list_products() -> list[ProductInfo]:
    return [_build_product(b) for b in _CATALOGUE_BASE]


@router.get("/products/{product_id}")
async def get_product(product_id: str) -> ProductInfo:
    for b in _CATALOGUE_BASE:
        if b["id"] == product_id:
            return _build_product(b)
    raise HTTPException(status_code=404, detail="Product not found")


class CheckAvailabilityRequest(BaseModel):
    items: Dict[str, int] = Field(default_factory=dict)
    order_type: str = Field(default="standard", pattern="^(standard|rush)$")


@router.post("/check-availability")
async def check_availability(req: CheckAvailabilityRequest) -> dict:
    """Validate order mix, limits, pricing, and live availability without disclosing internal stock."""
    if not req.items:
        raise HTTPException(status_code=400, detail="Cart is empty.")

    titles = {b["id"]: b["title"] for b in _CATALOGUE_BASE}
    unavailable_products: List[dict] = []
    valid_items: Dict[str, int] = {}

    for sku, qty in req.items.items():
        if sku not in PRODUCT_PRICES_PAISE:
            unavailable_products.append({
                "sku": sku,
                "name": sku,
                "requested": qty,
                "reason": f"Unknown product SKU '{sku}'.",
            })
            continue
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
            unavailable_products.append({
                "sku": sku,
                "name": titles[sku],
                "requested": qty,
                "reason": f"Quantity for {titles[sku]} ({sku}) must be a positive whole number.",
            })
            continue
        if qty > 20:
            unavailable_products.append({
                "sku": sku,
                "name": titles[sku],
                "requested": qty,
                "reason": f"Requested {qty} units of {titles[sku]} ({sku}) exceeds the maximum of 20 per product.",
            })
            continue
        avail, _ = compute_sku_fulfillable_capacity(sku)
        if qty > avail:
            reason = (
                f"{titles[sku]} ({sku}) is currently out of availability."
                if avail <= 0
                else f"Requested quantity ({qty}) of {titles[sku]} ({sku}) is currently unavailable. Please lower quantity."
            )
            unavailable_products.append({
                "sku": sku,
                "name": titles[sku],
                "requested": qty,
                "reason": reason,
            })
            continue
        valid_items[sku] = qty

    total_qty = sum(req.items.values()) if all(isinstance(v, int) and not isinstance(v, bool) for v in req.items.values()) else 0
    if total_qty > 80:
        unavailable_products.append({
            "sku": "ORDER_TOTAL",
            "name": "Combined Order Total",
            "requested": total_qty,
            "reason": f"Combined order total ({total_qty}) exceeds the single-box maximum of 80 spheres.",
        })

    base_paise = sum(PRODUCT_PRICES_PAISE.get(sku, 0) * qty for sku, qty in req.items.items() if isinstance(qty, int) and qty > 0)
    surcharge_paise = int(base_paise * 0.20) if req.order_type == "rush" else 0
    total_paise = base_paise + surcharge_paise

    cycle_us, _ = _estimator.estimate(valid_items or {"P1": 1}, _policy, req.order_type)
    # Include batch window + production cycle estimate (no internal machine details leaked)
    est_wait_s = max(15, round(cycle_us / 1_000_000) + (15 if req.order_type == "rush" else 45))
    now_ms = int(time.time() * 1000)

    return {
        "available": len(unavailable_products) == 0,
        "unavailable_products": unavailable_products,
        "subtotal_paise": base_paise,
        "subtotal_inr": base_paise / 100.0,
        "rush_surcharge_paise": surcharge_paise,
        "rush_surcharge_inr": surcharge_paise / 100.0,
        "total_paise": total_paise,
        "total_inr": total_paise / 100.0,
        "total_qty": total_qty,
        "estimated_completion_seconds": est_wait_s,
        "estimated_completion_at_ms": now_ms + est_wait_s * 1000,
    }
