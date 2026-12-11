"""Typed shared scheduling plan, baseline snapshot, scoring, and canonical signature contracts."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from ..assets.registry import CANONICAL_ASSET_IDS


@dataclass
class PlanningOrderSpec:
    order_id: str
    customer_id: str
    items: Dict[str, int]
    order_type: str = "standard"
    created_at_us: int = 0
    deadline_us: int = 0

    @property
    def total_balls(self) -> int:
        return sum(int(v) for v in self.items.values())

    def to_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "customer_id": self.customer_id,
            "items": dict(self.items),
            "order_type": self.order_type,
            "created_at_us": self.created_at_us,
            "deadline_us": self.deadline_us,
            "total_balls": self.total_balls,
        }


@dataclass
class BatchBaselineSnapshot:
    baseline_version: str
    snapshot_tick_us: int
    captured_at_ms: int
    batch_id: str
    window_start_ms: int
    window_end_ms: int
    orders: List[PlanningOrderSpec]
    available_hopper_stock: Dict[str, int]
    asset_states: Dict[str, Dict[str, Any]]
    conveyor_speeds_mm_s: Dict[str, float]
    dispense_rate_balls_per_s: float
    active_commitments: Dict[str, Any] = field(default_factory=dict)
    free_box_ids: List[str] = field(default_factory=list)
    unavailable_lines: List[int] = field(default_factory=list)
    blocked_signatures: Set[str] = field(default_factory=set)
    blocked_constraints: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "baseline_version": self.baseline_version,
            "snapshot_tick_us": self.snapshot_tick_us,
            "captured_at_ms": self.captured_at_ms,
            "batch_id": self.batch_id,
            "window_start_ms": self.window_start_ms,
            "window_end_ms": self.window_end_ms,
            "orders": [o.to_dict() for o in self.orders],
            "available_hopper_stock": dict(self.available_hopper_stock),
            "asset_states": dict(self.asset_states),
            "conveyor_speeds_mm_s": dict(self.conveyor_speeds_mm_s),
            "dispense_rate_balls_per_s": self.dispense_rate_balls_per_s,
            "active_commitments": dict(self.active_commitments),
            "free_box_ids": list(self.free_box_ids),
            "unavailable_lines": list(self.unavailable_lines),
            "blocked_signatures_count": len(self.blocked_signatures),
            "blocked_constraints": list(self.blocked_constraints),
        }


@dataclass
class FeedAllocationSpec:
    feed_asset_id: str
    line: int
    position: int
    product: str
    quantity: int
    dispense_rate_balls_per_s: float
    predicted_dispense_s: float
    asset_health_at_plan: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class OrderAllocationSpec:
    order_id: str
    box_id: str
    box_capacity: int
    items: Dict[str, int]
    feed_assignments: List[FeedAllocationSpec]
    line_sequence: List[int]
    route_edges: List[str]
    line_conveyor_speeds_mm_s: Dict[int, float]
    expected_start_s: float
    expected_travel_s: float
    expected_dispense_s: float
    expected_queue_wait_s: float
    expected_finish_s: float
    deadline_s: Optional[float]
    meets_deadline: bool

    def to_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "box_id": self.box_id,
            "box_capacity": self.box_capacity,
            "items": dict(self.items),
            "feed_assignments": [f.to_dict() for f in self.feed_assignments],
            "line_sequence": list(self.line_sequence),
            "route_edges": list(self.route_edges),
            "line_conveyor_speeds_mm_s": {str(k): v for k, v in self.line_conveyor_speeds_mm_s.items()},
            "expected_start_s": round(self.expected_start_s, 3),
            "expected_travel_s": round(self.expected_travel_s, 3),
            "expected_dispense_s": round(self.expected_dispense_s, 3),
            "expected_queue_wait_s": round(self.expected_queue_wait_s, 3),
            "expected_finish_s": round(self.expected_finish_s, 3),
            "deadline_s": round(self.deadline_s, 3) if self.deadline_s is not None else None,
            "meets_deadline": self.meets_deadline,
        }


@dataclass
class AssetTrajectoryPrediction:
    asset_id: str
    asset_type: str
    model_version: str
    expected_run_s: float
    expected_load_ratio: float
    start_health: float
    predicted_end_health: float
    predicted_degradation: float
    peak_temp_c: float
    peak_vibration_mms: float
    peak_current_amps: float
    violates_hard_limit: bool
    limiting_reason: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CandidatePlanSpec:
    plan_id: str
    batch_id: str
    agent_type: str  # "Rule-Based Agent" | "RL Agent"
    agent_version: str
    created_at_ms: int
    baseline_version: str
    baseline_tick_us: int
    plan_signature: str
    orders: List[PlanningOrderSpec]
    allocations: List[OrderAllocationSpec]
    asset_predictions: Dict[str, AssetTrajectoryPrediction]
    speed_settings: Dict[str, Any]
    predicted_makespan_s: float
    predicted_completion_pct: float
    predicted_on_time_orders: int
    predicted_orders_per_s: float
    safety_valid: bool
    feasibility_issues: List[str] = field(default_factory=list)
    required_reservations: Dict[str, Any] = field(default_factory=dict)
    blocked_by_history: bool = False
    block_reason: Optional[str] = None
    reasoning: str = ""
    rl_action_idx: Optional[int] = None
    rl_state_vec: Optional[List[float]] = None

    def to_dict(self) -> dict:
        return {
            "plan_id": self.plan_id,
            "batch_id": self.batch_id,
            "agent_type": self.agent_type,
            "agent_version": self.agent_version,
            "created_at_ms": self.created_at_ms,
            "baseline_version": self.baseline_version,
            "baseline_tick_us": self.baseline_tick_us,
            "plan_signature": self.plan_signature,
            "orders": [o.to_dict() for o in self.orders],
            "allocations": [a.to_dict() for a in self.allocations],
            "asset_predictions": {k: v.to_dict() for k, v in self.asset_predictions.items()},
            "speed_settings": dict(self.speed_settings),
            "predicted_makespan_s": round(self.predicted_makespan_s, 3),
            "predicted_completion_pct": round(self.predicted_completion_pct, 2),
            "predicted_on_time_orders": self.predicted_on_time_orders,
            "predicted_orders_per_s": round(self.predicted_orders_per_s, 4),
            "safety_valid": self.safety_valid,
            "feasibility_issues": list(self.feasibility_issues),
            "required_reservations": dict(self.required_reservations),
            "blocked_by_history": self.blocked_by_history,
            "block_reason": self.block_reason,
            "reasoning": self.reasoning,
            "rl_action_idx": self.rl_action_idx,
        }


@dataclass
class PlanScoreBreakdown:
    order_completion_score: float
    health_preservation_score: float
    final_score: float
    completion_fraction: float
    reference_batch_time_s: float
    predicted_batch_completion_time_s: float
    orders_per_second: float
    mean_affected_preservation: float
    worst_affected_preservation: float
    worst_asset_id: Optional[str]
    model_version: str
    weights_version: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TwinEvaluationReport:
    plan_id: str
    agent_type: str
    plan_signature: str
    is_safe: bool
    is_feasible: bool
    safety_violations: List[str]
    predicted_makespan_s: float
    predicted_completion_pct: float
    predicted_on_time_orders: int
    predicted_orders_per_s: float
    asset_predictions: Dict[str, AssetTrajectoryPrediction]
    score_breakdown: PlanScoreBreakdown
    sandbox_steps_executed: int = 0
    evaluated_at_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "plan_id": self.plan_id,
            "agent_type": self.agent_type,
            "plan_signature": self.plan_signature,
            "is_safe": self.is_safe,
            "is_feasible": self.is_feasible,
            "safety_violations": list(self.safety_violations),
            "predicted_makespan_s": round(self.predicted_makespan_s, 3),
            "predicted_completion_pct": round(self.predicted_completion_pct, 2),
            "predicted_on_time_orders": self.predicted_on_time_orders,
            "predicted_orders_per_s": round(self.predicted_orders_per_s, 4),
            "asset_predictions": {k: v.to_dict() for k, v in self.asset_predictions.items()},
            "score_breakdown": self.score_breakdown.to_dict(),
            "sandbox_steps_executed": self.sandbox_steps_executed,
            "evaluated_at_ms": self.evaluated_at_ms,
        }


def compute_canonical_plan_signature(
    allocations: List[OrderAllocationSpec],
    speed_settings: Dict[str, Any],
    unavailable_assets: Optional[List[str]] = None,
) -> str:
    """Deterministic canonical signature matching materially equivalent scheduling decisions.

    Covers:
    - Order workload shape (sorted SKU counts) -> feed assignments (feed_asset_id, product, quantity)
    - Box sequential line_sequence & route_edges
    - Speed settings (dispense_rate, line conveyor speeds rounded to 0.5)
    - Relevant unavailable asset context

    Avoids superficial plan_id/timestamp strings and avoids blanket-blocking a line
    when allocations, speeds, route sequences, or workload context differ materially.
    """
    canonical_orders = []
    for alloc in allocations:
        sku_profile = sorted((k, int(v)) for k, v in alloc.items.items() if int(v) > 0)
        feeds = sorted(
            (
                f.feed_asset_id,
                f.product,
                int(f.quantity),
                round(float(f.dispense_rate_balls_per_s), 1),
            )
            for f in alloc.feed_assignments
        )
        canonical_orders.append({
            "sku_profile": sku_profile,
            "line_sequence": list(alloc.line_sequence),
            "route_edges": list(alloc.route_edges),
            "feeds": feeds,
        })
    canonical_orders.sort(key=lambda x: (str(x["sku_profile"]), str(x["line_sequence"]), str(x["feeds"])))

    line_speeds = speed_settings.get("line_speeds_mm_s", {})
    norm_speeds = {
        "dispense_rate": round(float(speed_settings.get("dispense_rate_balls_per_s", 10.0)), 1),
        "main_speed": round(float(speed_settings.get("main_speed_mm_s", 50.0)), 1),
        "line_speeds": {str(k): round(float(v), 1) for k, v in sorted(line_speeds.items(), key=lambda kv: str(kv[0]))},
    }

    payload = {
        "schema": "canon-sig-v1",
        "orders": canonical_orders,
        "speeds": norm_speeds,
        "unavailable_assets": sorted(set(unavailable_assets or [])),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def capture_batch_baseline_snapshot(
    orchestrator: Any,
    batch_id: str,
    orders: List[PlanningOrderSpec],
    window_start_ms: int = 0,
    window_end_ms: int = 0,
    blocked_signatures: Optional[Set[str]] = None,
    blocked_constraints: Optional[List[Dict[str, Any]]] = None,
    ingestion_service: Optional[Any] = None,
) -> BatchBaselineSnapshot:
    """Capture an immutable baseline snapshot from live orchestrator + observed telemetry."""
    now_ms = int(time.time() * 1000)
    tick_us = orchestrator.sim.sim_tick_us

    # Available hopper stock (exact ledger availability)
    hopper_stock: Dict[str, int] = {}
    for line in (1, 2, 3):
        for pos in (1, 2, 3, 4):
            hid = f"hopper-L{line}-P{pos}"
            hopper_stock[hid] = len(orchestrator.ledger.available_in_hopper(hid))

    # Asset states: prefer sensor-observed twin estimates if ingestion provided, overlaid with operational protection
    obs_assets: Dict[str, Any] = {}
    if ingestion_service is not None:
        try:
            obs_assets = ingestion_service.twin_state(orchestrator=orchestrator).get("assets", {})
        except Exception:
            obs_assets = {}

    asset_states: Dict[str, Dict[str, Any]] = {}
    for aid in CANONICAL_ASSET_IDS:
        gt = orchestrator.asset_states.get(aid)
        twin_a = obs_assets.get(aid, {})
        if gt is not None:
            asset_states[aid] = {
                "asset_id": aid,
                "asset_type": gt.asset_type,
                "line_number": gt.line_number,
                "position_index": gt.position_index,
                "product_sku": gt.product_sku,
                "health_score": float(gt.health_score),
                "temperature_c": float(twin_a.get("temperature_c") if twin_a.get("temperature_c") is not None else gt.temperature_c),
                "vibration_mms": float(twin_a.get("vibration_mms") if twin_a.get("vibration_mms") is not None else gt.vibration_mms),
                "current_amps": float(twin_a.get("current_amps") if twin_a.get("current_amps") is not None else gt.current_amps),
                "ambient_temp_c": float(gt.ambient_temp_c),
                "mechanical_resistance": float(gt.mechanical_resistance),
                "imbalance_factor": float(gt.imbalance_factor),
                "cooling_factor": float(gt.cooling_factor),
                "fault_state": gt.fault_state,
                "protected_stopped": bool(gt.protected_stopped),
                "jam_active": bool(gt.jam_active),
                "chute_blocked": bool(gt.chute_blocked),
                "motor_unavailable": bool(gt.motor_unavailable),
                "latched_critical_metrics": dict(gt.latched_critical_metrics),
                "sensor_condition": twin_a.get("condition", "HEALTHY"),
            }

    from ..orchestrator.models import BoxState
    free_boxes = [
        bid for bid, b in sorted(orchestrator.boxes.items())
        if b.state == BoxState.STORAGE
    ]
    busy_boxes = [
        {
            "box_id": b.box_id,
            "state": b.state.value if hasattr(b.state, "value") else str(b.state),
            "order_id": b.assigned_order_id,
            "current_node": b.current_node,
            "assigned_lines": list(b.assigned_lines),
        }
        for b in orchestrator.boxes.values()
        if b.state != BoxState.STORAGE
    ]
    line_queues = {
        line: sum(1 for b in orchestrator.boxes.values() if b.state != BoxState.STORAGE and line in b.assigned_lines)
        for line in (1, 2, 3)
    }

    unavail_lines = sorted(orchestrator._get_unavailable_lines())
    speeds = {
        eid: float(edge.speed_mm_per_s)
        for eid, edge in orchestrator.graph.edges.items()
    }
    baseline_ver = f"snap-{tick_us}-{uuid.uuid4().hex[:8]}"

    return BatchBaselineSnapshot(
        baseline_version=baseline_ver,
        snapshot_tick_us=tick_us,
        captured_at_ms=now_ms,
        batch_id=batch_id,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        orders=list(orders),
        available_hopper_stock=hopper_stock,
        asset_states=asset_states,
        conveyor_speeds_mm_s=speeds,
        dispense_rate_balls_per_s=float(orchestrator.dispense_rate_balls_per_s),
        active_commitments={
            "active_orders_count": sum(1 for o in orchestrator.orders.values() if o.state not in ("COMPLETED", "CANCELLED")),
            "pending_batches_count": len(orchestrator.pending_batches),
            "busy_boxes": busy_boxes,
            "line_queues": line_queues,
        },
        free_box_ids=free_boxes,
        unavailable_lines=unavail_lines,
        blocked_signatures=set(blocked_signatures or set()),
        blocked_constraints=list(blocked_constraints or []),
    )
