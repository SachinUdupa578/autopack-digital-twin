"""Shared Plan Assembly, Path-Timing Estimation & Causal Health Trajectory Builder.

Used by both RuleBasedAgent and RLAgent to convert their chosen line/feed/speed
strategies into complete, validated CandidatePlanSpec objects with exact route edges,
reservations, and Part 3 causal degradation predictions.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

from ..inventory.models import PRODUCT_TO_POSITION, Product
from ..simulation.conveyor.path_graph import ProductionPathGraph, build_designed_path_graph
from ..simulation.health.degradation import (
    AssetGroundTruth,
    get_health_calibration,
    predict_asset_degradation,
)
from .plan_contracts import (
    AssetTrajectoryPrediction,
    BatchBaselineSnapshot,
    CandidatePlanSpec,
    FeedAllocationSpec,
    OrderAllocationSpec,
    PlanningOrderSpec,
    compute_canonical_plan_signature,
)


def is_asset_available_in_baseline(
    baseline: BatchBaselineSnapshot,
    asset_id: str,
    avoid_assets: Optional[Set[str]] = None,
) -> Tuple[bool, Optional[str]]:
    if avoid_assets and asset_id in avoid_assets:
        return False, "avoided_by_error_history_constraint"
    ast = baseline.asset_states.get(asset_id)
    if not ast:
        return False, "missing_asset_state"
    if ast.get("protected_stopped"):
        return False, "protected_stopped"
    if ast.get("motor_unavailable"):
        return False, "motor_unavailable"
    if ast.get("chute_blocked"):
        return False, "chute_blocked"
    if ast.get("jam_active"):
        return False, "jam_active"
    if ast.get("latched_critical_metrics"):
        return False, "latched_critical"
    fstate = ast.get("fault_state")
    if fstate in ("PROTECTED_STOP", "UNAVAILABLE", "RESTORED_PENDING_APPROVAL"):
        return False, f"fault_state_{fstate}"
    if fstate == "CRITICAL" and ast.get("asset_type") in ("production_conveyor", "transfer_branch", "main_conveyor"):
        return False, "fault_state_CRITICAL"
    if ast.get("sensor_condition") in ("TRIPPED", "PROTECTED_STOP"):
        return False, f"sensor_{ast.get('sensor_condition')}"
    return True, None


def is_line_unavailable_in_baseline(
    baseline: BatchBaselineSnapshot,
    line: int,
    avoid_assets: Optional[Set[str]] = None,
) -> bool:
    """Return True if a line is unavailable due to baseline mask or line-level conveyor/branch faults."""
    if line in baseline.unavailable_lines:
        return True
    pc_ok, _ = is_asset_available_in_baseline(baseline, f"L{line}_PRODUCT_CONVEYOR", avoid_assets)
    br_ok, _ = is_asset_available_in_baseline(baseline, f"L{line}_BOX_BRANCH", avoid_assets)
    return not (pc_ok and br_ok)


def get_feed_availability_matrix(
    baseline: BatchBaselineSnapshot,
    avoid_assets: Optional[Set[str]] = None,
) -> Dict[Tuple[int, str], Tuple[bool, int, Optional[str]]]:
    """Return {(line, product): (eligible, available_balls, reason)} from baseline."""
    matrix: Dict[Tuple[int, str], Tuple[bool, int, Optional[str]]] = {}
    mc_ok, mc_reason = is_asset_available_in_baseline(baseline, "MAIN_BOX_CONVEYOR", avoid_assets)
    for line in (1, 2, 3):
        pc_ok, pc_reason = is_asset_available_in_baseline(baseline, f"L{line}_PRODUCT_CONVEYOR", avoid_assets)
        br_ok, br_reason = is_asset_available_in_baseline(baseline, f"L{line}_BOX_BRANCH", avoid_assets)
        line_ok = (line not in baseline.unavailable_lines) and mc_ok and pc_ok and br_ok
        line_reason = mc_reason or pc_reason or br_reason or ("line_unavailable" if line in baseline.unavailable_lines else None)
        for pos in (1, 2, 3, 4):
            sku = f"P{pos}"
            hid = f"hopper-L{line}-{sku}"
            stock = int(baseline.available_hopper_stock.get(hid, 0))
            fid = f"L{line}_{sku}_FEED"
            f_ok, f_reason = is_asset_available_in_baseline(baseline, fid, avoid_assets)
            eligible = line_ok and f_ok and stock > 0
            reason = line_reason or f_reason or ("empty_hopper" if stock <= 0 else None)
            matrix[(line, sku)] = (eligible, stock, reason)
    return matrix


def assemble_candidate_plan(
    baseline: BatchBaselineSnapshot,
    agent_type: str,
    agent_version: str,
    order_feed_choices: Dict[str, List[Tuple[int, str, int]]],
    dispense_rate_balls_per_s: float,
    line_speeds_mm_s: Dict[int, float],
    main_speed_mm_s: float,
    reasoning: str,
    avoid_assets: Optional[Set[str]] = None,
    rl_action_idx: Optional[int] = None,
    rl_state_vec: Optional[List[float]] = None,
) -> CandidatePlanSpec:
    """Build and validate a complete CandidatePlanSpec from per-order feed choices."""
    now_ms = int(time.time() * 1000)
    plan_id = f"plan-{uuid.uuid4().hex[:12]}"
    cal = get_health_calibration()
    graph: ProductionPathGraph = build_designed_path_graph()

    # Apply planned speeds to temporary graph for exact travel time estimation
    for edge in graph.edges.values():
        if edge.edge_type.value in ("branch", "return"):
            for ln in (1, 2, 3):
                if f"fill-L{ln}" in (edge.from_node, edge.to_node):
                    edge.speed_mm_per_s = max(5.0, float(line_speeds_mm_s.get(ln, 50.0)))
        else:
            edge.speed_mm_per_s = max(5.0, float(main_speed_mm_s))

    issues: List[str] = []
    allocations: List[OrderAllocationSpec] = []
    stock_remaining = dict(baseline.available_hopper_stock)
    unavail_lines = set(baseline.unavailable_lines)

    # Identify all currently unavailable assets for signature context
    unavail_assets: List[str] = []
    for aid, ast in baseline.asset_states.items():
        ok, _ = is_asset_available_in_baseline(baseline, aid, avoid_assets)
        if not ok:
            unavail_assets.append(aid)

    free_boxes = list(baseline.free_box_ids) or [f"BOX-0{i}" for i in range(1, 7)]
    line_busy_until_s: Dict[int, float] = {
        line: float(baseline.active_commitments.get("line_queues", {}).get(line, 0)) * 3.0
        for line in (1, 2, 3)
    }
    asset_run_s: Dict[str, float] = {}
    asset_load_sum: Dict[str, float] = {}

    orders_by_id = {o.order_id: o for o in baseline.orders}
    if not baseline.orders:
        issues.append("Empty batch: cannot schedule zero orders")

    on_time_count = 0
    max_finish_s = 0.0
    required_hoppers: Dict[str, int] = {}

    for idx, ord_spec in enumerate(baseline.orders):
        box_id = free_boxes[idx % len(free_boxes)]
        total_balls = ord_spec.total_balls
        if total_balls > 80:
            issues.append(f"Order {ord_spec.order_id} exceeds 80-ball box capacity ({total_balls})")
        for sku, qty in ord_spec.items.items():
            if int(qty) > 20:
                issues.append(f"Order {ord_spec.order_id} {sku}={qty} exceeds max 20/SKU")

        choices = order_feed_choices.get(ord_spec.order_id, [])
        # Verify requested items match allocated items exactly
        alloc_totals: Dict[str, int] = {}
        feed_specs: List[FeedAllocationSpec] = []
        lines_used: Set[int] = set()

        for line, sku, qty in choices:
            if qty <= 0:
                continue
            pos = PRODUCT_TO_POSITION[Product[sku]]
            fid = f"L{line}_{sku}_FEED"
            hid = f"hopper-L{line}-{sku}"
            f_ok, f_reason = is_asset_available_in_baseline(baseline, fid, avoid_assets)
            pc_ok, pc_reason = is_asset_available_in_baseline(baseline, f"L{line}_PRODUCT_CONVEYOR", avoid_assets)
            br_ok, br_reason = is_asset_available_in_baseline(baseline, f"L{line}_BOX_BRANCH", avoid_assets)
            if not f_ok:
                issues.append(f"{fid} unavailable ({f_reason})")
            if not pc_ok:
                issues.append(f"L{line}_PRODUCT_CONVEYOR unavailable ({pc_reason})")
            if not br_ok:
                issues.append(f"L{line}_BOX_BRANCH unavailable ({br_reason})")
            if line in unavail_lines:
                issues.append(f"Line {line} marked unavailable")

            avail = stock_remaining.get(hid, 0)
            if avail < qty:
                issues.append(f"Insufficient stock in {hid}: need {qty}, available {avail}")
            stock_remaining[hid] = avail - qty
            required_hoppers[hid] = required_hoppers.get(hid, 0) + qty

            disp_s = qty / max(1.0, dispense_rate_balls_per_s)
            health_now = float(baseline.asset_states.get(fid, {}).get("health_score", 100.0))
            feed_specs.append(FeedAllocationSpec(
                feed_asset_id=fid,
                line=line,
                position=pos,
                product=sku,
                quantity=qty,
                dispense_rate_balls_per_s=dispense_rate_balls_per_s,
                predicted_dispense_s=round(disp_s, 3),
                asset_health_at_plan=health_now,
            ))
            alloc_totals[sku] = alloc_totals.get(sku, 0) + qty
            lines_used.add(line)

            asset_run_s[fid] = asset_run_s.get(fid, 0.0) + disp_s
            asset_load_sum[fid] = max(asset_load_sum.get(fid, 0.0), 0.85)

        for sku, req_q in ord_spec.items.items():
            if alloc_totals.get(sku, 0) != int(req_q):
                issues.append(
                    f"Order {ord_spec.order_id} allocation mismatch for {sku}: "
                    f"requested {req_q}, allocated {alloc_totals.get(sku, 0)}"
                )

        line_seq = sorted(lines_used)
        route_edges: List[str] = []
        travel_s = 0.0
        dispense_s_total = sum(f.predicted_dispense_s for f in feed_specs)
        queue_wait_s = 0.0
        start_s = (idx * 0.5)  # Staggered storage exit

        if line_seq:
            curr_node = "node-storage"
            for ln in line_seq:
                target = f"fill-L{ln}"
                seg = graph.find_path(curr_node, target, unavailable_lines=unavail_lines)
                if not seg:
                    issues.append(f"No valid route from {curr_node} to {target}")
                else:
                    route_edges.extend(seg)
                    for eid in seg:
                        travel_s += graph.edges[eid].traverse_time_us / 1_000_000.0
                # Branch & line queue wait estimate
                arrival_s = start_s + travel_s
                if line_busy_until_s[ln] > arrival_s:
                    queue_wait_s += (line_busy_until_s[ln] - arrival_s)
                line_disp_s = sum(f.predicted_dispense_s for f in feed_specs if f.line == ln) + 0.4
                line_busy_until_s[ln] = max(arrival_s, line_busy_until_s[ln]) + line_disp_s

                pc_id = f"L{ln}_PRODUCT_CONVEYOR"
                br_id = f"L{ln}_BOX_BRANCH"
                asset_run_s[pc_id] = asset_run_s.get(pc_id, 0.0) + line_disp_s
                asset_load_sum[pc_id] = max(asset_load_sum.get(pc_id, 0.0), 0.65)
                asset_run_s[br_id] = asset_run_s.get(br_id, 0.0) + 1.5
                asset_load_sum[br_id] = max(asset_load_sum.get(br_id, 0.0), 0.75)

                curr_node = target

            ret_seg = graph.find_path(curr_node, "terminal-sink", unavailable_lines=unavail_lines)
            if not ret_seg:
                issues.append(f"No valid return route from {curr_node} to terminal-sink")
            else:
                route_edges.extend(ret_seg)
                for eid in ret_seg:
                    travel_s += graph.edges[eid].traverse_time_us / 1_000_000.0

        finish_s = start_s + travel_s + dispense_s_total + queue_wait_s
        asset_run_s["MAIN_BOX_CONVEYOR"] = asset_run_s.get("MAIN_BOX_CONVEYOR", 0.0) + travel_s
        asset_load_sum["MAIN_BOX_CONVEYOR"] = max(asset_load_sum.get("MAIN_BOX_CONVEYOR", 0.0), 0.55)

        deadline_s: Optional[float] = None
        if ord_spec.deadline_us > ord_spec.created_at_us:
            deadline_s = max(1.0, (ord_spec.deadline_us - baseline.snapshot_tick_us) / 1_000_000.0)
            meets = finish_s <= deadline_s
        else:
            meets = True

        if meets:
            on_time_count += 1
        max_finish_s = max(max_finish_s, finish_s)

        allocations.append(OrderAllocationSpec(
            order_id=ord_spec.order_id,
            box_id=box_id,
            box_capacity=80,
            items=dict(ord_spec.items),
            feed_assignments=feed_specs,
            line_sequence=line_seq,
            route_edges=route_edges,
            line_conveyor_speeds_mm_s=dict(line_speeds_mm_s),
            expected_start_s=start_s,
            expected_travel_s=travel_s,
            expected_dispense_s=dispense_s_total,
            expected_queue_wait_s=queue_wait_s,
            expected_finish_s=finish_s,
            deadline_s=deadline_s,
            meets_deadline=meets,
        ))

    # Predict asset health & sensor peaks using Part 3 calibrated physics model
    asset_predictions: Dict[str, AssetTrajectoryPrediction] = {}
    for aid, run_s in asset_run_s.items():
        ast = baseline.asset_states.get(aid)
        if not ast:
            continue
        ac = cal.asset_classes[ast["asset_type"]]
        gt_proxy = AssetGroundTruth(
            asset_id=aid,
            asset_type=ast["asset_type"],
            line_number=ast.get("line_number"),
            position_index=ast.get("position_index"),
            product_sku=ast.get("product_sku"),
            ambient_temp_c=float(ast.get("ambient_temp_c", 25.0)),
            temperature_c=float(ast.get("temperature_c", 25.0)),
            vibration_mms=float(ast.get("vibration_mms", 0.05)),
            current_amps=float(ast.get("current_amps", 0.0)),
            health_score=float(ast.get("health_score", 100.0)),
            mechanical_resistance=float(ast.get("mechanical_resistance", 1.0)),
            imbalance_factor=float(ast.get("imbalance_factor", 0.0)),
            cooling_factor=float(ast.get("cooling_factor", 1.0)),
            protected_stopped=bool(ast.get("protected_stopped", False)),
            jam_active=bool(ast.get("jam_active", False)),
            chute_blocked=bool(ast.get("chute_blocked", False)),
            motor_unavailable=bool(ast.get("motor_unavailable", False)),
        )
        spd_factor = 1.0
        if ast["asset_type"] == "hopper_chute_dispenser":
            spd_factor = dispense_rate_balls_per_s / max(1e-6, ac.nominal_speed_or_rate)
        elif ast["asset_type"] == "main_conveyor":
            spd_factor = main_speed_mm_s / max(1e-6, ac.nominal_speed_or_rate)
        elif ast.get("line_number") in line_speeds_mm_s:
            spd_factor = line_speeds_mm_s[int(ast["line_number"])] / max(1e-6, ac.nominal_speed_or_rate)

        pred = predict_asset_degradation(
            gt_proxy,
            duration_s=max(0.5, run_s),
            speed_factor=spd_factor,
            load_ratio=asset_load_sum.get(aid, 0.7),
            duty_cycle=1.0,
            cal_bundle=cal,
        )
        if pred.violates_hard_limit:
            issues.append(f"Predicted hard safety limit violation on {aid}: {pred.limiting_reason}")
        asset_predictions[aid] = AssetTrajectoryPrediction(
            asset_id=aid,
            asset_type=ast["asset_type"],
            model_version=pred.model_version,
            expected_run_s=round(run_s, 3),
            expected_load_ratio=round(asset_load_sum.get(aid, 0.7), 3),
            start_health=pred.start_health,
            predicted_end_health=pred.predicted_end_health,
            predicted_degradation=pred.predicted_degradation,
            peak_temp_c=pred.peak_temp_c,
            peak_vibration_mms=pred.peak_vibration_mms,
            peak_current_amps=pred.peak_current_amps,
            violates_hard_limit=pred.violates_hard_limit,
            limiting_reason=pred.limiting_reason,
        )

    speed_settings = {
        "dispense_rate_balls_per_s": dispense_rate_balls_per_s,
        "main_speed_mm_s": main_speed_mm_s,
        "line_speeds_mm_s": dict(line_speeds_mm_s),
    }
    signature = compute_canonical_plan_signature(allocations, speed_settings, unavail_assets)
    blocked = signature in baseline.blocked_signatures
    block_reason = "Materially equivalent plan permanently blocked by shared error history" if blocked else None

    total_orders = max(1, len(baseline.orders))
    completion_pct = (on_time_count / total_orders) * 100.0
    orders_per_s = len(baseline.orders) / max(0.1, max_finish_s)

    return CandidatePlanSpec(
        plan_id=plan_id,
        batch_id=baseline.batch_id,
        agent_type=agent_type,
        agent_version=agent_version,
        created_at_ms=now_ms,
        baseline_version=baseline.baseline_version,
        baseline_tick_us=baseline.snapshot_tick_us,
        plan_signature=signature,
        orders=list(baseline.orders),
        allocations=allocations,
        asset_predictions=asset_predictions,
        speed_settings=speed_settings,
        predicted_makespan_s=round(max_finish_s, 3),
        predicted_completion_pct=round(completion_pct, 2),
        predicted_on_time_orders=on_time_count,
        predicted_orders_per_s=round(orders_per_s, 4),
        safety_valid=(len(issues) == 0),
        feasibility_issues=issues,
        required_reservations={
            "boxes": [a.box_id for a in allocations],
            "hoppers": required_hoppers,
        },
        blocked_by_history=blocked,
        block_reason=block_reason,
        reasoning=reasoning,
        rl_action_idx=rl_action_idx,
        rl_state_vec=rl_state_vec,
    )
