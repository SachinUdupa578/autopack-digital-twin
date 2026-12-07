"""Automatic 60s Batch Planning Coordinator (3-Agent Lifecycle & FIFO Arbitration Queue).

Automatically activated by the single global START SYSTEM button via
SystemLifecycleManager. Manages ONLY the three AutoPack AI agents:
1. Rule-Based Agent
2. RL Agent
3. Main Agent

Guarantees:
- Never starts before START SYSTEM; no separate Start Agents button.
- Enforces immutable frozen-batch membership & FIFO planning queue when
  arbitration or ongoing production spans multiple 60s windows.
- Waits cleanly in WAITING_FOR_BATCH on empty windows without inventing orders.
- Runs Twin sandbox arbitration off the asyncio event loop (`asyncio.to_thread`)
  so UI, 1:1 clock, and telemetry stay live continuously.
- Revalidates winning plan right before atomic Production commit.
- Hooks real Production batch completion back into SharedErrorLogService actuals
  and ACTUAL_PRODUCTION RL experience.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, TYPE_CHECKING

from ..config.settings import get_settings
from ..telemetry.ingestion import get_ingestion_service
from .error_log import SharedErrorLogService, get_error_log_service
from .main_agent.agent import MainAgent
from .plan_contracts import (
    BatchBaselineSnapshot,
    CandidatePlanSpec,
    PlanningOrderSpec,
    capture_batch_baseline_snapshot,
)
from .rl_agent.inference import RLAgent
from .rl_agent.ppo_scheduler import get_rl_registry_status
from .rule_based.agent import RuleBasedAgent

if TYPE_CHECKING:
    from ..orchestrator.engine import ProductionOrchestrator

logger = logging.getLogger(__name__)


class BatchPlanningCoordinator:
    """Coordinates the 3-agent batch planning pipeline automatically."""

    def __init__(self) -> None:
        self.error_log: SharedErrorLogService = get_error_log_service()
        self.rule_agent: RuleBasedAgent = RuleBasedAgent()
        self.rl_agent: RLAgent = RLAgent()
        self.main_agent: MainAgent = MainAgent(error_log=self.error_log)

        self._running: bool = False
        self._task: Optional[asyncio.Task] = None
        self._orchestrator: Optional["ProductionOrchestrator"] = None
        self._queue: Deque[Dict[str, Any]] = deque()
        self._callback_registered: bool = False

        self.state: str = "STOPPED"  # STOPPED | WAITING_FOR_BATCH | PLANNING | EVALUATING_SANDBOX | COMMITTED | SAFE_DEFER
        self.current_batch_id: Optional[str] = None
        self.latest_result: Optional[Dict[str, Any]] = None
        self._active_rl_meta_by_batch: Dict[str, Dict[str, Any]] = {}
        self.last_heartbeat_ms: int = 0
        self.agent_statuses: Dict[str, Dict[str, Any]] = self._build_initial_statuses("IDLE_STOPPED")

    def _build_initial_statuses(self, status_label: str) -> Dict[str, Dict[str, Any]]:
        now_ms = int(time.time() * 1000)
        rl_reg = {}
        try:
            rl_reg = get_rl_registry_status()
        except Exception:
            pass
        return {
            "Rule-Based Agent": {
                "name": "Rule-Based Agent",
                "role": "Deterministic Weighted Heuristic Planner",
                "version": "rule-based-v0.2.0",
                "status": status_label,
                "last_batch_id": None,
                "last_score": None,
                "heartbeat_ms": now_ms,
            },
            "RL Agent": {
                "name": "RL Agent",
                "role": rl_reg.get("algorithm", "Masked Actor-Critic PPO"),
                "version": rl_reg.get("active_version", "ppo-batch-v1.0.0"),
                "status": status_label,
                "last_batch_id": None,
                "last_score": None,
                "heartbeat_ms": now_ms,
            },
            "Main Agent": {
                "name": "Main Agent",
                "role": "Twin Sandbox Arbiter & Safety Validator",
                "version": self.main_agent.version,
                "status": status_label,
                "last_batch_id": None,
                "last_decision": None,
                "heartbeat_ms": now_ms,
            },
        }

    def _set_agents_status(self, status_label: str, batch_id: Optional[str] = None) -> None:
        now_ms = int(time.time() * 1000)
        self.last_heartbeat_ms = now_ms
        for entry in self.agent_statuses.values():
            entry["status"] = status_label
            entry["heartbeat_ms"] = now_ms
            if batch_id is not None:
                entry["last_batch_id"] = batch_id

    def _ensure_db_bound(self) -> None:
        if self.error_log.db_path and Path(self.error_log.db_path).exists():
            return
        db_path = None
        if self._orchestrator is not None and self._orchestrator.db_path:
            db_path = self._orchestrator.db_path
        else:
            try:
                db_path = get_settings().db_path
            except Exception:
                pass
        if db_path and Path(db_path).exists():
            self.error_log.set_db_path(db_path)

    def _bind_orchestrator(self, orch: "ProductionOrchestrator") -> None:
        self._orchestrator = orch
        self._ensure_db_bound()
        if not self._callback_registered:
            orch.register_batch_completion_callback(self._on_production_batch_completed)
            self._callback_registered = True

    def start(self, orchestrator: Optional["ProductionOrchestrator"] = None) -> None:
        """Auto-started by global START SYSTEM button."""
        if orchestrator is not None:
            self._bind_orchestrator(orchestrator)
        else:
            from ..orchestrator.instance import get_orchestrator
            self._bind_orchestrator(get_orchestrator())

        if self._running:
            return
        self._running = True
        self.state = "WAITING_FOR_BATCH"
        self._set_agents_status("ACTIVE_WAITING")
        try:
            loop = asyncio.get_running_loop()
            self._task = loop.create_task(self._worker_loop())
        except RuntimeError:
            # Synchronous unit tests may run process_batch_sync directly
            self._running = False

    async def stop(self) -> None:
        """Auto-stopped on global STOP SYSTEM."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self.state = "STOPPED"
        self._set_agents_status("IDLE_STOPPED")

    def enqueue_frozen_batch(
        self,
        batch_id: str,
        window_start_ms: int = 0,
        window_end_ms: int = 0,
        orders: Optional[List[PlanningOrderSpec]] = None,
    ) -> int:
        """Enqueue a frozen non-empty batch onto the FIFO planning queue."""
        if any(item["batch_id"] == batch_id for item in self._queue):
            return len(self._queue)
        self._queue.append({
            "batch_id": batch_id,
            "window_start_ms": window_start_ms,
            "window_end_ms": window_end_ms,
            "orders": orders,
            "enqueued_at_ms": int(time.time() * 1000),
        })
        logger.info(f"Enqueued frozen batch {batch_id} (FIFO queue depth={len(self._queue)})")
        return len(self._queue)

    def _load_orders_from_db(self, batch_id: str) -> List[PlanningOrderSpec]:
        self._ensure_db_bound()
        db_path = self.error_log.db_path
        if not db_path or not Path(db_path).exists():
            return []
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT o.id, o.customer_id, o.items_json, o.order_type, o.created_at
                FROM orders o
                LEFT JOIN batch_orders bo ON bo.order_id = o.id
                WHERE o.batch_id = ? OR bo.batch_id = ?
                GROUP BY o.id
                ORDER BY o.created_at ASC
                """,
                (batch_id, batch_id),
            ).fetchall()
            out: List[PlanningOrderSpec] = []
            for r in rows:
                try:
                    items_raw = json.loads(r["items_json"])
                except Exception:
                    items_raw = {}
                items = {str(k): int(v) for k, v in items_raw.items() if int(v) > 0}
                if not items:
                    continue
                out.append(
                    PlanningOrderSpec(
                        order_id=r["id"],
                        customer_id=r["customer_id"] or "customer",
                        items=items,
                        order_type=r["order_type"] or "standard",
                        created_at_us=int(r["created_at"] or 0) * 1000,
                        deadline_us=0,
                    )
                )
            return out
        finally:
            conn.close()

    def _update_batch_status_db(
        self,
        batch_id: str,
        status: str,
        winning_plan_id: Optional[str] = None,
        planning_status: Optional[str] = None,
    ) -> None:
        db_path = self.error_log.db_path
        if not db_path or not Path(db_path).exists():
            return
        valid_status = status if status in ("COLLECTING", "FROZEN", "PLANNING", "SCHEDULED", "EXECUTING", "COMPLETED") else "FROZEN"
        p_status = planning_status or status
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                """
                UPDATE order_batches
                SET status = ?,
                    planning_status = ?,
                    winning_plan_id = COALESCE(?, winning_plan_id)
                WHERE id = ?
                """,
                (
                    valid_status,
                    p_status,
                    winning_plan_id,
                    batch_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def _sync_accepted_orders_to_db(
        self,
        winning_plan: CandidatePlanSpec,
        predicted_makespan_s: float,
    ) -> None:
        """Update customer-visible Accepted status & estimated completion without exposing internal line/box info."""
        db_path = self.error_log.db_path
        if not db_path or not Path(db_path).exists():
            return
        now_ms = int(time.time() * 1000)
        est_ms = now_ms + max(5, int(round(predicted_makespan_s))) * 1000
        orders_by_id = {o.order_id: o for o in winning_plan.orders}
        conn = sqlite3.connect(db_path, timeout=10.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            for alloc in winning_plan.allocations:
                oid = alloc.order_id
                ospec = orders_by_id.get(oid)
                cust_id = ospec.customer_id if ospec else "customer"
                cur = conn.execute(
                    "SELECT customer_status, estimated_completion_at_ms FROM orders WHERE id = ?",
                    (oid,),
                )
                row = cur.fetchone()
                prev_est = row[1] if row else None
                conn.execute(
                    """
                    UPDATE orders
                    SET customer_status = CASE WHEN state = 'ACCEPTED' THEN 'Accepted' ELSE customer_status END,
                        estimated_completion_at_ms = ?,
                        updated_at = ?
                    WHERE id = ? AND state IN ('PENDING', 'ACCEPTED')
                    """,
                    (est_ms, now_ms, oid),
                )
                notif_id = f"notif-acc-{oid}"
                is_reestimate = prev_est is not None and abs(int(prev_est) - est_ms) > 10_000
                msg = (
                    f"Order {oid} is accepted into the active production schedule. Updated estimated completion in ~{max(5, int(round(predicted_makespan_s)))}s."
                    if is_reestimate
                    else f"Order {oid} has been accepted and scheduled for production (~{max(5, int(round(predicted_makespan_s)))}s)."
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO customer_notifications (
                        notification_id, customer_id, order_id, type, title, message, read, created_at
                    ) VALUES (?, ?, ?, 'ORDER_ACCEPTED', 'Order Accepted', ?, 0, ?)
                    """,
                    (notif_id, cust_id, oid, msg, now_ms),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO outbox (id, event_type, aggregate_id, payload_json, state, attempts, created_at)
                    VALUES (?, 'NOTIFICATION_CREATED', ?, ?, 'PENDING', 0, ?)
                    """,
                    (
                        f"evt_notif_acc_{oid}",
                        notif_id,
                        json.dumps({
                            "notification_id": notif_id,
                            "customer_id": cust_id,
                            "order_id": oid,
                            "type": "ORDER_ACCEPTED",
                            "title": "Order Accepted",
                            "message": msg,
                            "read": False,
                            "created_at": now_ms,
                        }),
                        now_ms,
                    ),
                )
            conn.commit()
        except Exception as exc:
            logger.warning(f"Failed syncing accepted order estimates: {exc}")
        finally:
            conn.close()

    def process_batch_sync(
        self,
        orchestrator: "ProductionOrchestrator",
        batch_id: str,
        orders: Optional[List[PlanningOrderSpec]] = None,
        window_start_ms: int = 0,
        window_end_ms: int = 0,
        ingestion_service: Any = None,
    ) -> Dict[str, Any]:
        """Synchronously arbitrate one frozen batch and commit safe winning plan."""
        self._bind_orchestrator(orchestrator)

        resolved_orders = list(orders) if orders is not None else self._load_orders_from_db(batch_id)
        if not resolved_orders:
            self.state = "WAITING_FOR_BATCH"
            self._set_agents_status("ACTIVE_WAITING")
            self._update_batch_status_db(batch_id, "FROZEN", planning_status="EMPTY_WAITING")
            return {
                "status": "EMPTY_WAITING",
                "batch_id": batch_id,
                "reason": "Empty 60-second window; waiting cleanly for real orders.",
            }

        self.current_batch_id = batch_id
        self.state = "PLANNING"
        self._set_agents_status("EVALUATING_SANDBOX", batch_id=batch_id)
        self._update_batch_status_db(batch_id, "PLANNING")

        # Refresh active promoted RL checkpoint before arbitration
        try:
            self.rl_agent.reload_batch_policy()
            rl_reg = get_rl_registry_status()
            self.agent_statuses["RL Agent"]["version"] = rl_reg.get("active_version", "ppo-batch-v1.0.0")
        except Exception:
            pass

        blocked_sigs = self.error_log.get_active_blocked_signatures()
        reusable = self.error_log.extract_reusable_constraints()
        baseline = capture_batch_baseline_snapshot(
            orchestrator=orchestrator,
            batch_id=batch_id,
            orders=resolved_orders,
            window_start_ms=window_start_ms,
            window_end_ms=window_end_ms,
            blocked_signatures=list(blocked_sigs),
            blocked_constraints=reusable,
            ingestion_service=ingestion_service,
        )

        # Sequential Twin sandbox evaluation of Rule-Based vs RL Agent
        eval_res = self.main_agent.evaluate_batch(
            live_orch=orchestrator,
            baseline=baseline,
            rule_agent=self.rule_agent,
            rl_agent=self.rl_agent,
        )

        rule_report = eval_res["rule_report"]
        rl_report = eval_res["rl_report"]
        self.agent_statuses["Rule-Based Agent"]["last_score"] = rule_report.score_breakdown.final_score
        self.agent_statuses["RL Agent"]["last_score"] = rl_report.score_breakdown.final_score
        self.agent_statuses["Main Agent"]["last_decision"] = eval_res.get("decision_reason")

        winning_plan: Optional[CandidatePlanSpec] = eval_res.get("winning_plan")
        commit_info: Optional[Dict[str, Any]] = None

        if winning_plan is not None:
            # Revalidate right before atomic live commit!
            ok_live, reval_reason = orchestrator.revalidate_plan(winning_plan)
            if ok_live:
                # Remember RL choice metadata so actual Production outcome logs ACTUAL_PRODUCTION cleanly
                rl_plan: CandidatePlanSpec = eval_res["rl_plan"]
                self._active_rl_meta_by_batch[batch_id] = {
                    "winning_agent": winning_plan.agent_type,
                    "rl_was_winner": winning_plan.plan_id == rl_plan.plan_id,
                    "plan_id": winning_plan.plan_id,
                    "rl_plan_id": rl_plan.plan_id,
                    "rl_state_vec": rl_plan.rl_state_vec,
                    "rl_action_idx": rl_plan.rl_action_idx,
                    "predicted_score": eval_res["winning_report"].score_breakdown.final_score,
                }
                commit_info = orchestrator.apply_winning_plan(winning_plan)
                self._sync_accepted_orders_to_db(
                    winning_plan=winning_plan,
                    predicted_makespan_s=float(eval_res["winning_report"].predicted_makespan_s),
                )
                self.state = "COMMITTED"
                self._set_agents_status("ACTIVE_WAITING", batch_id=batch_id)
                self._update_batch_status_db(
                    batch_id,
                    "EXECUTING",
                    winning_plan_id=winning_plan.plan_id,
                    planning_status="EXECUTING",
                )
            else:
                eval_res["status"] = "REVALIDATION_DEFERRED"
                eval_res["decision_reason"] = (
                    f"Live state changed before commit ({reval_reason}); deferred safely."
                )
                winning_plan = None
                self.state = "SAFE_DEFER"
                self._set_agents_status("SAFE_DEFER", batch_id=batch_id)
                self._update_batch_status_db(batch_id, "FROZEN", planning_status="DEFERRED")
        else:
            self.state = "SAFE_DEFER"
            self._set_agents_status("SAFE_DEFER", batch_id=batch_id)
            self._update_batch_status_db(batch_id, "FROZEN", planning_status="DEFERRED")

        summary = {
            "status": eval_res["status"],
            "batch_id": batch_id,
            "decision_id": eval_res.get("decision_id"),
            "winning_agent": winning_plan.agent_type if winning_plan else None,
            "winning_plan_id": winning_plan.plan_id if winning_plan else None,
            "decision_reason": eval_res.get("decision_reason"),
            "tie_broken_by_time": eval_res.get("tie_broken_by_time", False),
            "rule_report": rule_report.to_dict(),
            "rl_report": rl_report.to_dict(),
            "rule_plan": eval_res["rule_plan"].to_dict(),
            "rl_plan": eval_res["rl_plan"].to_dict(),
            "commit_info": commit_info,
            "completed_at_ms": int(time.time() * 1000),
        }
        self.latest_result = summary
        return summary

    def _on_production_batch_completed(self, outcome: Dict[str, Any]) -> None:
        """Invoked automatically by ProductionOrchestrator when all batch orders deliver."""
        batch_id = outcome["batch_id"]
        self._ensure_db_bound()
        self.error_log.append_actual_outcome(
            batch_id=batch_id,
            actual_makespan_s=float(outcome["actual_makespan_s"]),
            actual_completion_pct=float(outcome["actual_completion_pct"]),
            actual_orders_per_s=float(outcome["actual_orders_per_s"]),
            actual_health_delta=float(outcome["actual_health_delta"]),
        )
        self._update_batch_status_db(batch_id, "COMPLETED")

        meta = self._active_rl_meta_by_batch.pop(batch_id, None)
        if meta and meta.get("rl_was_winner") and meta.get("rl_state_vec") is not None:
            actual_reward = (
                (float(outcome["actual_completion_pct"]) / 100.0)
                * max(0.2, 1.0 - float(outcome["actual_health_delta"]) / 5.0)
            )
            self.error_log.record_rl_experience(
                experience_type="ACTUAL_PRODUCTION",
                batch_id=batch_id,
                plan_id=str(meta["rl_plan_id"]),
                state_vec=list(meta["rl_state_vec"]),
                action_idx=int(meta["rl_action_idx"]),
                reward=round(actual_reward, 4),
                outcome={
                    "predicted_score": float(meta["predicted_score"]),
                    "actual_score": round(actual_reward * 100.0, 2),
                    "actual_makespan_s": float(outcome["actual_makespan_s"]),
                    "actual_completion_pct": float(outcome["actual_completion_pct"]),
                    "actual_health_delta": float(outcome["actual_health_delta"]),
                    "was_winner": True,
                    "is_safe": True,
                    "notes": "Observed real Production batch execution outcome",
                },
            )

    async def _worker_loop(self) -> None:
        while self._running:
            try:
                if self._queue and self._orchestrator is not None:
                    item = self._queue.popleft()
                    svc = None
                    try:
                        svc = get_ingestion_service()
                    except Exception:
                        svc = None
                    await asyncio.to_thread(
                        self.process_batch_sync,
                        self._orchestrator,
                        item["batch_id"],
                        item.get("orders"),
                        item.get("window_start_ms", 0),
                        item.get("window_end_ms", 0),
                        svc,
                    )
                else:
                    self.last_heartbeat_ms = int(time.time() * 1000)
                    for entry in self.agent_statuses.values():
                        entry["heartbeat_ms"] = self.last_heartbeat_ms
            except Exception as exc:
                logger.warning(f"BatchPlanningCoordinator tick error: {exc}")
                self.state = "WAITING_FOR_BATCH"
            await asyncio.sleep(0.5)

    def get_live_status(self) -> Dict[str, Any]:
        """Return full live dashboard snapshot for the Operations Agents tab."""
        from ..orders.batch import get_batch_collector

        self._ensure_db_bound()
        collector = get_batch_collector()
        now_ms = int(time.time() * 1000)
        window_remaining_s = (
            max(0.0, round((collector.current_window_end_ms - now_ms) / 1000.0, 1))
            if collector.current_batch_id
            else float(collector.window_seconds)
        )
        return {
            "coordinator_state": self.state,
            "running": self._running,
            "current_batch_id": self.current_batch_id,
            "fifo_queue_depth": len(self._queue),
            "queued_batches": [q["batch_id"] for q in list(self._queue)],
            "intake_window": {
                "active_batch_id": collector.current_batch_id,
                "window_seconds": collector.window_seconds,
                "window_start_ms": collector.current_window_start_ms,
                "window_end_ms": collector.current_window_end_ms,
                "remaining_seconds": window_remaining_s,
            },
            "agents": list(self.agent_statuses.values()),
            "latest_comparison": self.latest_result,
            "rl_registry": get_rl_registry_status(),
            "heartbeat_ms": self.last_heartbeat_ms or now_ms,
        }


_coordinator: Optional[BatchPlanningCoordinator] = None


def get_batch_planning_coordinator() -> BatchPlanningCoordinator:
    global _coordinator
    if _coordinator is None:
        _coordinator = BatchPlanningCoordinator()
    return _coordinator
