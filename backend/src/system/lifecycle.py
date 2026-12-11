"""System Lifecycle Manager — STOPPED / STARTING / RUNNING / PAUSING / PAUSED / STOPPING / ERROR.

Gated by single global START SYSTEM button (ADMIN only).
Reads authoritative readiness, starts the 60-second batch collector, outbox processor,
and orchestrator step loop.
"""
from __future__ import annotations

import asyncio
import logging
import time
from enum import Enum
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# Live simulation pacing multiplier (1.0 => 1:1 monotonic real-time clock).
LIVE_SIM_PACING_SCALE = 1.0


class SystemState(str, Enum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSING = "PAUSING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    ERROR = "ERROR"


class ReadinessCheck:
    def __init__(self, name: str, required: bool = True):
        self.name = name
        self.required = required
        self.passed: Optional[bool] = None
        self.detail: str = ""
        self.checked_at: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "required": self.required,
            "passed": self.passed,
            "detail": self.detail,
            "checked_at": self.checked_at,
        }


class SystemLifecycleManager:
    """Thread-safe system lifecycle manager with readiness gating."""

    def __init__(self):
        self._state: SystemState = SystemState.STOPPED
        self._state_changed_at: float = time.time()
        self._error_detail: Optional[str] = None
        self._background_task: Optional[asyncio.Task] = None
        self._checks: List[ReadinessCheck] = self._build_checks()
        self._lock = asyncio.Lock()
        self.enable_sequential_twin_gate: bool = True

    def _build_checks(self) -> List[ReadinessCheck]:
        return [
            ReadinessCheck("sqlite_db"),
            ReadinessCheck("orchestrator"),
            ReadinessCheck("3_production_lines"),
            ReadinessCheck("12_hoppers"),
            ReadinessCheck("inventory_conservation"),
            ReadinessCheck("rule_scheduler"),
            ReadinessCheck("path_graph"),
            ReadinessCheck("telemetry_service"),
            ReadinessCheck("websocket_handler"),
            ReadinessCheck("batch_collector"),
            ReadinessCheck("outbox_processor"),
        ]

    @property
    def state(self) -> SystemState:
        return self._state

    @property
    def is_running(self) -> bool:
        return self._state == SystemState.RUNNING

    @property
    def error_detail(self) -> Optional[str]:
        return self._error_detail

    def to_dict(self) -> dict:
        return {
            "state": self._state.value,
            "state_changed_at": self._state_changed_at,
            "error_detail": self._error_detail,
            "readiness_checks": [c.to_dict() for c in self._checks],
            "all_checks_passed": all(c.passed for c in self._checks if c.required),
        }

    async def run_readiness_checks(self) -> bool:
        """Execute all readiness checks. Returns True if all required checks pass."""
        for check in self._checks:
            check.passed = None
            check.detail = ""
            check.checked_at = None

        checks_map = {c.name: c for c in self._checks}

        # 1. SQLite DB
        c = checks_map["sqlite_db"]
        try:
            from ..db.database import init_db, verify_asset_count, verify_six_boxes, verify_schema_version
            await init_db()
            ok_ver, msg_ver, _ = await verify_schema_version()
            ok_assets, msg_assets = await verify_asset_count()
            ok_boxes, msg_boxes = await verify_six_boxes()
            if ok_ver and ok_assets and ok_boxes:
                c.passed = True
                c.detail = f"SQLite WAL ready: {msg_ver}; {msg_assets}; {msg_boxes}"
            else:
                c.passed = False
                c.detail = f"DB verification failed: ver={ok_ver}, assets={ok_assets}, boxes={ok_boxes}"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 2. Orchestrator
        c = checks_map["orchestrator"]
        try:
            from ..orchestrator.instance import get_orchestrator
            orch = get_orchestrator()
            c.passed = orch is not None and hasattr(orch, "advance")
            c.detail = "ProductionOrchestrator singleton ready with advance() API"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 3. 3 production lines
        c = checks_map["3_production_lines"]
        try:
            from ..orchestrator.instance import get_orchestrator
            orch = get_orchestrator()
            hopper_ids = set(b.original_hopper_id for b in orch.ledger._balls.values())
            line_ids = set(int(h.split('L')[1].split('-')[0]) for h in hopper_ids if 'L' in h)
            c.passed = len(line_ids) == 3
            c.detail = f"Lines detected: {sorted(line_ids)}"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 4. 12 hoppers
        c = checks_map["12_hoppers"]
        try:
            from ..orchestrator.instance import get_orchestrator
            orch = get_orchestrator()
            hopper_ids = set(b.original_hopper_id for b in orch.ledger._balls.values())
            c.passed = len(hopper_ids) == 12
            c.detail = f"Hoppers configured: {len(hopper_ids)}"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 5. Inventory conservation
        c = checks_map["inventory_conservation"]
        try:
            from ..orchestrator.instance import get_orchestrator
            orch = get_orchestrator()
            conserved = orch.ledger.verify_conservation()
            c.passed = conserved
            c.detail = "Ball count conservation verified" if conserved else "Ball count conservation FAILED"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 6. Rule scheduler
        c = checks_map["rule_scheduler"]
        try:
            from ..agents.rule_based.agent import RuleBasedAgent
            agent = RuleBasedAgent()
            c.passed = agent is not None
            c.detail = "RuleBasedAgent loaded"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 7. Path graph (full reachability & directionality validation)
        c = checks_map["path_graph"]
        try:
            from ..orchestrator.instance import get_orchestrator
            orch = get_orchestrator()
            issues = orch.graph.validate()
            node_count = len(orch.graph.nodes)
            edge_count = len(orch.graph.edges)
            if not issues and node_count > 0 and len(orch.boxes) == 6:
                c.passed = True
                c.detail = f"Path graph valid: {node_count} nodes, {edge_count} edges, 6 boxes"
            else:
                c.passed = False
                c.detail = f"Path graph invalid: {issues or 'missing boxes'}"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 8. Telemetry service
        c = checks_map["telemetry_service"]
        try:
            from ..telemetry.ingestion import get_ingestion_service
            svc = get_ingestion_service()
            c.passed = svc is not None
            c.detail = "Virtual telemetry ingestion service ready"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 9. WebSocket handler
        c = checks_map["websocket_handler"]
        try:
            from ..security import validate_and_consume_ws_ticket
            c.passed = callable(validate_and_consume_ws_ticket)
            c.detail = "WebSocket ticket auth handler ready"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 10. Batch Collector
        c = checks_map["batch_collector"]
        try:
            from ..orders.batch import get_batch_collector
            collector = get_batch_collector()
            c.passed = collector is not None
            c.detail = "60-second order batch collector ready"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        # 11. Outbox Processor
        c = checks_map["outbox_processor"]
        try:
            from ..outbox.processor import get_outbox_processor
            outbox = get_outbox_processor()
            c.passed = outbox is not None
            c.detail = "Durable outbox processor ready"
        except Exception as e:
            c.passed = False
            c.detail = str(e)
        c.checked_at = time.time()

        all_pass = all(ch.passed for ch in self._checks if ch.required)
        return all_pass

    async def start(self) -> Dict:
        """Transition STOPPED -> STARTING -> RUNNING."""
        if self._state == SystemState.RUNNING:
            return {"ok": True, "state": self._state.value, "detail": "Already running"}
        if self._state == SystemState.STARTING:
            return {"ok": False, "state": self._state.value, "detail": "Start already in progress"}
        if self._state == SystemState.STOPPING:
            return {"ok": False, "state": self._state.value, "detail": "Stop in progress; wait and retry"}

        self._state = SystemState.STARTING
        self._state_changed_at = time.time()
        self._error_detail = None

        all_pass = await self.run_readiness_checks()
        if not all_pass:
            failed = [c.name for c in self._checks if c.required and not c.passed]
            self._state = SystemState.ERROR
            self._state_changed_at = time.time()
            self._error_detail = f"Readiness checks failed: {failed}"
            return {"ok": False, "state": self._state.value, "detail": self._error_detail}

        # Start background workers: batch collector, outbox processor, 3-agent coordinator, simulation loop
        from ..orders.batch import get_batch_collector
        from ..orchestrator.instance import get_orchestrator
        from ..agents.coordinator import get_batch_planning_coordinator

        collector = get_batch_collector()
        collector.start()
        try:
            from ..outbox.processor import get_outbox_processor
            get_outbox_processor().start()
        except Exception as exc:
            logger.warning(f"Outbox processor skipped at start: {exc}")

        orch = get_orchestrator()
        try:
            from ..scenarios.engine import get_live_scenario_controller
            if get_live_scenario_controller().active_scenario is None and getattr(orch, "_active_live_scenario", None) is None:
                recovered = orch.recover_all_orphaned_faults(reset_temps=True, persist=bool(orch.db_path))
                if recovered > 0:
                    from ..alarms.service import get_alarm_service
                    get_alarm_service().clear_fault_alarms(orch.db_path)
        except Exception as exc:
            logger.warning(f"Orphaned fault cleanup warning at start: {exc}")
        try:
            from ..api.routes.sessions import get_current_conditions_dict
            orch.apply_operating_conditions(get_current_conditions_dict())
        except Exception:
            pass
        orch.resume()
        coord = get_batch_planning_coordinator()
        coord.enable_sequential_twin_gate = self.enable_sequential_twin_gate
        coord.start(orch)

        self._state = SystemState.RUNNING
        self._state_changed_at = time.time()
        self._start_background_worker()

        return {"ok": True, "state": self._state.value, "detail": "System started"}

    async def pause(self) -> Dict:
        """Transition RUNNING -> PAUSED."""
        if self._state != SystemState.RUNNING:
            return {"ok": False, "state": self._state.value, "detail": f"Cannot pause from {self._state.value}"}
        
        self._state = SystemState.PAUSED
        self._state_changed_at = time.time()
        try:
            from ..orchestrator.instance import get_orchestrator
            orch = get_orchestrator()
            orch.pause()
            if orch.db_path:
                orch.save_checkpoint_to_db()
        except Exception as e:
            logger.warning(f"Orchestrator pause warning: {e}")
        return {"ok": True, "state": self._state.value, "detail": "System paused"}

    async def resume(self) -> Dict:
        """Transition PAUSED -> RUNNING."""
        if self._state != SystemState.PAUSED:
            return {"ok": False, "state": self._state.value, "detail": f"Cannot resume from {self._state.value}"}
        
        self._state = SystemState.RUNNING
        self._state_changed_at = time.time()
        try:
            from ..orchestrator.instance import get_orchestrator
            get_orchestrator().resume()
        except Exception as e:
            logger.warning(f"Orchestrator resume warning: {e}")
        return {"ok": True, "state": self._state.value, "detail": "System resumed"}

    async def stop(self) -> Dict:
        """Transition RUNNING/PAUSED -> STOPPING -> STOPPED."""
        if self._state == SystemState.STOPPED:
            return {"ok": True, "state": self._state.value, "detail": "Already stopped"}
        if self._state == SystemState.STOPPING:
            return {"ok": False, "state": self._state.value, "detail": "Stop already in progress"}

        self._state = SystemState.STOPPING
        self._state_changed_at = time.time()

        failures = []

        # Stop background workers
        try:
            await self._stop_background_worker()
        except Exception as e:
            failures.append(f"background_worker: {e}")

        try:
            from ..orders.batch import get_batch_collector
            await get_batch_collector().stop()
        except Exception as e:
            failures.append(f"batch_collector: {e}")

        try:
            from ..agents.coordinator import get_batch_planning_coordinator
            await get_batch_planning_coordinator().stop()
        except Exception as e:
            failures.append(f"agent_coordinator: {e}")

        try:
            from .twin_gate import get_twin_execution_gate
            get_twin_execution_gate().reset()
        except Exception:
            pass

        try:
            from ..outbox.processor import get_outbox_processor
            await get_outbox_processor().stop()
        except Exception as e:
            logger.warning(f"outbox_processor stop warning: {e}")

        try:
            from ..orchestrator.instance import get_orchestrator
            orch = get_orchestrator()
            orch.pause()
            if orch.db_path:
                orch.save_checkpoint_to_db()
        except Exception as e:
            failures.append(f"orchestrator: {e}")

        if failures:
            self._state = SystemState.ERROR
            self._state_changed_at = time.time()
            self._error_detail = f"Stop incomplete: {'; '.join(failures)}"
            logger.error(f"System stop had failures: {failures}")
            return {"ok": False, "state": self._state.value, "detail": self._error_detail}

        self._state = SystemState.STOPPED
        self._state_changed_at = time.time()
        self._error_detail = None
        return {"ok": True, "state": self._state.value, "detail": "System stopped"}

    def _start_background_worker(self):
        """Launch background asyncio simulation advance task."""
        if self._background_task and not self._background_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._background_task = loop.create_task(self._simulation_loop())
        except RuntimeError as e:
            logger.error(f"_start_background_worker called outside async context: {e}")

    async def _stop_background_worker(self):
        if self._background_task and not self._background_task.done():
            self._background_task.cancel()
            try:
                await self._background_task
            except asyncio.CancelledError:
                pass
        self._background_task = None

    async def _simulation_loop(self):
        """Advance production simulation on a 1:1 monotonic real-time clock while RUNNING."""
        from ..orchestrator.instance import get_orchestrator
        from ..alarms.service import get_alarm_service
        from ..telemetry.history import record_telemetry_snapshot

        last_wall = time.monotonic()
        last_ckpt_wall = last_wall

        while self._state in (SystemState.RUNNING, SystemState.PAUSED):
            now_wall = time.monotonic()
            if self._state == SystemState.RUNNING:
                elapsed_s = max(0.0, min(0.5, now_wall - last_wall))
                step_us = int(elapsed_s * 1_000_000 * LIVE_SIM_PACING_SCALE)
                last_wall = now_wall
                try:
                    orch = get_orchestrator()
                    if not orch.sim.is_paused and step_us > 0:
                        orch.advance(step_us)

                    if orch.db_path and (now_wall - last_ckpt_wall) >= 5.0:
                        orch.save_checkpoint_to_db()
                        last_ckpt_wall = now_wall

                    # Ingest and record telemetry snapshot
                    svc = None
                    try:
                        from ..telemetry.ingestion import get_ingestion_service
                        svc = get_ingestion_service()
                        svc.refresh(orchestrator=orch)
                        snapshot = svc.snapshot()
                        await record_telemetry_snapshot(snapshot)
                    except Exception:
                        pass

                    # Evaluate alarms & automatic protection
                    try:
                        alarm_svc = get_alarm_service()
                        alarm_svc.check_conditions(orch, ingestion_service=svc)
                    except Exception:
                        pass

                except Exception as e:
                    logger.error(f"Simulation loop fatal engine error: {e}")
                    self._error_detail = f"Simulation engine failure: {e}"
                    self._state = SystemState.ERROR
                    self._state_changed_at = time.time()
                    break
            else:
                last_wall = now_wall

            await asyncio.sleep(0.1)


# Module-level singleton
_lifecycle_manager: Optional[SystemLifecycleManager] = None


def get_lifecycle_manager() -> SystemLifecycleManager:
    global _lifecycle_manager
    if _lifecycle_manager is None:
        _lifecycle_manager = SystemLifecycleManager()
    return _lifecycle_manager
