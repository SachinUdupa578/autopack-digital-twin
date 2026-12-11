"""Production Orchestrator Engine.

Wires accepted customer orders to the deterministic integer event engine,
manages the 6-box fleet (capacity 80 balls each), routes along the ProductionPathGraph
with bidirectional branches, enforces conflict-zone & node reservations without collisions
or deadlocks, actuates dispensers, tracks motor heating, enforces strict inventory conservation,
and completes orders at the terminal sink.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from typing import Dict, List, Optional, Tuple, Any, Set

from ..simulation.engine.events import (
    SimulationEngine, Event, EventPriority
)
from ..simulation.conveyor.path_graph import (
    ProductionPathGraph, build_designed_path_graph, NodeType, EdgeType
)
from ..simulation.thermal.engine import (
    ThermalParams, ThermalState, advance_thermal
)
from ..inventory.models import (
    InventoryLedger, HopperConfig, Product, BallState, BallTransitInfo,
    PRODUCT_TO_POSITION, POSITION_TO_PRODUCT, make_hopper_id
)
from ..config.physical_baseline import get_physical_baseline
from ..agents.rule_based.agent import (
    RuleBasedAgent, AgentObservation, LineObservation, AgentAction
)
from .models import (
    ProductionBox, ProductionBatch, OrchestratorOrder, BoxState, BatchState
)
from .persistence import (
    persist_order_delivery_sync,
    save_simulation_checkpoint_sync,
    load_simulation_checkpoint_sync,
)
from ..assets.registry import resolve_asset_id
from ..simulation.health.degradation import (
    AssetGroundTruth,
    create_initial_asset_states,
    get_health_calibration,
    step_asset_physics,
    summarize_fleet_health,
)

logger = logging.getLogger(__name__)

_BASELINE = get_physical_baseline()
BOX_CAPACITY = _BASELINE.box_capacity
BOX_FLEET_SIZE = _BASELINE.box_fleet_size
NOMINAL_DISPENSE_RATE_BALLS_PER_S = 10
MICROSECONDS_PER_BALL = int(1_000_000 / NOMINAL_DISPENSE_RATE_BALLS_PER_S)  # 100,000 µs (0.1s per ball)
STORAGE_COORD = _BASELINE.storage_coord_mm


class ProductionOrchestrator:
    """Central authoritative production orchestrator implementing Part 2 requirements."""

    def __init__(
        self,
        sim_engine: Optional[SimulationEngine] = None,
        path_graph: Optional[ProductionPathGraph] = None,
        inventory_ledger: Optional[InventoryLedger] = None,
        db_path: Optional[str] = None,
    ) -> None:
        self.db_path = db_path
        self.sim = sim_engine or SimulationEngine()
        self.graph = path_graph or build_designed_path_graph()
        self.ledger = inventory_ledger or self._build_default_ledger()

        # Box fleet: exactly 6 boxes of 80-ball capacity.
        # All 6 start visually overlapping at exact common storage coordinates (-10, -39, 30).
        self.boxes: Dict[str, ProductionBox] = {
            f"BOX-0{i+1}": ProductionBox(
                box_id=f"BOX-0{i+1}",
                capacity=BOX_CAPACITY,
                current_node="node-storage",
                state=BoxState.STORAGE,
                x_mm=STORAGE_COORD[0],
                y_mm=STORAGE_COORD[1],
                z_mm=STORAGE_COORD[2],
            )
            for i in range(BOX_FLEET_SIZE)
        }

        # Thermal state for the 3 production lines (PC1, PC2, PC3)
        self.thermal_params = ThermalParams(tau_us=300_000_000, delta_t_max_mdeg=60_000)
        self.thermal_states: Dict[int, ThermalState] = {
            line: ThermalState(
                motor_id=f"PC{line}",
                t_motor_mdeg=25_000,
                t_ambient_mdeg=25_000,
                duty_ppm=0,
                last_tick_us=0,
            )
            for line in (1, 2, 3)
        }

        # Active scheduler
        self.rule_agent = RuleBasedAgent()
        self.rl_agent: Optional[Any] = None
        self.active_agent_type: str = "rule_based"

        # Tracking orders, batches, completion records, and event log
        self.orders: Dict[str, OrchestratorOrder] = {}
        self.pending_batches: List[ProductionBatch] = []
        self.completed_records: List[Dict[str, Any]] = []
        self.event_log: List[Dict[str, Any]] = []
        self._emitted_event_keys: Set[str] = set()
        self.unavailable_lines: Set[int] = set()

        # Configurable operating condition parameters
        self.dispense_rate_balls_per_s: float = float(NOMINAL_DISPENSE_RATE_BALLS_PER_S)
        self.microseconds_per_ball: int = MICROSECONDS_PER_BALL
        self.nominal_conveyor_speed_mm_s: float = 50.0
        self.line_conveyor_speeds_mm_s: Dict[int, float] = {1: 50.0, 2: 50.0, 3: 50.0}
        self.main_conveyor_speed_mm_s: float = 60.0
        self.ambient_temp_c: float = 25.0

        # Part 4: preplanned allocations from MainAgent & batch outcome tracking
        self._planned_allocations: Dict[str, Dict[str, Any]] = {}
        self._coordinator_batches: Dict[str, Dict[str, Any]] = {}
        self._batch_completion_callbacks: List[Any] = []

        # Authoritative ground-truth physical/health states for the 19 monitored asset groups
        self.asset_states: Dict[str, AssetGroundTruth] = create_initial_asset_states(
            ambient_temp_c=self.ambient_temp_c,
            hopper_capacity=_BASELINE.hopper_capacity,
        )
        self.protection_events: List[Dict[str, Any]] = []
        self._active_dispensers: Dict[str, int] = {}  # feed_asset_id -> last active tick_us
        self._last_physics_tick_us: int = 0
        self._active_live_scenario: Optional[Dict[str, Any]] = None

        # Register event handlers with the integer event engine
        self._register_event_handlers()

    def _build_default_ledger(self) -> InventoryLedger:
        ledger = InventoryLedger()
        configs = []
        for line in (1, 2, 3):
            for pos in (1, 2, 3, 4):
                prod = POSITION_TO_PRODUCT[pos]
                configs.append(HopperConfig(f"hopper-L{line}-P{pos}", line, pos, prod))
        ledger.receive_opening_stock("OPENING_STOCK_BASELINE", configs, tick_us=0)
        return ledger

    def _register_event_handlers(self) -> None:
        self.sim.register_handler("ORCHESTRATOR_DISPATCH_BATCH", self._handle_dispatch_batch)
        self.sim.register_handler("BOX_MOVE_STEP", self._handle_box_move_step)
        self.sim.register_handler("BOX_RETRY_MOVE", self._handle_box_retry_move)
        self.sim.register_handler("BOX_ARRIVE_NODE", self._handle_box_arrive_node)
        self.sim.register_handler("DISPENSE_BALL_STEP", self._handle_dispense_ball_step)
        self.sim.register_handler("BALL_BELT_ARRIVAL", self._handle_ball_belt_arrival)
        self.sim.register_handler("BALL_BOX_TRANSFER", self._handle_ball_box_transfer)
        self.sim.register_handler("DISPENSE_FINISH", self._handle_dispense_finish)
        self.sim.register_handler("BOX_RETURN_SINK", self._handle_box_return_sink)

    def _record_event(
        self,
        event_type: str,
        entity: str,
        payload: Dict[str, Any],
        order_id: Optional[str] = None,
        batch_id: Optional[str] = None,
        box_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> None:
        if idempotency_key and idempotency_key in self._emitted_event_keys:
            return
        if idempotency_key:
            self._emitted_event_keys.add(idempotency_key)
        entry = {
            "event_id": f"evt-{uuid.uuid4().hex[:12]}",
            "event_type": event_type,
            "timestamp_us": self.sim.sim_tick_us,
            "entity": entity,
            "source": "production_orchestrator",
            "order_id": order_id,
            "batch_id": batch_id,
            "box_id": box_id,
            "idempotency_key": idempotency_key or f"{event_type}:{entity}:{self.sim.sim_tick_us}",
            "payload": payload,
        }
        self.event_log.append(entry)
        if len(self.event_log) > 2000:
            self.event_log = self.event_log[-1000:]

    def submit_order(
        self,
        order_id: str,
        customer_id: str,
        items: Dict[str, int],
        order_type: str = "standard",
        deadline_us: int = 0,
    ) -> OrchestratorOrder:
        """Submit an accepted customer order (max 80 balls, max 20 per SKU).
        
        Uses 1 box per order.
        """
        if order_id in self.orders:
            return self.orders[order_id]

        order = OrchestratorOrder(
            order_id=order_id,
            customer_id=customer_id,
            requested_items=dict(items),
            order_type=order_type,
            created_at_us=self.sim.sim_tick_us,
            deadline_us=deadline_us,
        )

        # Single batch per order (80-ball box capacity)
        batch = ProductionBatch(
            batch_id=f"batch-{order_id}",
            order_id=order_id,
            batch_index=1,
            total_loads=1,
            items_to_fill=dict(items),
            state=BatchState.PENDING,
        )
        order.batches.append(batch)
        self.pending_batches.append(batch)
        self.orders[order_id] = order

        # Schedule immediate orchestrator evaluation
        self.sim.schedule(
            tick_us=self.sim.sim_tick_us,
            priority=EventPriority.AGENT_DECISION,
            event_type="ORCHESTRATOR_DISPATCH_BATCH",
            payload={"order_id": order_id},
        )
        return order

    def _get_storage_box(self) -> Optional[ProductionBox]:
        """Find an idle box in common storage ready for dispatch."""
        for b in self.boxes.values():
            if b.state == BoxState.STORAGE:
                return b
        return None

    def _get_unavailable_lines(self) -> Set[int]:
        unavail = set(self.unavailable_lines)
        bad_states = ("CRITICAL", "PROTECTED_STOP", "UNAVAILABLE", "RESTORED_PENDING_APPROVAL")
        for line in (1, 2, 3):
            if self.thermal_states[line].tripped:
                unavail.add(line)
            pc = self.asset_states.get(f"L{line}_PRODUCT_CONVEYOR")
            br = self.asset_states.get(f"L{line}_BOX_BRANCH")
            if pc and (
                pc.protected_stopped
                or pc.motor_unavailable
                or pc.jam_active
                or bool(pc.latched_critical_metrics)
                or pc.fault_state in bad_states
            ):
                unavail.add(line)
            if br and (
                br.protected_stopped
                or br.motor_unavailable
                or br.jam_active
                or bool(br.latched_critical_metrics)
                or br.fault_state in bad_states
            ):
                unavail.add(line)
        return unavail

    def _build_line_observations(self) -> Dict[int, LineObservation]:
        obs = {}
        unavail = self._get_unavailable_lines()
        for line in (1, 2, 3):
            # Thermal advance
            t_state = self.thermal_states[line]
            advanced = advance_thermal(t_state, self.thermal_params, self.sim.sim_tick_us)
            self.thermal_states[line] = advanced

            # Queue length: boxes currently targeting or at this line
            q_len = sum(1 for b in self.boxes.values() if line in b.assigned_lines and b.state != BoxState.STORAGE)

            # Minimum available balls in hoppers for this line
            min_hopper = 294
            for pos in (1, 2, 3, 4):
                hid = f"hopper-L{line}-P{pos}"
                avail = len(self.ledger.available_in_hopper(hid))
                min_hopper = min(min_hopper, avail)

            is_eligible = (line not in unavail) and (not advanced.tripped)
            obs[line] = LineObservation(
                line=line,
                eligible=is_eligible,
                conveyor_state="running" if is_eligible else "fault",
                motor_temp_mdeg=advanced.t_motor_mdeg,
                motor_temp_fresh=True,
                motor_temp_confidence=1.0,
                hopper_level=min_hopper,
                hopper_level_fresh=True,
                hopper_level_confidence=1.0,
                derating=advanced.derated,
                queue_length=q_len,
            )
        return obs

    def _schedule_dispatch_once(self, tick_us: int) -> None:
        """Schedule ORCHESTRATOR_DISPATCH_BATCH at tick_us if not already queued at that tick."""
        for ev in self.sim._queue:
            if ev.event_type == "ORCHESTRATOR_DISPATCH_BATCH" and ev.tick_us == tick_us:
                return
        self.sim.schedule(
            tick_us=tick_us,
            priority=EventPriority.AGENT_DECISION,
            event_type="ORCHESTRATOR_DISPATCH_BATCH",
            payload={},
        )

    def _is_branch_free(self, line: int) -> bool:
        cz = self.graph.conflict_zones.get(f"CZ_BRANCH_{line}")
        return cz is None or cz.reserved_by is None

    def _try_reserve_planned_batch(
        self,
        batch: ProductionBatch,
        order: OrchestratorOrder,
        planned: Dict[str, Any],
        unavail: Set[int],
    ) -> Optional[Tuple[Dict[int, Dict[str, int]], List[str], List[int]]]:
        """Attempt to reserve balls according to MainAgent's pre-planned allocation."""
        res: Dict[str, List[str]] = {}
        reserved_balls = []
        plan_ok = True
        for fa in planned.get("feed_assignments", []):
            ln = int(fa["line"])
            sku = str(fa["product"])
            qty = int(fa["quantity"])
            if qty <= 0:
                continue
            pos = PRODUCT_TO_POSITION[Product[sku]]
            fid = f"L{ln}_P{pos}_FEED"
            fgt = self.asset_states.get(fid)
            if ln in unavail or (fgt and (fgt.protected_stopped or fgt.motor_unavailable or fgt.chute_blocked)):
                plan_ok = False
                break
            hid = make_hopper_id(ln, pos)
            avail_balls = self.ledger.available_in_hopper(hid)
            if len(avail_balls) < qty:
                plan_ok = False
                break
            chosen = avail_balls[:qty]
            res.setdefault(hid, []).extend([b.ball_id for b in chosen])
            reserved_balls.extend(chosen)

        if not plan_ok or not res:
            return None

        res_id = f"res-{batch.batch_id}"
        for b in reserved_balls:
            b.state = BallState.RESERVED
            b.reservation_id = res_id
            b.order_id = order.order_id
            b.updated_at_us = self.sim.sim_tick_us

        line_allocs: Dict[int, Dict[str, int]] = {}
        allocated_ball_ids: List[str] = []
        for hid, bids in res.items():
            parts = hid.split("-")
            line_num = int(parts[1][1:])
            pos_num = int(parts[2][1:])
            prod_str = f"P{pos_num}"
            line_allocs.setdefault(line_num, {})[prod_str] = len(bids)
            allocated_ball_ids.extend(bids)

        lines_seq = [int(ln) for ln in planned.get("line_sequence", []) if int(ln) in line_allocs]
        for ln in sorted(line_allocs.keys()):
            if ln not in lines_seq:
                lines_seq.append(ln)
        return line_allocs, allocated_ball_ids, lines_seq

    def _try_reserve_dynamic_batch(
        self,
        batch: ProductionBatch,
        order: OrchestratorOrder,
        unavail: Set[int],
    ) -> Optional[Tuple[Dict[int, Dict[str, int]], List[str], List[int], bool]]:
        """Evaluate active scheduler and reserve stock across eligible lines, preferring idle branches."""
        line_obs = self._build_line_observations()
        eligibility_mask = {
            line: (line not in unavail and not self.thermal_states[line].tripped)
            for line in (1, 2, 3)
        }
        any_line_operational = any(eligibility_mask.values())
        if not any_line_operational:
            return None

        first_prod = next(iter(batch.items_to_fill.keys()), "P1")
        max_sku_qty = max((int(q) for q in batch.items_to_fill.values()), default=0)
        agent_obs = AgentObservation(
            order_id=order.order_id,
            product=first_prod,
            candidate_batch=max_sku_qty,
            reservation_count=sum(batch.items_to_fill.values()),
            deadline_remaining_us=max(0, order.deadline_us - self.sim.deadline_tick_us),
            is_rush=(order.order_type == "rush"),
            line_observations=line_obs,
            eligibility_mask=eligibility_mask,
            observation_tick_us=self.sim.sim_tick_us,
        )
        if self.active_agent_type == "rl_agent":
            if self.rl_agent is None:
                from ..agents.rl_agent.inference import RLAgent
                self.rl_agent = RLAgent()
            decision = self.rl_agent.decide(agent_obs, tick_us=self.sim.sim_tick_us)
        else:
            decision = self.rule_agent.decide(agent_obs, tick_us=self.sim.sim_tick_us)

        if decision.action == AgentAction.DEFER or decision.selected_line is None:
            preferred_line = next(l for l in (1, 2, 3) if eligibility_mask.get(l, False))
        else:
            preferred_line = decision.selected_line

        dedup_eligible: List[int] = []
        for l in (preferred_line, 1, 2, 3):
            if eligibility_mask.get(l, False) and l not in dedup_eligible:
                dedup_eligible.append(l)

        # Prefer currently free branches first so idle healthy lines never wait behind a busy line
        idle_first = [l for l in dedup_eligible if self._is_branch_free(l)]
        busy_rest = [l for l in dedup_eligible if not self._is_branch_free(l)]
        ordered_eligible = idle_first + busy_rest

        items_by_prod = {Product[p]: q for p, q in batch.items_to_fill.items()}
        res = self._reserve_across_eligible_lines(
            reservation_id=f"res-{batch.batch_id}",
            order_id=order.order_id,
            items=items_by_prod,
            ordered_lines=ordered_eligible,
            tick_us=self.sim.sim_tick_us,
        )
        if not res:
            return None

        line_allocs: Dict[int, Dict[str, int]] = {}
        allocated_ball_ids: List[str] = []
        for hid, bids in res.items():
            parts = hid.split("-")
            line_num = int(parts[1][1:])
            pos_num = int(parts[2][1:])
            prod_str = f"P{pos_num}"
            line_allocs.setdefault(line_num, {})[prod_str] = len(bids)
            allocated_ball_ids.extend(bids)

        # Start on an idle allocated line first when multi-line order spans busy+idle lines
        lines_seq = sorted(line_allocs.keys(), key=lambda ln: (0 if self._is_branch_free(ln) else 1, ln))
        return line_allocs, allocated_ball_ids, lines_seq, any_line_operational

    def _handle_dispatch_batch(self, event: Event, engine: SimulationEngine) -> None:
        """Evaluate pending batches, reserve stock, plan lines, and dispatch box from storage."""
        if not self.pending_batches:
            return

        default_box = self._get_storage_box()
        if not default_box:
            # All 6 boxes busy outside storage, wait and re-check when a box returns
            return

        # Check storage exit clearance (boxes must exit one at a time cleanly)
        if not self.graph.reserve_zone("CZ_STORAGE_EXIT", default_box.box_id):
            self._schedule_dispatch_once(self.sim.sim_tick_us + 250_000)
            return

        unavail = self._get_unavailable_lines()
        any_line_operational = any(
            ln not in unavail and not self.thermal_states[ln].tripped
            for ln in (1, 2, 3)
        )

        chosen_idx: Optional[int] = None
        chosen_batch: Optional[ProductionBatch] = None
        chosen_order: Optional[OrchestratorOrder] = None
        chosen_box: ProductionBox = default_box
        chosen_line_allocs: Dict[int, Dict[str, int]] = {}
        chosen_ball_ids: List[str] = []
        chosen_lines_seq: List[int] = []
        saw_branch_busy = False

        # Scan pending_batches in order so one batch waiting on a busy line never HoL-blocks
        # subsequent batches destined for idle healthy lines.
        for idx, candidate_batch in enumerate(self.pending_batches):
            candidate_order = self.orders.get(candidate_batch.order_id)
            if not candidate_order or candidate_order.state in ("COMPLETED", "CANCELLED"):
                continue

            planned = self._planned_allocations.get(candidate_order.order_id)
            reserved_tuple: Optional[Tuple[Dict[int, Dict[str, int]], List[str], List[int]]] = None

            if planned is not None:
                reserved_tuple = self._try_reserve_planned_batch(
                    candidate_batch, candidate_order, planned, unavail
                )
                if reserved_tuple is None:
                    # Stale pre-plan (e.g., line faulted before dispatch); fall back dynamically
                    self._planned_allocations.pop(candidate_order.order_id, None)
                    planned = None

            if reserved_tuple is None:
                dyn = self._try_reserve_dynamic_batch(candidate_batch, candidate_order, unavail)
                if dyn is None:
                    continue
                reserved_tuple = (dyn[0], dyn[1], dyn[2])

            line_allocs, allocated_ball_ids, lines_seq = reserved_tuple
            first_line = lines_seq[0]

            target_box = default_box
            if planned is not None:
                pref_box_id = planned.get("box_id")
                if pref_box_id and pref_box_id in self.boxes and self.boxes[pref_box_id].state == BoxState.STORAGE:
                    target_box = self.boxes[pref_box_id]

            # Pre-check if first target branch is free (prevent blocking jct-branch-L1 if line is busy)
            if not self.graph.reserve_zone(f"CZ_BRANCH_{first_line}", target_box.box_id):
                self.ledger.rollback_reservation(f"res-{candidate_batch.batch_id}", self.sim.sim_tick_us)
                saw_branch_busy = True
                continue

            # Swap CZ_STORAGE_EXIT to target_box if MainAgent requested a specific storage box
            if target_box.box_id != default_box.box_id:
                self.graph.release_zone("CZ_STORAGE_EXIT", default_box.box_id)
                if not self.graph.reserve_zone("CZ_STORAGE_EXIT", target_box.box_id):
                    self.graph.release_zone(f"CZ_BRANCH_{first_line}", target_box.box_id)
                    self.ledger.rollback_reservation(f"res-{candidate_batch.batch_id}", self.sim.sim_tick_us)
                    self._schedule_dispatch_once(self.sim.sim_tick_us + 250_000)
                    return

            chosen_idx = idx
            chosen_batch = candidate_batch
            chosen_order = candidate_order
            chosen_box = target_box
            chosen_line_allocs = line_allocs
            chosen_ball_ids = allocated_ball_ids
            chosen_lines_seq = lines_seq
            break

        if chosen_idx is None or chosen_batch is None or chosen_order is None:
            self.graph.release_zone("CZ_STORAGE_EXIT", default_box.box_id)
            if not any_line_operational or saw_branch_busy:
                self._schedule_dispatch_once(self.sim.sim_tick_us + 250_000)
            return

        batch = chosen_batch
        order = chosen_order
        box = chosen_box
        line_allocs = chosen_line_allocs
        allocated_ball_ids = chosen_ball_ids
        lines_seq = chosen_lines_seq
        first_line = lines_seq[0]

        batch.line_allocations = line_allocs
        batch.lines_sequence = lines_seq
        batch.allocated_ball_ids = allocated_ball_ids
        batch.state = BatchState.ALLOCATED
        batch.box_id = box.box_id
        batch.start_tick_us = self.sim.sim_tick_us

        # Assign box
        box.state = BoxState.DISPATCHED
        box.assigned_order_id = order.order_id
        box.assigned_batch_id = batch.batch_id
        box.assigned_lines = lines_seq
        box.current_line_index = 0
        box.balls = []
        order.assigned_box_id = box.box_id
        order.state = "IN_PRODUCTION"

        if self.db_path:
            try:
                now_ms = int(time.time() * 1000)
                conn = sqlite3.connect(self.db_path, timeout=10.0)
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute(
                        """
                        UPDATE orders
                        SET state = 'IN_PRODUCTION',
                            customer_status = 'In Production',
                            box_id = ?,
                            updated_at = ?
                        WHERE id = ? AND state NOT IN ('IN_PRODUCTION', 'COMPLETED', 'CANCELLED')
                        """,
                        (box.box_id, now_ms, order.order_id),
                    )
                    notif_id = f"notif-prod-{order.order_id}"
                    msg = f"Your order {order.order_id} has entered active production."
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO customer_notifications (
                            notification_id, customer_id, order_id, type, title, message, read, created_at
                        ) VALUES (?, ?, ?, 'ORDER_IN_PRODUCTION', 'In Production', ?, 0, ?)
                        """,
                        (notif_id, order.customer_id, order.order_id, msg, now_ms),
                    )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO outbox (id, event_type, aggregate_id, payload_json, state, attempts, created_at)
                        VALUES (?, 'ORDER_STATUS_CHANGED', ?, ?, 'PENDING', 0, ?)
                        """,
                        (
                            f"evt_ord_prod_{order.order_id}",
                            order.order_id,
                            json.dumps({
                                "order_id": order.order_id,
                                "customer_id": order.customer_id,
                                "state": "IN_PRODUCTION",
                                "customer_status": "In Production",
                                "updated_at": now_ms,
                            }),
                            now_ms,
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()
            except Exception as exc:
                logger.warning(f"Failed syncing IN_PRODUCTION status for {order.order_id}: {exc}")

        self.pending_batches.pop(chosen_idx)

        self._record_event(
            "BOX_RELEASED",
            entity=box.box_id,
            payload={"lines_sequence": lines_seq, "items": batch.items_to_fill},
            order_id=order.order_id,
            batch_id=batch.batch_id,
            box_id=box.box_id,
            idempotency_key=f"release:{batch.batch_id}:{box.box_id}",
        )

        target_station = f"fill-L{first_line}"
        path = self.graph.find_path("node-storage", target_station, unavailable_lines=unavail)
        if not path:
            path = ["e-storage-L1", f"e-br{first_line}-enter"]

        self._start_box_path(box, path, target_node=target_station)

    def _reserve_across_eligible_lines(
        self,
        reservation_id: str,
        order_id: str,
        items: Dict[Product, int],
        ordered_lines: List[int],
        tick_us: int,
    ) -> Optional[Dict[str, List[str]]]:
        """Atomic multi-SKU reservation restricted to eligible (non-faulted) lines."""
        tentative_allocations: Dict[str, List[str]] = {}
        balls_to_reserve = []

        for prod, req_qty in items.items():
            if req_qty <= 0:
                continue
            rem_needed = req_qty
            pos = PRODUCT_TO_POSITION[prod]

            for l in ordered_lines:
                feed_id = f"L{l}_P{pos}_FEED"
                feed_gt = self.asset_states.get(feed_id)
                if feed_gt and (feed_gt.protected_stopped or feed_gt.motor_unavailable or feed_gt.chute_blocked):
                    continue
                hid = make_hopper_id(l, pos)
                avail_balls = self.ledger.available_in_hopper(hid)
                take = min(rem_needed, len(avail_balls))
                if take > 0:
                    selected = avail_balls[:take]
                    tentative_allocations.setdefault(hid, []).extend([b.ball_id for b in selected])
                    balls_to_reserve.extend(selected)
                    rem_needed -= take
                if rem_needed == 0:
                    break

            if rem_needed > 0:
                return None

        for b in balls_to_reserve:
            b.state = BallState.RESERVED
            b.reservation_id = reservation_id
            b.order_id = order_id
            b.updated_at_us = tick_us

        return tentative_allocations

    def _start_box_path(self, box: ProductionBox, edge_ids: List[str], target_node: str) -> None:
        """Advance box along next edge in path, enforcing node/edge/branch reservations."""
        if not edge_ids:
            self.sim.schedule(
                tick_us=self.sim.sim_tick_us,
                priority=EventPriority.CONVEYOR_MOVEMENT,
                event_type="BOX_ARRIVE_NODE",
                payload={"box_id": box.box_id, "node_id": target_node},
            )
            return

        edge_id = edge_ids[0]
        edge = self.graph.edges.get(edge_id)
        if not edge:
            return

        # Shared route / branch protection check
        if edge.edge_type == EdgeType.MAIN_CONVEYOR:
            mc_gt = self.asset_states.get("MAIN_BOX_CONVEYOR")
            if mc_gt and (mc_gt.protected_stopped or mc_gt.jam_active or mc_gt.motor_unavailable):
                self._schedule_retry_move(box, edge_ids, target_node)
                return
        elif edge.edge_type in (EdgeType.BRANCH, EdgeType.RETURN):
            br_line = None
            for cand in (edge.to_node, edge.from_node):
                if cand.startswith("fill-L"):
                    br_line = int(cand.replace("fill-L", ""))
                    break
            if br_line is not None:
                br_gt = self.asset_states.get(f"L{br_line}_BOX_BRANCH")
                if br_gt and (br_gt.protected_stopped or br_gt.jam_active or br_gt.motor_unavailable):
                    self._schedule_retry_move(box, edge_ids, target_node)
                    return

        # Reserve target node and edge before moving onto it (collision prevention)
        to_node_id = edge.to_node
        acquired_branch_cz: Optional[str] = None
        if to_node_id.startswith("fill-L"):
            line_k = int(to_node_id.replace("fill-L", ""))
            cz_id = f"CZ_BRANCH_{line_k}"
            cz = self.graph.conflict_zones.get(cz_id)
            was_mine = cz is not None and cz.reserved_by == box.box_id
            if not self.graph.reserve_zone(cz_id, box.box_id):
                self._schedule_retry_move(box, edge_ids, target_node)
                return
            if not was_mine:
                acquired_branch_cz = cz_id
        elif (
            to_node_id.startswith("jct-branch-L")
            and len(edge_ids) >= 2
            and edge_ids[1].startswith("e-br")
            and edge_ids[1].endswith("-enter")
        ):
            # Pre-reserve target branch before occupying its junction so a box inside fill-Lk
            # can never deadlock trying to return onto jct-branch-Lk.
            line_k = int(to_node_id.replace("jct-branch-L", ""))
            cz_id = f"CZ_BRANCH_{line_k}"
            cz = self.graph.conflict_zones.get(cz_id)
            was_mine = cz is not None and cz.reserved_by == box.box_id
            if not self.graph.reserve_zone(cz_id, box.box_id):
                self._schedule_retry_move(box, edge_ids, target_node)
                return
            if not was_mine:
                acquired_branch_cz = cz_id

        if not self.graph.reserve_node(to_node_id, box.box_id):
            if acquired_branch_cz:
                self.graph.release_zone(acquired_branch_cz, box.box_id)
            self._schedule_retry_move(box, edge_ids, target_node)
            return

        if not self.graph.reserve_edge(edge_id, box.box_id):
            self.graph.release_node(to_node_id, box.box_id)
            if acquired_branch_cz:
                self.graph.release_zone(acquired_branch_cz, box.box_id)
            self._schedule_retry_move(box, edge_ids, target_node)
            return

        # Release previous node once we cleanly enter the outgoing edge
        if box.current_node != "node-storage":
            self.graph.release_node(box.current_node, box.box_id)

        traverse_us = edge.traverse_time_us
        box.current_edge = edge_id
        box.edge_from_node = edge.from_node
        box.edge_to_node = edge.to_node
        box.edge_start_tick_us = self.sim.sim_tick_us
        box.edge_duration_us = traverse_us
        box.pending_edges = list(edge_ids[1:])
        box.pending_target_node = target_node

        if "return" in edge_id:
            box.state = BoxState.BRANCH_RETURN
        elif "enter" in edge_id:
            box.state = BoxState.BRANCH_ENTRY
        else:
            box.state = BoxState.IN_TRANSIT

        self._record_event(
            "EDGE_ENTERED",
            entity=edge_id,
            payload={"from_node": edge.from_node, "to_node": edge.to_node},
            order_id=box.assigned_order_id,
            batch_id=box.assigned_batch_id,
            box_id=box.box_id,
        )

        self.sim.schedule(
            tick_us=self.sim.sim_tick_us + traverse_us,
            priority=EventPriority.CONVEYOR_MOVEMENT,
            event_type="BOX_MOVE_STEP",
            payload={
                "box_id": box.box_id,
                "edge_id": edge_id,
                "remaining_edges": edge_ids[1:],
                "target_node": target_node,
            },
        )

    def _schedule_retry_move(self, box: ProductionBox, edge_ids: List[str], target_node: str) -> None:
        box.pending_edges = list(edge_ids)
        box.pending_target_node = target_node
        self.sim.schedule(
            tick_us=self.sim.sim_tick_us + 250_000,
            priority=EventPriority.CONVEYOR_MOVEMENT,
            event_type="BOX_RETRY_MOVE",
            payload={"box_id": box.box_id, "edges": edge_ids, "target_node": target_node},
        )

    def _handle_box_retry_move(self, event: Event, engine: SimulationEngine) -> None:
        payload = event.payload
        box = self.boxes.get(payload["box_id"])
        if not box or box.state == BoxState.STORAGE:
            return
        self._start_box_path(box, payload["edges"], payload["target_node"])

    def _handle_box_move_step(self, event: Event, engine: SimulationEngine) -> None:
        payload = event.payload
        box = self.boxes[payload["box_id"]]
        completed_edge_id = payload.get("edge_id")
        remaining = payload["remaining_edges"]
        target = payload["target_node"]

        if completed_edge_id:
            self.graph.release_edge(completed_edge_id, box.box_id)
            edge_obj = self.graph.edges.get(completed_edge_id)
            if edge_obj:
                arrived_node = self.graph.nodes.get(edge_obj.to_node)
                if arrived_node:
                    box.current_node = arrived_node.node_id
                    box.x_mm = arrived_node.x_mm
                    box.y_mm = arrived_node.y_mm
                    box.z_mm = arrived_node.z_mm

                # Release storage exit zone once past storage edge and wake next waiting order
                if completed_edge_id == "e-storage-L1":
                    self.graph.release_zone("CZ_STORAGE_EXIT", box.box_id)
                    if self.pending_batches and self._get_storage_box() is not None:
                        self._schedule_dispatch_once(self.sim.sim_tick_us)

                # Release branch conflict zone once box has reversed back onto junction
                if "return" in completed_edge_id and edge_obj.from_node.startswith("fill-L"):
                    line_k = int(edge_obj.from_node.replace("fill-L", ""))
                    self.graph.release_zone(f"CZ_BRANCH_{line_k}", box.box_id)
                    self._record_event(
                        "BRANCH_EXIT",
                        entity=f"BR{line_k}",
                        payload={"junction": edge_obj.to_node},
                        order_id=box.assigned_order_id,
                        batch_id=box.assigned_batch_id,
                        box_id=box.box_id,
                    )
                    if self.pending_batches and self._get_storage_box() is not None:
                        self._schedule_dispatch_once(self.sim.sim_tick_us)

        box.current_edge = None
        box.edge_from_node = None
        box.edge_to_node = None
        box.edge_start_tick_us = 0
        box.edge_duration_us = 0

        if remaining:
            self._start_box_path(box, remaining, target)
        else:
            box.current_node = target
            box.pending_edges = []
            box.pending_target_node = None
            node = self.graph.nodes.get(target)
            if node:
                box.x_mm = node.x_mm
                box.y_mm = node.y_mm
                box.z_mm = node.z_mm

            self.sim.schedule(
                tick_us=self.sim.sim_tick_us,
                priority=EventPriority.CONVEYOR_MOVEMENT,
                event_type="BOX_ARRIVE_NODE",
                payload={"box_id": box.box_id, "node_id": target},
            )

    def _handle_box_arrive_node(self, event: Event, engine: SimulationEngine) -> None:
        payload = event.payload
        box = self.boxes[payload["box_id"]]
        node_id = payload["node_id"]

        if node_id == "terminal-sink":
            self._handle_box_arrive_sink(box)
            return

        batch = next((b for o in self.orders.values() for b in o.batches if b.batch_id == box.assigned_batch_id), None)
        if not batch:
            box.state = BoxState.STORAGE
            return

        if node_id.startswith("fill-L"):
            line = int(node_id.replace("fill-L", ""))

            # Containment check: ensure box is aligned at filling station
            if box.current_node != node_id:
                logger.warning(f"Safety hold: box {box.box_id} misaligned at {node_id}")
                return

            box.state = BoxState.FILLING
            batch.state = BatchState.FILLING

            self._record_event(
                "STATION_ARRIVAL",
                entity=node_id,
                payload={"line": line},
                order_id=box.assigned_order_id,
                batch_id=batch.batch_id,
                box_id=box.box_id,
            )

            items_this_line = batch.line_allocations.get(line, {})
            prod_to_dispense = None
            for p, req_count in items_this_line.items():
                in_box_count = sum(
                    1 for bid in box.balls
                    if self.ledger._balls[bid].product.value == p
                    and self.ledger._balls[bid].original_hopper_id.startswith(f"hopper-L{line}-")
                )
                in_transit_count = sum(
                    1 for tr in self.ledger._active_transits.values()
                    if tr.box_id == box.box_id
                    and tr.line == line
                    and self.ledger._balls[tr.ball_id].product.value == p
                )
                accounted_count = in_box_count + in_transit_count
                if accounted_count < req_count:
                    prod_to_dispense = (p, req_count - accounted_count)
                    break

            if prod_to_dispense:
                if box.is_full:
                    logger.warning(f"Safety hold: box {box.box_id} already at full capacity ({box.capacity}) at {node_id}")
                    return
                prod_str, rem_for_prod = prod_to_dispense
                pos = PRODUCT_TO_POSITION[Product[prod_str]]

                # Safety guard: do not dispense if line or specific feed is tripped/protected/unavailable
                feed_id = f"L{line}_P{pos}_FEED"
                feed_gt = self.asset_states.get(feed_id)
                pc_gt = self.asset_states.get(f"L{line}_PRODUCT_CONVEYOR")
                if (
                    self.thermal_states[line].tripped
                    or line in self.unavailable_lines
                    or (feed_gt and (feed_gt.protected_stopped or feed_gt.motor_unavailable or feed_gt.chute_blocked))
                    or (pc_gt and (pc_gt.protected_stopped or pc_gt.motor_unavailable or pc_gt.jam_active))
                ):
                    logger.warning(f"Safety hold: Line {line} or feed {feed_id} protected/unavailable, holding dispenser")
                    return

                self._active_dispensers[feed_id] = self.sim.sim_tick_us
                t_state = self.thermal_states[line]
                self.thermal_states[line] = advance_thermal(
                    t_state, self.thermal_params, self.sim.sim_tick_us, new_duty_ppm=1_000_000
                )

                self._record_event(
                    "DISPENSER_START",
                    entity=feed_id,
                    payload={"product": prod_str, "quantity": rem_for_prod},
                    order_id=box.assigned_order_id,
                    batch_id=batch.batch_id,
                    box_id=box.box_id,
                )

                self.sim.schedule(
                    tick_us=self.sim.sim_tick_us + self.microseconds_per_ball,
                    priority=EventPriority.DISPENSER,
                    event_type="DISPENSE_BALL_STEP",
                    payload={
                        "box_id": box.box_id,
                        "batch_id": batch.batch_id,
                        "line": line,
                        "position": pos,
                        "product": prod_str,
                        "remaining_at_station": rem_for_prod,
                    },
                )
            else:
                # Wait for any balls still traveling along the shared line belt into this box before departing
                pending_tr = [
                    tr for tr in self.ledger._active_transits.values()
                    if tr.box_id == box.box_id and tr.line == line
                ]
                if pending_tr:
                    max_end_us = max(tr.start_tick_us + tr.duration_us for tr in pending_tr)
                    self.sim.schedule(
                        tick_us=max(self.sim.sim_tick_us + 50_000, max_end_us + 50_000),
                        priority=EventPriority.BALL_TRANSFER,
                        event_type="BOX_ARRIVE_NODE",
                        payload={"box_id": box.box_id, "node_id": f"fill-L{line}"},
                    )
                    return

                # Line allocation complete! Turn off motor duty
                t_state = self.thermal_states[line]
                self.thermal_states[line] = advance_thermal(
                    t_state, self.thermal_params, self.sim.sim_tick_us, new_duty_ppm=0
                )

                self._record_event(
                    "LINE_ALLOCATION_COMPLETE",
                    entity=f"LINE_{line}",
                    payload={"box_fill_count": box.fill_count},
                    order_id=box.assigned_order_id,
                    batch_id=batch.batch_id,
                    box_id=box.box_id,
                )

                box.state = BoxState.BRANCH_RETURN
                box.current_line_index += 1
                unavail = self._get_unavailable_lines()
                if box.current_line_index < len(box.assigned_lines):
                    next_line = box.assigned_lines[box.current_line_index]
                    next_target = f"fill-L{next_line}"
                    path = self.graph.find_path(node_id, next_target, unavailable_lines=unavail)
                    self._start_box_path(box, path or [], target_node=next_target)
                else:
                    path = self.graph.find_path(node_id, "terminal-sink", unavailable_lines=unavail)
                    self._start_box_path(box, path or [], target_node="terminal-sink")

    def _handle_dispense_ball_step(self, event: Event, engine: SimulationEngine) -> None:
        payload = event.payload
        box = self.boxes[payload["box_id"]]
        batch_id = payload["batch_id"]
        line = payload["line"]
        pos = payload["position"]
        prod_str = payload["product"]
        rem = payload["remaining_at_station"]

        feed_id = f"L{line}_P{pos}_FEED"
        feed_gt = self.asset_states.get(feed_id)
        pc_gt = self.asset_states.get(f"L{line}_PRODUCT_CONVEYOR")

        if box.is_full and box.state == BoxState.FILLING and box.current_node == f"fill-L{line}":
            self._active_dispensers.pop(feed_id, None)
            self.sim.schedule(
                tick_us=self.sim.sim_tick_us + 50_000,
                priority=EventPriority.BALL_TRANSFER,
                event_type="BOX_ARRIVE_NODE",
                payload={"box_id": box.box_id, "node_id": f"fill-L{line}"},
            )
            return

        # Safety / Containment guard: require box aligned at filling station, not full, line & feed operational
        if (
            box.state != BoxState.FILLING
            or box.current_node != f"fill-L{line}"
            or box.is_full
            or self.thermal_states[line].tripped
            or line in self.unavailable_lines
            or (feed_gt and (feed_gt.protected_stopped or feed_gt.motor_unavailable or feed_gt.chute_blocked))
            or (pc_gt and (pc_gt.protected_stopped or pc_gt.motor_unavailable or pc_gt.jam_active))
        ):
            self._active_dispensers.pop(feed_id, None)
            t_state = self.thermal_states[line]
            self.thermal_states[line] = advance_thermal(
                t_state, self.thermal_params, self.sim.sim_tick_us, new_duty_ppm=0
            )
            return

        self._active_dispensers[feed_id] = self.sim.sim_tick_us
        hid = make_hopper_id(line, pos)
        reserved_balls = [
            b for b in self.ledger._balls.values()
            if b.current_location == hid and b.state == BallState.RESERVED and b.order_id == box.assigned_order_id
        ]

        if reserved_balls:
            ball = reserved_balls[0]
            line_spd = self.line_conveyor_speeds_mm_s.get(line, self.nominal_conveyor_speed_mm_s)
            x_start = _BASELINE.hopper_x_mm.get(pos, 0.0)
            belt_dist_mm = max(10.0, _BASELINE.production_discharge_x_mm - x_start)
            transit_us = max(
                550_000,
                int((belt_dist_mm / max(10.0, float(line_spd))) * 1_000_000) + 250_000,
            )
            self.ledger.dispatch_ball_to_transfer(
                ball_id=ball.ball_id,
                box_id=box.box_id,
                line=line,
                position=pos,
                tick_us=self.sim.sim_tick_us,
                transit_duration_us=transit_us,
            )
            if feed_gt:
                feed_gt.dispensed_count += 1
                if not feed_gt.misfeed_active:
                    feed_gt.optical_count += 1
            if pc_gt:
                pc_gt.optical_count += 1

            self._record_event(
                "BALL_RELEASED",
                entity=hid,
                payload={"ball_id": ball.ball_id, "product": prod_str, "line": line, "position": pos},
                order_id=box.assigned_order_id,
                batch_id=batch_id,
                box_id=box.box_id,
                idempotency_key=f"release-ball:{ball.ball_id}",
            )

            self.sim.schedule(
                tick_us=self.sim.sim_tick_us + transit_us,
                priority=EventPriority.BALL_TRANSFER,
                event_type="BALL_BOX_TRANSFER",
                payload={
                    "box_id": box.box_id,
                    "ball_id": ball.ball_id,
                    "batch_id": batch_id,
                    "line": line,
                },
            )

        rem -= 1
        if rem > 0:
            self.sim.schedule(
                tick_us=self.sim.sim_tick_us + self.microseconds_per_ball,
                priority=EventPriority.DISPENSER,
                event_type="DISPENSE_BALL_STEP",
                payload={
                    "box_id": box.box_id,
                    "batch_id": batch_id,
                    "line": line,
                    "position": pos,
                    "product": prod_str,
                    "remaining_at_station": rem,
                },
            )
        else:
            self._active_dispensers.pop(feed_id, None)
            # Evaluate next SKU on this line (or wait for last ball transit before departure)
            self.sim.schedule(
                tick_us=self.sim.sim_tick_us + max(50_000, self.microseconds_per_ball),
                priority=EventPriority.BALL_TRANSFER,
                event_type="BOX_ARRIVE_NODE",
                payload={"box_id": box.box_id, "node_id": f"fill-L{line}"},
            )

    def _handle_ball_belt_arrival(self, event: Event, engine: SimulationEngine) -> None:
        pass

    def _handle_ball_box_transfer(self, event: Event, engine: SimulationEngine) -> None:
        payload = event.payload
        box = self.boxes[payload["box_id"]]
        ball_id = payload["ball_id"]
        batch_id = payload["batch_id"]

        # Idempotency guard: never add the same ball twice
        if ball_id in box.balls:
            return

        # Containment check: only transfer if box is at the filling station
        if box.state != BoxState.FILLING or box.is_full:
            return

        self.ledger.confirm_ball_transfer_to_box(
            ball_id=ball_id,
            box_id=box.box_id,
            tick_us=self.sim.sim_tick_us,
        )
        box.balls.append(ball_id)
        batch = next((b for o in self.orders.values() for b in o.batches if b.batch_id == batch_id), None)
        if batch and ball_id not in batch.filled_ball_ids:
            batch.filled_ball_ids.append(ball_id)

        self._record_event(
            "BALL_BOX_TRANSFER",
            entity=box.box_id,
            payload={"ball_id": ball_id, "fill_count": box.fill_count},
            order_id=box.assigned_order_id,
            batch_id=batch_id,
            box_id=box.box_id,
            idempotency_key=f"transfer-ball:{ball_id}:{box.box_id}",
        )

    def _handle_dispense_finish(self, event: Event, engine: SimulationEngine) -> None:
        pass

    def _handle_box_return_sink(self, event: Event, engine: SimulationEngine) -> None:
        pass

    def _handle_box_arrive_sink(self, box: ProductionBox) -> None:
        """Completed box reached terminal endpoint on main conveyor.
        
        Backend verifies order contents match requested quantities,
        records completion, removes delivered balls from active scene/WIP,
        marks order COMPLETED, and resets empty box instantly to common storage coordinates.
        """
        batch = next((b for o in self.orders.values() for b in o.batches if b.batch_id == box.assigned_batch_id), None)
        if not batch:
            box.state = BoxState.STORAGE
            self.graph.release_all_for_box(box.box_id)
            return
        order = self.orders.get(batch.order_id)
        if not order:
            box.state = BoxState.STORAGE
            self.graph.release_all_for_box(box.box_id)
            return

        # Idempotency guard: never re-deliver an already completed order
        if order.state == "COMPLETED":
            return

        # Strict completion boundary validation
        if box.fill_count > box.capacity:
            logger.error(f"Order {order.order_id} box {box.box_id} over capacity ({box.fill_count}>{box.capacity})")
            return

        box_contents = box.get_contents_by_sku(self.ledger._balls)
        requested_total = sum(order.requested_items.values())
        actual_total = sum(box_contents.values())
        exact_match = (
            actual_total == requested_total
            and all(box_contents.get(p, 0) == q for p, q in order.requested_items.items())
        )
        if not exact_match:
            logger.error(
                f"Order {order.order_id} quantity mismatch at terminal sink: "
                f"requested {order.requested_items}, got {box_contents}"
            )
            return

        delivered_ids = self.ledger.deliver_box_balls(box.box_id, order.order_id, self.sim.sim_tick_us)

        batch.state = BatchState.COMPLETED
        batch.complete_tick_us = self.sim.sim_tick_us
        order.state = "COMPLETED"
        order.completed_at_us = self.sim.sim_tick_us

        elapsed_s = round((self.sim.sim_tick_us - order.created_at_us) / 1_000_000, 3)
        delivered_filtered = {k: v for k, v in box_contents.items() if v > 0}
        completion_rec = {
            "order_id": order.order_id,
            "customer_id": order.customer_id,
            "box_id": box.box_id,
            "elapsed_s": elapsed_s,
            "product_counts": delivered_filtered,
            "delivered_ball_count": len(delivered_ids),
            "completed_at_us": self.sim.sim_tick_us,
        }
        self.completed_records.append(completion_rec)

        # Persist durable SQLite delivery transaction + outbox events if db_path configured
        if self.db_path:
            persist_order_delivery_sync(
                db_path=self.db_path,
                order_id=order.order_id,
                customer_id=order.customer_id,
                box_id=box.box_id,
                delivered_items=delivered_filtered,
                elapsed_s=elapsed_s,
                sim_completed_at_us=self.sim.sim_tick_us,
            )

        self._record_event(
            "DELIVERY_CONFIRMED",
            entity="terminal-sink",
            payload=completion_rec,
            order_id=order.order_id,
            batch_id=batch.batch_id,
            box_id=box.box_id,
            idempotency_key=f"delivery:{order.order_id}",
        )

        # Instant reset of box to exact common initial storage coordinates
        box.state = BoxState.STORAGE
        box.assigned_order_id = None
        box.assigned_batch_id = None
        box.assigned_lines = []
        box.current_line_index = 0
        box.balls = []
        box.current_node = "node-storage"
        box.current_edge = None
        box.edge_from_node = None
        box.edge_to_node = None
        box.edge_start_tick_us = 0
        box.edge_duration_us = 0
        box.pending_edges = []
        box.pending_target_node = None
        box.x_mm = STORAGE_COORD[0]
        box.y_mm = STORAGE_COORD[1]
        box.z_mm = STORAGE_COORD[2]
        box.rotation_deg = 0.0

        self.graph.release_all_for_box(box.box_id)

        self._record_event(
            "BOX_RESET",
            entity=box.box_id,
            payload={"storage_coord": list(STORAGE_COORD)},
            order_id=order.order_id,
            batch_id=batch.batch_id,
            box_id=box.box_id,
        )

        if self.pending_batches:
            self.sim.schedule(
                tick_us=self.sim.sim_tick_us,
                priority=EventPriority.AGENT_DECISION,
                event_type="ORCHESTRATOR_DISPATCH_BATCH",
                payload={},
            )

        self._check_and_emit_batch_completion(order.order_id)

    def run_until_complete(self, max_ticks_us: int = 120_000_000) -> int:
        """Advance simulation deterministically until all submitted orders finish or max_ticks_us."""
        events_processed = 0
        while self.sim.queue_size() > 0 and self.sim.sim_tick_us <= max_ticks_us:
            event = self.sim.step()
            if event:
                events_processed += 1
                self._sync_and_step_asset_physics()
            if self.orders and all(o.state in ("COMPLETED", "CANCELLED") for o in self.orders.values()):
                break
        self._sync_and_step_asset_physics()
        return events_processed

    def advance(self, dt_us: int) -> int:
        """Advance authoritative simulation clock by dt_us (1:1 with real time)."""
        if self.sim.is_paused:
            return 0
        target = self.sim.sim_tick_us + dt_us
        processed = self.sim.run_until(target)
        self._sync_and_step_asset_physics()
        return processed

    def _sync_and_step_asset_physics(self) -> None:
        """Couple orchestrator runtime activity to the 19 asset ground-truth physics & health models."""
        now_us = self.sim.sim_tick_us
        dt_s = max(0.0, (now_us - self._last_physics_tick_us) / 1_000_000.0)
        self._last_physics_tick_us = now_us

        active_transits = list(self.ledger._active_transits.values())
        cal = get_health_calibration()

        for line in (1, 2, 3):
            t_state = self.thermal_states[line]
            line_boxes = [
                b for b in self.boxes.values()
                if b.state != BoxState.STORAGE and (
                    b.current_node == f"fill-L{line}"
                    or (b.current_edge and f"br{line}" in b.current_edge)
                )
            ]

            # 1-4: 4 Feed units per line
            for pos in (1, 2, 3, 4):
                fid = f"L{line}_P{pos}_FEED"
                gt = self.asset_states[fid]
                hid = f"hopper-L{line}-P{pos}"
                gt.hopper_level = len(self.ledger.available_in_hopper(hid))
                last_disp_us = self._active_dispensers.get(fid, -1)
                is_disp = last_disp_us >= 0 and (now_us - last_disp_us) <= (self.microseconds_per_ball * 3)
                in_chute = sum(1 for tr in active_transits if tr.line == line and tr.position == pos and tr.stage == "chute")

                if is_disp and not gt.protected_stopped and not gt.chute_blocked and not gt.motor_unavailable:
                    gt.target_speed = self.dispense_rate_balls_per_s
                    gt.duty_cycle = 1.0
                    gt.load_ratio = min(0.85, 0.45 + 0.04 * in_chute)
                else:
                    gt.target_speed = 0.0
                    gt.duty_cycle = 0.0
                    gt.load_ratio = 0.0

                trip = step_asset_physics(gt, dt_s, cal_bundle=cal, enforce_protection=True)
                if trip:
                    self._record_protection_event(trip)

            # 5: Shared Production Conveyor PC_line
            pc = self.asset_states[f"L{line}_PRODUCT_CONVEYOR"]
            balls_on_belt = sum(1 for tr in active_transits if tr.line == line and tr.stage in ("chute", "belt"))
            line_busy = (not self.sim.is_paused) and (
                balls_on_belt > 0
                or any(b.state == BoxState.FILLING and b.current_node == f"fill-L{line}" for b in self.boxes.values())
            )
            if t_state.tripped and not pc.protected_stopped:
                pc.protected_stopped = True
                pc.fault_state = "PROTECTED_STOP"
                pc.protection_reason = f"Line {line} thermal trip ({t_state.t_motor_mdeg/1000.0:.1f}°C)"
            if line_busy and not pc.protected_stopped and not pc.motor_unavailable and not pc.jam_active:
                pc.target_speed = self.line_conveyor_speeds_mm_s.get(line, self.nominal_conveyor_speed_mm_s)
                pc.duty_cycle = 1.0
                pc.load_ratio = min(0.95, 0.28 + 0.03 * balls_on_belt)
            else:
                pc.target_speed = 0.0
                pc.duty_cycle = 0.0
                pc.load_ratio = 0.0

            trip = step_asset_physics(pc, dt_s, cal_bundle=cal, enforce_protection=True)
            if trip:
                self._record_protection_event(trip)
                self.unavailable_lines.add(line)

            # 6: Box Transfer Branch BR_line
            br = self.asset_states[f"L{line}_BOX_BRANCH"]
            branch_boxes = [
                b for b in self.boxes.values()
                if b.state != BoxState.STORAGE and (
                    b.current_node == f"fill-L{line}"
                    or (b.current_edge and f"br{line}" in b.current_edge)
                )
            ]
            br.branch_occupied = len(branch_boxes) > 0
            br.box_presence_ids = [b.box_id for b in branch_boxes]
            br.box_position_mm = self._interpolated_box_coords(branch_boxes[0])[0] if branch_boxes else None
            moving_on_br = (not self.sim.is_paused) and any(
                b.current_edge and f"br{line}" in b.current_edge for b in branch_boxes
            )
            if moving_on_br and not br.protected_stopped and not br.jam_active and not br.motor_unavailable:
                br.target_speed = self.nominal_conveyor_speed_mm_s
                br.duty_cycle = 1.0
                br.load_ratio = 0.35 + (branch_boxes[0].fill_count / max(1, branch_boxes[0].capacity)) * 0.30
            else:
                br.target_speed = 0.0
                br.duty_cycle = 0.0
                br.load_ratio = 0.0

            trip = step_asset_physics(br, dt_s, cal_bundle=cal, enforce_protection=True)
            if trip:
                self._record_protection_event(trip)
                self.unavailable_lines.add(line)

        # 16: Main Box Conveyor
        mc = self.asset_states["MAIN_BOX_CONVEYOR"]
        main_boxes = [
            b for b in self.boxes.values()
            if b.state in (BoxState.DISPATCHED, BoxState.IN_TRANSIT, BoxState.TERMINAL)
            or (b.current_edge and ("main" in b.current_edge or b.current_edge == "e-storage-L1"))
        ]
        mc.box_presence_ids = [b.box_id for b in main_boxes]
        main_busy = (not self.sim.is_paused) and len(main_boxes) > 0
        if main_busy and not mc.protected_stopped and not mc.jam_active and not mc.motor_unavailable:
            mc.target_speed = self.main_conveyor_speed_mm_s
            mc.duty_cycle = 1.0
            total_fill = sum(b.fill_count for b in main_boxes)
            mc.load_ratio = min(0.95, 0.25 + 0.06 * len(main_boxes) + total_fill / 800.0)
        else:
            mc.target_speed = 0.0
            mc.duty_cycle = 0.0
            mc.load_ratio = 0.0

        trip = step_asset_physics(mc, dt_s, cal_bundle=cal, enforce_protection=True)
        if trip:
            self._record_protection_event(trip)

    def _record_protection_event(self, trip: dict) -> None:
        entry = {
            "action_id": f"prot-{uuid.uuid4().hex[:10]}",
            "tick_us": self.sim.sim_tick_us,
            **trip,
        }
        self.protection_events.append(entry)
        self._record_event(
            "ASSET_PROTECTED_STOP",
            entity=trip["asset_id"],
            payload=entry,
        )

    def apply_operating_conditions(self, conditions: Dict[str, float]) -> None:
        """Apply validated operating condition parameters directly to live simulation & physics."""
        if "ambient_temperature_c" in conditions:
            amb = float(conditions["ambient_temperature_c"])
            self.ambient_temp_c = amb
            amb_mdeg = int(amb * 1000)
            for line, ts in self.thermal_states.items():
                ts.t_ambient_mdeg = amb_mdeg
            for gt in self.asset_states.values():
                gt.ambient_temp_c = amb

        if "dispense_rate_balls_per_s" in conditions:
            rate = max(1.0, min(50.0, float(conditions["dispense_rate_balls_per_s"])))
            self.dispense_rate_balls_per_s = rate
            self.microseconds_per_ball = int(1_000_000 / rate)

        if "conveyor_speed_mm_per_s" in conditions:
            spd = max(5.0, min(200.0, float(conditions["conveyor_speed_mm_per_s"])))
            self.nominal_conveyor_speed_mm_s = spd
            for ln in (1, 2, 3):
                self.line_conveyor_speeds_mm_s[ln] = spd
            self.main_conveyor_speed_mm_s = spd
            for edge in self.graph.edges.values():
                edge.speed_mm_per_s = spd

        if "motor_time_constant_s" in conditions:
            tau_s = max(10.0, min(3600.0, float(conditions["motor_time_constant_s"])))
            self.thermal_params.tau_us = int(tau_s * 1_000_000)
            cal = get_health_calibration()
            for ac in cal.asset_classes.values():
                ac.thermal_tau_s = tau_s

        if "motor_delta_t_max_c" in conditions:
            dt_max = max(10.0, min(150.0, float(conditions["motor_delta_t_max_c"])))
            self.thermal_params.delta_t_max_mdeg = int(dt_max * 1000)

    def _is_live_critical_scenario_active_for(self, asset_id: str) -> bool:
        """Return True only if a live CRITICAL scenario is currently active for `asset_id`."""
        from ..scenarios.engine import get_live_scenario_controller

        active_scen = getattr(self, "_active_live_scenario", None) or get_live_scenario_controller().active_scenario
        if not active_scen or active_scen.get("severity") != "CRITICAL":
            return False
        target = active_scen.get("target_asset_id")
        return target == asset_id or active_scen.get("scenario_id") == "queue_congestion"

    def recover_all_orphaned_faults(self, reset_temps: bool = True, persist: bool = False) -> int:
        """Clear orphaned fault latches/overrides on all assets when no live scenario is active."""
        from ..scenarios.engine import get_live_scenario_controller

        if getattr(self, "_active_live_scenario", None) is not None:
            return 0
        if get_live_scenario_controller().active_scenario is not None:
            return 0

        recovered = 0
        for gt in self.asset_states.values():
            has_orphan = bool(
                gt.latched_critical_metrics
                or gt.scenario_warning
                or gt.protected_stopped
                or gt.fault_state != "NORMAL"
                or gt.jam_active
                or gt.chute_blocked
                or gt.misfeed_active
                or gt.motor_unavailable
                or gt.cooling_factor < 0.999
                or abs(gt.mechanical_resistance - 1.0) > 1e-3
                or abs(gt.imbalance_factor) > 1e-3
                or abs(gt.speed_deviation_factor - 1.0) > 1e-3
                or (gt.line_number is not None and gt.line_number in self.unavailable_lines)
            )
            if not has_orphan:
                continue
            recovered += 1
            gt.cooling_factor = 1.0
            gt.mechanical_resistance = 1.0
            gt.imbalance_factor = 0.0
            gt.speed_deviation_factor = 1.0
            gt.jam_active = False
            gt.chute_blocked = False
            gt.misfeed_active = False
            gt.motor_unavailable = False
            gt.latched_critical_metrics.clear()
            gt.scenario_warning = False
            gt.scenario_warning_reason = None
            gt.protected_stopped = False
            gt.restart_approved = False
            gt.protection_reason = None
            gt.diagnosis = None
            gt.recommended_recovery = None
            gt.escalated_zone = None
            gt.fault_state = "NORMAL"
            gt.continuous_run_s = 0.0
            if reset_temps:
                gt.temperature_c = float(gt.ambient_temp_c)
                gt.vibration_mms = 0.05
                gt.current_amps = 0.0
            if gt.health_score < 85.0:
                gt.health_score = 100.0

        # Release any orphaned SCEN_HOLD:* inventory reservations
        for ball in self.ledger._balls.values():
            if (
                ball.state == BallState.RESERVED
                and ball.reservation_id
                and str(ball.reservation_id).startswith("SCEN_HOLD:")
            ):
                ball.state = BallState.AVAILABLE
                ball.reservation_id = None
                ball.updated_at_us = self.sim.sim_tick_us

        if recovered > 0 or self.unavailable_lines or any(ts.tripped or ts.derated for ts in self.thermal_states.values()):
            self.unavailable_lines.clear()
            for ln in (1, 2, 3):
                ts = self.thermal_states[ln]
                if ts.tripped or ts.derated or reset_temps:
                    ts.tripped = False
                    ts.derated = False
                    if reset_temps:
                        ts.t_motor_mdeg = ts.t_ambient_mdeg
            # Restore nominal conveyor speeds if a previous speed scenario mutated them
            self.line_conveyor_speeds_mm_s = {ln: self.nominal_conveyor_speed_mm_s for ln in (1, 2, 3)}
            self.main_conveyor_speed_mm_s = max(self.main_conveyor_speed_mm_s, 60.0)
            for edge in self.graph.edges.values():
                if edge.edge_type == EdgeType.MAIN_CONVEYOR:
                    edge.speed_mm_per_s = self.main_conveyor_speed_mm_s
                else:
                    edge.speed_mm_per_s = self.nominal_conveyor_speed_mm_s
            self._sync_and_step_asset_physics()

        if persist and self.db_path:
            try:
                self.save_checkpoint_to_db()
            except Exception as exc:
                logger.warning(f"Failed persisting clean checkpoint after orphan recovery: {exc}")
        return recovered

    def approve_asset_restart(self, raw_asset_id: str, actor_id: str = "admin", actor_role: str = "admin") -> Dict[str, Any]:
        """Authorized restart approval for a protected-stopped asset."""
        aid = resolve_asset_id(raw_asset_id) or raw_asset_id
        gt = self.asset_states.get(aid)
        if not gt:
            raise ValueError(f"Unknown asset '{raw_asset_id}'")

        cal = get_health_calibration().asset_classes[gt.asset_type]
        t_reset = cal.thresholds["temperature_c"].reset
        live_critical_active = self._is_live_critical_scenario_active_for(aid)
        if live_critical_active:
            if gt.jam_active or gt.chute_blocked or gt.motor_unavailable or bool(gt.latched_critical_metrics):
                raise ValueError(
                    f"Cannot restart {aid}: underlying fault still active "
                    f"(jam={gt.jam_active}, chute_blocked={gt.chute_blocked}, unavailable={gt.motor_unavailable}, latched={list(gt.latched_critical_metrics.keys())})"
                )
            if gt.temperature_c > t_reset:
                raise ValueError(
                    f"Cannot restart {aid}: motor temperature {gt.temperature_c:.1f}°C exceeds reset threshold {t_reset:.1f}°C"
                )
        else:
            # No live critical scenario is active: clear any stale latch or orphaned fault overrides
            gt.jam_active = False
            gt.chute_blocked = False
            gt.misfeed_active = False
            gt.motor_unavailable = False
            gt.latched_critical_metrics.clear()
            if gt.temperature_c > t_reset:
                gt.temperature_c = float(gt.ambient_temp_c)
            gt.vibration_mms = 0.05
            gt.current_amps = 0.0
            gt.continuous_run_s = 0.0

        gt.protected_stopped = False
        gt.restart_approved = True
        gt.fault_state = "NORMAL"
        gt.protection_reason = None
        gt.diagnosis = None
        gt.recommended_recovery = None
        gt.escalated_zone = None
        gt.cooling_factor = 1.0
        gt.mechanical_resistance = 1.0
        gt.imbalance_factor = 0.0
        gt.speed_deviation_factor = 1.0
        gt.scenario_warning = False
        gt.scenario_warning_reason = None

        if gt.line_number is not None:
            ln = gt.line_number
            ts = self.thermal_states[ln]
            if ts.tripped and (gt.asset_type == "production_conveyor"):
                ts.tripped = False
                ts.derated = False
                if ts.t_motor_mdeg > int(t_reset * 1000):
                    ts.t_motor_mdeg = ts.t_ambient_mdeg
            pc = self.asset_states.get(f"L{ln}_PRODUCT_CONVEYOR")
            br = self.asset_states.get(f"L{ln}_BOX_BRANCH")
            if (pc and not pc.protected_stopped and not pc.motor_unavailable) and (br and not br.protected_stopped and not br.motor_unavailable):
                self.unavailable_lines.discard(ln)

        # Re-trigger dispatch for any pending batches waiting on capacity
        if self.pending_batches:
            self.sim.schedule(
                tick_us=self.sim.sim_tick_us,
                priority=EventPriority.AGENT_DECISION,
                event_type="ORCHESTRATOR_DISPATCH_BATCH",
                payload={"reason": f"restart_approved:{aid}"},
            )

        self._record_event(
            "ASSET_RESTART_APPROVED",
            entity=aid,
            payload={"actor_id": actor_id, "actor_role": actor_role},
        )
        if self.db_path:
            try:
                self.save_checkpoint_to_db()
            except Exception as exc:
                logger.warning(f"Failed persisting checkpoint after restart approval for {aid}: {exc}")
        return {"ok": True, "asset_id": aid, "fault_state": gt.fault_state, "approved_by": actor_id}

    def get_asset_ground_truth(self) -> Dict[str, Any]:
        """Return authoritative ground-truth physical/health state (never label as sensor output)."""
        cal = get_health_calibration()
        return {
            "provenance": "actual_simulated_ground_truth",
            "model_version": cal.model_version,
            "sim_tick_us": self.sim.sim_tick_us,
            "fleet_health": summarize_fleet_health(self.asset_states, cal),
            "assets": {aid: st.to_dict() for aid, st in self.asset_states.items()},
        }

    def clone_isolated_sandbox(self) -> "ProductionOrchestrator":
        """Create a completely isolated sandbox clone from current checkpoint without touching db_path."""
        ckpt = self.checkpoint()
        sandbox = ProductionOrchestrator(db_path=None)
        sandbox.restore_checkpoint(ckpt)
        return sandbox

    # ── Part 4: Pre-Planned Candidate Execution & Revalidation ──────────────

    def register_batch_completion_callback(self, callback: Any) -> None:
        """Register a listener invoked with batch outcome telemetry when all orders finish."""
        if callback not in self._batch_completion_callbacks:
            self._batch_completion_callbacks.append(callback)

    def revalidate_plan(self, plan: Any) -> Tuple[bool, str]:
        """Revalidate a winning CandidatePlanSpec against current live state before commit."""
        unavail = self._get_unavailable_lines()
        stock_needed: Dict[str, int] = {}

        if not getattr(plan, "allocations", None):
            return False, "Plan has zero order allocations"

        for alloc in plan.allocations:
            if alloc.order_id in self.orders and self.orders[alloc.order_id].state == "COMPLETED":
                return False, f"Order {alloc.order_id} is already COMPLETED"
            for fa in alloc.feed_assignments:
                if fa.line in unavail:
                    return False, f"Line {fa.line} became unavailable before commit"
                fgt = self.asset_states.get(fa.feed_asset_id)
                pcgt = self.asset_states.get(f"L{fa.line}_PRODUCT_CONVEYOR")
                brgt = self.asset_states.get(f"L{fa.line}_BOX_BRANCH")
                for aid_gt in (fgt, pcgt, brgt):
                    if aid_gt and (
                        aid_gt.protected_stopped
                        or aid_gt.motor_unavailable
                        or aid_gt.jam_active
                        or aid_gt.chute_blocked
                    ):
                        return False, f"Asset {aid_gt.asset_id} faulted/stopped before commit"
                hid = f"hopper-L{fa.line}-{fa.product}"
                stock_needed[hid] = stock_needed.get(hid, 0) + int(fa.quantity)

        for hid, need in stock_needed.items():
            avail = len(self.ledger.available_in_hopper(hid))
            if avail < need:
                return False, f"Insufficient stock in {hid} at commit time (need {need}, have {avail})"

        return True, "ok"

    def apply_winning_plan(self, plan: Any) -> Dict[str, Any]:
        """Atomically commit a validated CandidatePlanSpec onto this orchestrator."""
        ok, reason = self.revalidate_plan(plan)
        if not ok:
            raise ValueError(f"Plan revalidation failed prior to commit: {reason}")

        spd = getattr(plan, "speed_settings", {}) or {}
        disp_rate = max(0.5, min(50.0, float(spd.get("dispense_rate_balls_per_s", self.dispense_rate_balls_per_s))))
        self.dispense_rate_balls_per_s = disp_rate
        self.microseconds_per_ball = int(1_000_000 / disp_rate)

        main_spd = max(5.0, min(200.0, float(spd.get("main_box_conveyor_mm_s", self.main_conveyor_speed_mm_s))))
        self.main_conveyor_speed_mm_s = main_spd

        line_spds = spd.get("line_conveyors_mm_s", {}) or {}
        for ln in (1, 2, 3):
            ls = float(line_spds.get(str(ln), line_spds.get(ln, self.line_conveyor_speeds_mm_s.get(ln, 50.0))))
            self.line_conveyor_speeds_mm_s[ln] = max(5.0, min(200.0, ls))

        for edge in self.graph.edges.values():
            if edge.edge_type in (EdgeType.BRANCH, EdgeType.RETURN):
                matched = False
                for ln in (1, 2, 3):
                    if f"fill-L{ln}" in (edge.from_node, edge.to_node):
                        edge.speed_mm_per_s = self.line_conveyor_speeds_mm_s[ln]
                        matched = True
                        break
                if not matched:
                    edge.speed_mm_per_s = self.nominal_conveyor_speed_mm_s
            else:
                edge.speed_mm_per_s = self.main_conveyor_speed_mm_s

        # Record baseline health at batch commit so actual degradation can be computed cleanly
        self._coordinator_batches[plan.batch_id] = {
            "batch_id": plan.batch_id,
            "plan_id": plan.plan_id,
            "agent_type": plan.agent_type,
            "started_at_us": self.sim.sim_tick_us,
            "order_ids": [a.order_id for a in plan.allocations],
            "completed_order_ids": [],
            "start_health": {aid: float(st.health_score) for aid, st in self.asset_states.items()},
            "emitted": False,
        }

        orders_by_id = {o.order_id: o for o in plan.orders}
        self.active_agent_type = plan.agent_type

        submitted_ids: List[str] = []
        for alloc in plan.allocations:
            ospec = orders_by_id.get(alloc.order_id)
            if alloc.order_id not in self.orders:
                self._planned_allocations[alloc.order_id] = {
                    "box_id": alloc.box_id,
                    "line_sequence": list(alloc.line_sequence),
                    "feed_assignments": [
                        {"line": fa.line, "product": fa.product, "quantity": fa.quantity}
                        for fa in alloc.feed_assignments
                    ],
                }
                self.submit_order(
                    order_id=alloc.order_id,
                    customer_id=ospec.customer_id if ospec else "customer",
                    items=dict(alloc.items),
                    order_type=ospec.order_type if ospec else "standard",
                    deadline_us=ospec.deadline_us if ospec else 0,
                )
                submitted_ids.append(alloc.order_id)

        self._record_event(
            "WINNING_PLAN_COMMITTED",
            entity="MainAgent",
            batch_id=plan.batch_id,
            payload={
                "plan_id": plan.plan_id,
                "agent_type": plan.agent_type,
                "plan_signature": plan.plan_signature,
                "order_ids": submitted_ids,
            },
            idempotency_key=f"commit:{plan.batch_id}:{plan.plan_id}",
        )
        return {
            "batch_id": plan.batch_id,
            "plan_id": plan.plan_id,
            "committed_orders": submitted_ids,
        }

    def _check_and_emit_batch_completion(self, order_id: str) -> None:
        """Check if a coordinator batch finished all orders and notify callbacks."""
        for bid, info in self._coordinator_batches.items():
            if info.get("emitted"):
                continue
            if order_id not in info.get("order_ids", []):
                continue
            if order_id not in info["completed_order_ids"]:
                info["completed_order_ids"].append(order_id)
            if len(info["completed_order_ids"]) < len(info["order_ids"]):
                continue

            info["emitted"] = True
            started_us = int(info.get("started_at_us", 0))
            actual_makespan_s = max(0.1, round((self.sim.sim_tick_us - started_us) / 1_000_000.0, 3))
            n_total = len(info["order_ids"])
            completed_ok = sum(
                1 for oid in info["order_ids"]
                if oid in self.orders and self.orders[oid].state == "COMPLETED"
            )
            completion_pct = round(100.0 * completed_ok / max(1, n_total), 2)
            orders_per_s = round(completed_ok / max(0.1, actual_makespan_s), 4)

            start_h = info.get("start_health", {})
            health_deltas = {
                aid: round(float(start_h.get(aid, st.health_score)) - float(st.health_score), 4)
                for aid, st in self.asset_states.items()
            }
            outcome = {
                "batch_id": bid,
                "plan_id": info.get("plan_id"),
                "agent_type": info.get("agent_type"),
                "completed_at_us": self.sim.sim_tick_us,
                "actual_makespan_s": actual_makespan_s,
                "actual_completion_pct": completion_pct,
                "actual_orders_per_s": orders_per_s,
                "actual_health_delta": round(sum(max(0.0, d) for d in health_deltas.values()), 4),
                "per_asset_health_delta": health_deltas,
            }
            info["outcome"] = outcome
            for cb in list(self._batch_completion_callbacks):
                try:
                    cb(outcome)
                except Exception as exc:
                    logger.warning(f"Batch completion callback failed for {bid}: {exc}")

    def pause(self) -> None:
        self.sim.pause()
        for gt in self.asset_states.values():
            gt.target_speed = 0.0
            gt.actual_speed = 0.0
            gt.duty_cycle = 0.0
            gt.load_ratio = 0.0
            gt.current_amps = 0.0

    def resume(self) -> None:
        self.sim.resume()

    @property
    def is_paused(self) -> bool:
        return self.sim.is_paused

    def _interpolated_box_coords(self, b: ProductionBox) -> Tuple[float, float, float]:
        """Compute live interpolated coordinates while box traverses an edge."""
        if b.current_edge and b.edge_from_node and b.edge_to_node and b.edge_duration_us > 0:
            n_from = self.graph.nodes.get(b.edge_from_node)
            n_to = self.graph.nodes.get(b.edge_to_node)
            if n_from and n_to:
                elapsed = max(0, self.sim.sim_tick_us - b.edge_start_tick_us)
                t = min(1.0, elapsed / b.edge_duration_us)
                x = n_from.x_mm + (n_to.x_mm - n_from.x_mm) * t
                y = n_from.y_mm + (n_to.y_mm - n_from.y_mm) * t
                z = n_from.z_mm + (n_to.z_mm - n_from.z_mm) * t
                return x, y, z
        return b.x_mm, b.y_mm, b.z_mm

    def get_simulation_state(self) -> Dict[str, Any]:
        """Snapshot of authoritative simulation state for 3D viewers and API."""
        boxes_state = []
        for bid, b in sorted(self.boxes.items()):
            ix, iy, iz = self._interpolated_box_coords(b)
            boxes_state.append({
                "id": b.box_id,
                "state": b.state.value if hasattr(b.state, "value") else str(b.state),
                "order_id": b.assigned_order_id,
                "batch_id": b.assigned_batch_id,
                "current_node": b.current_node,
                "current_edge": b.current_edge,
                "x_mm": round(ix, 2),
                "y_mm": round(iy, 2),
                "z_mm": round(iz, 2),
                "rotation_deg": b.rotation_deg,
                "fill_count": b.fill_count,
                "capacity": b.capacity,
                "contents": b.get_contents_by_sku(self.ledger._balls),
            })

        active_balls = self.ledger.get_active_balls_for_visualization(self.sim.sim_tick_us)
        hoppers_state = []
        for line in (1, 2, 3):
            for pos in (1, 2, 3, 4):
                hid = f"hopper-L{line}-P{pos}"
                prod = f"P{pos}"
                avail = len(self.ledger.available_in_hopper(hid))
                hoppers_state.append({
                    "hopper_id": hid,
                    "line": line,
                    "position": pos,
                    "product": prod,
                    "available_balls": avail,
                    "capacity": _BASELINE.hopper_capacity,
                })

        return {
            "sim_tick_us": self.sim.sim_tick_us,
            "is_paused": self.sim.is_paused,
            "ball_diameter_mm": get_physical_baseline().ball_diameter_mm,
            "storage_coord_mm": list(STORAGE_COORD),
            "boxes": boxes_state,
            "active_balls": active_balls,
            "active_balls_count": len(active_balls),
            "hoppers": hoppers_state,
            "pending_batches_count": len(self.pending_batches),
            "completed_orders_count": len(self.completed_records),
            "inventory_conservation": self.ledger.verify_conservation(),
            "conservation_breakdown": self.ledger.get_conservation_breakdown(),
            "lines": [
                {
                    "line_id": line,
                    "conveyor_id": f"PC{line}",
                    "temperature_c": round(self.thermal_states[line].t_motor_mdeg / 1000.0, 1),
                    "tripped": self.thermal_states[line].tripped,
                    "unavailable": line in self.unavailable_lines,
                }
                for line in (1, 2, 3)
            ],
        }

    def checkpoint(self) -> Dict[str, Any]:
        """Serialize complete orchestrator state (clock, queue, balls, boxes, orders, reservations)."""
        non_avail_balls = {
            bid: {
                "s": b.state.value,
                "loc": b.current_location,
                "res": b.reservation_id,
                "bat": b.batch_id,
                "ord": b.order_id,
                "box": b.box_id,
                "upd": b.updated_at_us,
            }
            for bid, b in self.ledger._balls.items()
            if b.state != BallState.AVAILABLE or b.current_location != b.original_hopper_id
        }
        active_transits = {
            bid: {
                "product": tr.product.value,
                "line": tr.line,
                "position": tr.position,
                "box_id": tr.box_id,
                "stage": tr.stage,
                "start_tick_us": tr.start_tick_us,
                "duration_us": tr.duration_us,
            }
            for bid, tr in self.ledger._active_transits.items()
        }
        orders_data = {}
        for oid, o in self.orders.items():
            orders_data[oid] = {
                "order_id": o.order_id,
                "customer_id": o.customer_id,
                "requested_items": o.requested_items,
                "order_type": o.order_type,
                "state": o.state,
                "created_at_us": o.created_at_us,
                "deadline_us": o.deadline_us,
                "completed_at_us": o.completed_at_us,
                "assigned_box_id": o.assigned_box_id,
                "batches": [
                    {
                        "batch_id": b.batch_id,
                        "order_id": b.order_id,
                        "batch_index": b.batch_index,
                        "total_loads": b.total_loads,
                        "items_to_fill": b.items_to_fill,
                        "line_allocations": {str(k): v for k, v in b.line_allocations.items()},
                        "lines_sequence": list(b.lines_sequence),
                        "box_id": b.box_id,
                        "state": b.state.value,
                        "allocated_ball_ids": list(b.allocated_ball_ids),
                        "filled_ball_ids": list(b.filled_ball_ids),
                        "start_tick_us": b.start_tick_us,
                        "complete_tick_us": b.complete_tick_us,
                    }
                    for b in o.batches
                ],
            }

        return {
            "version": 1,
            "baseline_version": get_physical_baseline().schema_version,
            "sim_tick_us": self.sim.sim_tick_us,
            "event_sequence": self.sim.sequence_cursor,
            "sim_engine": self.sim.export_state(),
            "is_paused": self.sim.is_paused,
            "emitted_event_keys": list(self._emitted_event_keys),
            "unavailable_lines": sorted(self.unavailable_lines),
            "pending_batch_ids": [b.batch_id for b in self.pending_batches],
            "completed_records": list(self.completed_records),
            "orders": orders_data,
            "non_avail_balls": non_avail_balls,
            "active_transits": active_transits,
            "boxes": {
                bid: {
                    "state": b.state.value,
                    "current_node": b.current_node,
                    "current_edge": b.current_edge,
                    "edge_from_node": b.edge_from_node,
                    "edge_to_node": b.edge_to_node,
                    "edge_start_tick_us": b.edge_start_tick_us,
                    "edge_duration_us": b.edge_duration_us,
                    "pending_edges": list(b.pending_edges),
                    "pending_target_node": b.pending_target_node,
                    "x_mm": b.x_mm,
                    "y_mm": b.y_mm,
                    "z_mm": b.z_mm,
                    "assigned_order_id": b.assigned_order_id,
                    "assigned_batch_id": b.assigned_batch_id,
                    "assigned_lines": list(b.assigned_lines),
                    "current_line_index": b.current_line_index,
                    "balls": list(b.balls),
                }
                for bid, b in self.boxes.items()
            },
            "thermal_states": {
                str(line): {
                    "motor_id": ts.motor_id,
                    "t_motor_mdeg": ts.t_motor_mdeg,
                    "t_ambient_mdeg": ts.t_ambient_mdeg,
                    "duty_ppm": ts.duty_ppm,
                    "last_tick_us": ts.last_tick_us,
                    "tripped": ts.tripped,
                    "derated": ts.derated,
                }
                for line, ts in self.thermal_states.items()
            },
            "operating_conditions": {
                "ambient_temperature_c": self.ambient_temp_c,
                "dispense_rate_balls_per_s": self.dispense_rate_balls_per_s,
                "conveyor_speed_mm_per_s": self.nominal_conveyor_speed_mm_s,
            },
            "asset_states": {
                aid: {
                    "ambient_temp_c": gt.ambient_temp_c,
                    "target_speed": gt.target_speed,
                    "actual_speed": gt.actual_speed,
                    "duty_cycle": gt.duty_cycle,
                    "load_ratio": gt.load_ratio,
                    "mechanical_resistance": gt.mechanical_resistance,
                    "imbalance_factor": gt.imbalance_factor,
                    "cooling_factor": gt.cooling_factor,
                    "temperature_c": gt.temperature_c,
                    "vibration_mms": gt.vibration_mms,
                    "current_amps": gt.current_amps,
                    "health_score": gt.health_score,
                    "cumulative_operating_s": gt.cumulative_operating_s,
                    "continuous_run_s": gt.continuous_run_s,
                    "start_stop_cycles": gt.start_stop_cycles,
                    "fault_state": gt.fault_state,
                    "protected_stopped": gt.protected_stopped,
                    "protection_reason": gt.protection_reason,
                    "diagnosis": gt.diagnosis,
                    "recommended_recovery": gt.recommended_recovery,
                    "escalated_zone": gt.escalated_zone,
                    "restart_approved": gt.restart_approved,
                    "jam_active": gt.jam_active,
                    "chute_blocked": gt.chute_blocked,
                    "misfeed_active": gt.misfeed_active,
                    "motor_unavailable": gt.motor_unavailable,
                    "speed_deviation_factor": gt.speed_deviation_factor,
                    "scenario_warning": gt.scenario_warning,
                    "scenario_warning_reason": gt.scenario_warning_reason,
                    "latched_critical_metrics": dict(gt.latched_critical_metrics),
                    "dispensed_count": gt.dispensed_count,
                    "optical_count": gt.optical_count,
                    "conveyor_position_mm": gt.conveyor_position_mm,
                }
                for aid, gt in self.asset_states.items()
            },
            "reservations": {
                "zones": {zid: cz.reserved_by for zid, cz in self.graph.conflict_zones.items()},
                "nodes": {nid: n.reserved_by for nid, n in self.graph.nodes.items()},
                "edges": {eid: e.reserved_by for eid, e in self.graph.edges.items()},
            },
            "conservation": self.ledger.get_conservation_breakdown(),
        }

    def restore_checkpoint(self, data: Dict[str, Any]) -> None:
        """Restore complete orchestrator state onto this runtime instance."""
        if "sim_engine" in data:
            self.sim.restore_state(data["sim_engine"])
        else:
            self.sim.restore_clock(int(data.get("sim_tick_us", 0)))

        self._emitted_event_keys = set(data.get("emitted_event_keys", []))
        self.unavailable_lines = set(int(l) for l in data.get("unavailable_lines", []))
        self.completed_records = list(data.get("completed_records", []))

        # Restore non-available balls & active transits
        for bid, binfo in data.get("non_avail_balls", {}).items():
            ball = self.ledger._balls.get(bid)
            if ball:
                ball.state = BallState(binfo["s"])
                ball.current_location = binfo["loc"]
                ball.reservation_id = binfo.get("res")
                ball.batch_id = binfo.get("bat")
                ball.order_id = binfo.get("ord")
                ball.box_id = binfo.get("box")
                ball.updated_at_us = int(binfo.get("upd", 0))

        self.ledger._active_transits = {}
        for bid, tr in data.get("active_transits", {}).items():
            self.ledger._active_transits[bid] = BallTransitInfo(
                ball_id=bid,
                product=Product(tr["product"]),
                line=int(tr["line"]),
                position=int(tr["position"]),
                box_id=tr["box_id"],
                stage=tr["stage"],
                start_tick_us=int(tr["start_tick_us"]),
                duration_us=int(tr["duration_us"]),
            )

        # Restore orders & batches
        self.orders = {}
        batch_lookup: Dict[str, ProductionBatch] = {}
        for oid, odata in data.get("orders", {}).items():
            batches = []
            for bd in odata.get("batches", []):
                pb = ProductionBatch(
                    batch_id=bd["batch_id"],
                    order_id=bd["order_id"],
                    batch_index=int(bd.get("batch_index", 1)),
                    total_loads=int(bd.get("total_loads", 1)),
                    items_to_fill=dict(bd.get("items_to_fill", {})),
                    line_allocations={int(k): v for k, v in bd.get("line_allocations", {}).items()},
                    lines_sequence=list(bd.get("lines_sequence", [])),
                    box_id=bd.get("box_id"),
                    state=BatchState(bd["state"]),
                    allocated_ball_ids=list(bd.get("allocated_ball_ids", [])),
                    filled_ball_ids=list(bd.get("filled_ball_ids", [])),
                    start_tick_us=bd.get("start_tick_us"),
                    complete_tick_us=bd.get("complete_tick_us"),
                )
                batches.append(pb)
                batch_lookup[pb.batch_id] = pb

            self.orders[oid] = OrchestratorOrder(
                order_id=odata["order_id"],
                customer_id=odata["customer_id"],
                requested_items=dict(odata["requested_items"]),
                order_type=odata.get("order_type", "standard"),
                state=odata["state"],
                batches=batches,
                created_at_us=int(odata.get("created_at_us", 0)),
                deadline_us=int(odata.get("deadline_us", 0)),
                completed_at_us=odata.get("completed_at_us"),
                assigned_box_id=odata.get("assigned_box_id"),
            )

        self.pending_batches = [
            batch_lookup[bid] for bid in data.get("pending_batch_ids", []) if bid in batch_lookup
        ]

        for bid, bdata in data.get("boxes", {}).items():
            if bid in self.boxes:
                b = self.boxes[bid]
                b.state = BoxState(bdata["state"])
                b.current_node = bdata["current_node"]
                b.current_edge = bdata.get("current_edge")
                b.edge_from_node = bdata.get("edge_from_node")
                b.edge_to_node = bdata.get("edge_to_node")
                b.edge_start_tick_us = int(bdata.get("edge_start_tick_us", 0))
                b.edge_duration_us = int(bdata.get("edge_duration_us", 0))
                b.pending_edges = list(bdata.get("pending_edges", []))
                b.pending_target_node = bdata.get("pending_target_node")
                b.x_mm = float(bdata["x_mm"])
                b.y_mm = float(bdata["y_mm"])
                b.z_mm = float(bdata["z_mm"])
                b.assigned_order_id = bdata.get("assigned_order_id")
                b.assigned_batch_id = bdata.get("assigned_batch_id")
                b.assigned_lines = list(bdata.get("assigned_lines", []))
                b.current_line_index = int(bdata.get("current_line_index", 0))
                b.balls = list(bdata.get("balls", []))

        for line_str, tsd in data.get("thermal_states", {}).items():
            line = int(line_str)
            if line in self.thermal_states:
                self.thermal_states[line] = ThermalState(
                    motor_id=tsd["motor_id"],
                    t_motor_mdeg=int(tsd["t_motor_mdeg"]),
                    t_ambient_mdeg=int(tsd["t_ambient_mdeg"]),
                    duty_ppm=int(tsd["duty_ppm"]),
                    last_tick_us=int(tsd["last_tick_us"]),
                    tripped=bool(tsd.get("tripped", False)),
                    derated=bool(tsd.get("derated", False)),
                )

        if "operating_conditions" in data:
            self.apply_operating_conditions(data["operating_conditions"])

        for aid, ad in data.get("asset_states", {}).items():
            gt = self.asset_states.get(aid)
            if gt:
                for k, v in ad.items():
                    if hasattr(gt, k):
                        setattr(gt, k, v)
        self._last_physics_tick_us = self.sim.sim_tick_us

        res = data.get("reservations", {})
        for zid, owner in res.get("zones", {}).items():
            if zid in self.graph.conflict_zones:
                self.graph.conflict_zones[zid].reserved_by = owner
        for nid, owner in res.get("nodes", {}).items():
            if nid in self.graph.nodes:
                self.graph.nodes[nid].reserved_by = owner
        for eid, owner in res.get("edges", {}).items():
            if eid in self.graph.edges:
                self.graph.edges[eid].reserved_by = owner

    def save_checkpoint_to_db(self, db_path: Optional[str] = None) -> str:
        """Persist current checkpoint atomically to SQLite."""
        target = db_path or self.db_path
        if not target:
            raise ValueError("db_path is required to persist simulation checkpoint")
        return save_simulation_checkpoint_sync(target, self.checkpoint())

    @classmethod
    def from_persisted_checkpoint(cls, db_path: str) -> "ProductionOrchestrator":
        """Construct a brand new ProductionOrchestrator hydrated from SQLite checkpoint."""
        orch = cls(db_path=db_path)
        data = load_simulation_checkpoint_sync(db_path)
        if data:
            orch.restore_checkpoint(data)
        recovered = orch.recover_all_orphaned_faults(reset_temps=True, persist=True)
        if recovered:
            try:
                from ..alarms.service import get_alarm_service
                get_alarm_service().clear_fault_alarms(db_path)
            except Exception:
                pass
        return orch
