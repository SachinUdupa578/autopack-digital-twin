"""Sequential Twin-First Execution Gate & Dual-Model State Coordinator.

Enforces the strict non-simultaneous 3-stage closed-loop lifecycle in live mode:
1. TWIN_SIMULATING      (active_model = 'DIGITAL_TWIN') -> Virtual Twin runs candidate plan (~5s)
2. AGENT_EVALUATING     (active_model = 'NONE')         -> Main Agent presents comparison & choice (~2s)
3. PRODUCTION_EXECUTING (active_model = 'PRODUCTION')   -> Production floor executes approved plan

Guarantees that Digital Twin Simulation and Production Execution NEVER execute
the same batch concurrently. Direct headless orchestrator/unit-test calls
remain unaffected.
"""
from __future__ import annotations

import copy
import threading
import time
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from ..config.physical_baseline import get_physical_baseline

if TYPE_CHECKING:
    from ..orchestrator.engine import ProductionOrchestrator

STAGE_IDLE = "IDLE"
STAGE_TWIN_SIMULATING = "TWIN_SIMULATING"
STAGE_AGENT_EVALUATING = "AGENT_EVALUATING"
STAGE_PRODUCTION_EXECUTING = "PRODUCTION_EXECUTING"

MODEL_NONE = "NONE"
MODEL_DIGITAL_TWIN = "DIGITAL_TWIN"
MODEL_PRODUCTION = "PRODUCTION"

CANDIDATE_RULE_BASED = "RULE_BASED"
CANDIDATE_RL_AGENT = "RL_AGENT"


def _build_standby_boxes() -> List[Dict[str, Any]]:
    baseline = get_physical_baseline()
    sx, sy, sz = baseline.storage_coord_mm
    return [
        {
            "id": f"BOX-0{i + 1}",
            "state": "STORAGE",
            "current_node": "node-storage",
            "x_mm": sx,
            "y_mm": sy,
            "z_mm": sz,
            "fill_count": 0,
            "capacity": baseline.box_capacity,
            "contents": {"P1": 0, "P2": 0, "P3": 0, "P4": 0},
            "provenance": "observed",
            "observation_quality": "FRESH",
        }
        for i in range(baseline.box_fleet_size)
    ]


def build_standby_twin_state(base_state: Dict[str, Any]) -> Dict[str, Any]:
    """Return a clean idle/standby Digital Twin state with zero active box or ball execution."""
    standby = copy.deepcopy(base_state) if isinstance(base_state, dict) else {}
    standby["twin_model"] = "Digital Twin Model (Virtual Simulation)"
    standby["model_role"] = MODEL_DIGITAL_TWIN
    standby["is_active"] = False
    standby["observed_box_count"] = 0
    standby["observed_boxes"] = _build_standby_boxes()
    standby["observed_active_balls"] = []

    lines = standby.get("lines")
    if isinstance(lines, dict):
        for ln_data in lines.values():
            if isinstance(ln_data, dict):
                ln_data["conveyor_speed_mm_s"] = 0.0
                ln_data["utilization"] = 0.0
                if ln_data.get("condition") not in ("TRIPPED", "SENSOR_LOST", "STALE", "UNCERTAIN"):
                    ln_data["status"] = "STANDBY"
    return standby


def capture_twin_simulation_frames(
    live_orch: "ProductionOrchestrator",
    plan: Any,
    horizon_s: float = 120.0,
    max_frames: int = 55,
) -> List[Dict[str, Any]]:
    """Simulate a candidate plan in an isolated Digital Twin clone and capture playback keyframes.

    Never mutates `live_orch` or touches any database.
    """
    from ..telemetry.ingestion import TelemetryIngestionService

    sandbox = live_orch.clone_isolated_sandbox()
    sandbox.resume()
    ing = TelemetryIngestionService(seed=42)

    frames: List[Dict[str, Any]] = []
    if plan is None:
        frames.append(ing.twin_state(orchestrator=sandbox, force=True))
        return frames

    try:
        sandbox.apply_winning_plan(plan)
    except Exception:
        frames.append(ing.twin_state(orchestrator=sandbox, force=True))
        return frames

    # Capture initial frame + step in 0.25s increments until batch completes
    frames.append(ing.twin_state(orchestrator=sandbox, force=True))
    order_ids = [o.order_id for o in getattr(plan, "orders", [])]
    step_us = 250_000
    max_steps = max(1, int((horizon_s * 1_000_000) / step_us))

    for _ in range(max_steps):
        sandbox.advance(step_us)
        frames.append(ing.twin_state(orchestrator=sandbox, force=True))
        if order_ids and all(
            (sandbox.orders.get(oid) is not None and sandbox.orders[oid].state == "COMPLETED")
            for oid in order_ids
        ):
            break

    if len(frames) > max_frames:
        # Preserve frame 0 and final frame while sampling evenly in between
        sampled: List[Dict[str, Any]] = [frames[0]]
        interior = max_frames - 2
        span = len(frames) - 2
        for i in range(1, interior + 1):
            idx = int(round(i * span / (interior + 1)))
            sampled.append(frames[idx])
        sampled.append(frames[-1])
        frames = sampled

    return frames


class TwinExecutionGate:
    """Thread-safe state machine gating sequential 2-plan Twin Simulation -> Main Agent -> Production."""

    def __init__(
        self,
        twin_sim_duration_s: float = 8.0,
        agent_eval_duration_s: float = 2.75,
    ) -> None:
        self._lock = threading.Lock()
        self.twin_sim_duration_s: float = float(twin_sim_duration_s)
        self.agent_eval_duration_s: float = float(agent_eval_duration_s)

        self._stage: str = STAGE_IDLE
        self._active_model: str = MODEL_NONE
        self._batch_id: Optional[str] = None
        self._order_ids: List[str] = []
        self._active_candidate: Optional[str] = None
        self._candidate_index: Optional[int] = None
        self._candidate_total: int = 2
        self._candidate_progress_pct: int = 0
        self._twin_progress_pct: int = 0
        self._production_progress_pct: int = 0
        self._evaluation: Optional[Dict[str, Any]] = None
        self._candidate_runs: List[Dict[str, Any]] = []
        self._candidate_frames: List[List[Dict[str, Any]]] = []
        self._twin_frames: List[Dict[str, Any]] = []
        self._stage_started_at_ms: int = int(time.time() * 1000)
        self._last_twin_frame: Optional[Dict[str, Any]] = None

    def reset(self) -> None:
        with self._lock:
            self._stage = STAGE_IDLE
            self._active_model = MODEL_NONE
            self._batch_id = None
            self._order_ids = []
            self._active_candidate = None
            self._candidate_index = None
            self._candidate_total = 2
            self._candidate_progress_pct = 0
            self._twin_progress_pct = 0
            self._production_progress_pct = 0
            self._evaluation = None
            self._candidate_runs = []
            self._candidate_frames = []
            self._twin_frames = []
            self._last_twin_frame = None
            self._stage_started_at_ms = int(time.time() * 1000)

    def begin_twin_simulation(
        self,
        batch_id: str,
        order_ids: List[str],
        frames: Optional[List[Dict[str, Any]]] = None,
        candidate_trials: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        with self._lock:
            self._stage = STAGE_TWIN_SIMULATING
            self._active_model = MODEL_DIGITAL_TWIN
            self._batch_id = batch_id
            self._order_ids = list(order_ids)
            self._twin_progress_pct = 0
            self._candidate_progress_pct = 0
            self._production_progress_pct = 0
            self._evaluation = None

            if candidate_trials:
                self._candidate_total = len(candidate_trials)
                self._candidate_frames = [list(t.get("frames") or []) for t in candidate_trials]
                self._candidate_runs = [
                    {
                        "agent": t.get("agent"),
                        "label": t.get("label"),
                        "status": "SIMULATING" if idx == 0 else "PENDING",
                        "projected_makespan_s": t.get("projected_makespan_s"),
                        "score": t.get("score"),
                        "is_safe": t.get("is_safe"),
                        "line_assignments": copy.deepcopy(t.get("line_assignments") or []),
                        "risk_summary": t.get("risk_summary"),
                    }
                    for idx, t in enumerate(candidate_trials)
                ]
                self._candidate_index = 1
                self._active_candidate = str(candidate_trials[0].get("agent")) if candidate_trials[0].get("agent") else None
                self._twin_frames = list(self._candidate_frames[0]) if self._candidate_frames else []
            else:
                single_frames = list(frames or [])
                self._candidate_total = 1
                self._candidate_frames = [single_frames]
                self._candidate_runs = [
                    {
                        "agent": CANDIDATE_RULE_BASED,
                        "label": "Rule-Based Agent",
                        "status": "SIMULATING",
                        "projected_makespan_s": None,
                        "score": None,
                        "is_safe": True,
                        "line_assignments": [],
                        "risk_summary": None,
                    }
                ]
                self._candidate_index = 1
                self._active_candidate = CANDIDATE_RULE_BASED
                self._twin_frames = single_frames

            self._last_twin_frame = copy.deepcopy(self._twin_frames[0]) if self._twin_frames else None
            self._stage_started_at_ms = int(time.time() * 1000)

    def begin_twin_candidate(self, candidate_index: int) -> None:
        """Reset Digital Twin back to the initial batch-start snapshot for the next candidate trial."""
        with self._lock:
            if self._stage != STAGE_TWIN_SIMULATING:
                return
            total = max(1, len(self._candidate_runs))
            idx0 = max(0, min(total - 1, int(candidate_index) - 1))
            for i, run in enumerate(self._candidate_runs):
                if i < idx0:
                    run["status"] = "COMPLETED"
                elif i == idx0:
                    run["status"] = "SIMULATING"
                else:
                    run["status"] = "PENDING"
            self._candidate_index = idx0 + 1
            self._active_candidate = self._candidate_runs[idx0].get("agent")
            self._candidate_progress_pct = 0
            self._twin_progress_pct = int(round((idx0 / total) * 100))
            self._twin_frames = list(self._candidate_frames[idx0]) if idx0 < len(self._candidate_frames) else []
            self._last_twin_frame = copy.deepcopy(self._twin_frames[0]) if self._twin_frames else None

    def update_twin_candidate_progress(self, candidate_index: int, candidate_progress_pct: int) -> None:
        with self._lock:
            if self._stage != STAGE_TWIN_SIMULATING:
                return
            total = max(1, self._candidate_total)
            idx0 = max(0, min(total - 1, int(candidate_index) - 1))
            pct = max(0, min(100, int(candidate_progress_pct)))
            self._candidate_index = idx0 + 1
            if idx0 < len(self._candidate_runs):
                self._active_candidate = self._candidate_runs[idx0].get("agent")
                if pct >= 100:
                    self._candidate_runs[idx0]["status"] = "COMPLETED"
                else:
                    self._candidate_runs[idx0]["status"] = "SIMULATING"
            self._candidate_progress_pct = pct
            self._twin_progress_pct = max(
                0,
                min(100, int(round(((idx0 + (pct / 100.0)) / total) * 100))),
            )
            frames = self._candidate_frames[idx0] if idx0 < len(self._candidate_frames) else self._twin_frames
            if frames:
                f_idx = min(
                    len(frames) - 1,
                    int((pct / 100.0) * (len(frames) - 1)),
                )
                self._last_twin_frame = copy.deepcopy(frames[f_idx])

    def update_twin_progress(self, progress_pct: int) -> None:
        with self._lock:
            if self._stage != STAGE_TWIN_SIMULATING:
                return
            pct = max(0, min(100, int(progress_pct)))
            self._twin_progress_pct = pct
            self._candidate_progress_pct = pct
            if self._twin_frames:
                idx = min(
                    len(self._twin_frames) - 1,
                    int((pct / 100.0) * (len(self._twin_frames) - 1)),
                )
                self._last_twin_frame = copy.deepcopy(self._twin_frames[idx])

    def begin_agent_evaluation(
        self,
        batch_id: str,
        order_ids: List[str],
        evaluation: Dict[str, Any],
    ) -> None:
        with self._lock:
            self._stage = STAGE_AGENT_EVALUATING
            self._active_model = MODEL_NONE
            self._batch_id = batch_id
            self._order_ids = list(order_ids)
            self._active_candidate = None
            self._candidate_index = None
            self._candidate_progress_pct = 100
            self._twin_progress_pct = 100
            self._production_progress_pct = 0
            for run in self._candidate_runs:
                run["status"] = "COMPLETED"
            self._evaluation = copy.deepcopy(evaluation)
            if self._last_twin_frame is not None:
                self._last_twin_frame = build_standby_twin_state(self._last_twin_frame)
            elif self._twin_frames:
                self._last_twin_frame = build_standby_twin_state(self._twin_frames[-1])
            self._stage_started_at_ms = int(time.time() * 1000)

    def begin_production_execution(
        self,
        batch_id: str,
        order_ids: List[str],
        evaluation: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            self._stage = STAGE_PRODUCTION_EXECUTING
            self._active_model = MODEL_PRODUCTION
            self._batch_id = batch_id
            self._order_ids = list(order_ids)
            self._active_candidate = None
            self._candidate_index = None
            self._candidate_progress_pct = 100
            self._twin_progress_pct = 100
            self._production_progress_pct = 0
            for run in self._candidate_runs:
                run["status"] = "COMPLETED"
            if evaluation is not None:
                self._evaluation = copy.deepcopy(evaluation)
            # Clear active twin motion frames so Digital Twin remains strictly idle/standby
            if self._last_twin_frame is not None:
                self._last_twin_frame = build_standby_twin_state(self._last_twin_frame)
            self._twin_frames = []
            self._candidate_frames = []
            self._stage_started_at_ms = int(time.time() * 1000)

    def update_production_progress(self, progress_pct: int) -> None:
        with self._lock:
            if self._stage != STAGE_PRODUCTION_EXECUTING:
                return
            self._production_progress_pct = max(0, min(100, int(progress_pct)))

    def finish_to_idle(self) -> None:
        self.reset()

    def _serialize_pipeline_locked(self, queued_batches_count: int = 0) -> Dict[str, Any]:
        return {
            "stage": self._stage,
            "active_model": self._active_model,
            "batch_id": self._batch_id,
            "order_ids": list(self._order_ids),
            "active_candidate": self._active_candidate,
            "candidate_index": self._candidate_index,
            "candidate_total": self._candidate_total,
            "candidate_progress_pct": self._candidate_progress_pct,
            "twin_progress_pct": self._twin_progress_pct,
            "candidate_runs": copy.deepcopy(self._candidate_runs),
            "production_progress_pct": self._production_progress_pct,
            "evaluation": copy.deepcopy(self._evaluation),
            "stage_started_at_ms": self._stage_started_at_ms,
            "queued_batches_count": int(queued_batches_count),
        }

    def get_pipeline_snapshot(self, queued_batches_count: int = 0) -> Dict[str, Any]:
        with self._lock:
            return self._serialize_pipeline_locked(queued_batches_count=queued_batches_count)

    def build_dual_payload(
        self,
        base_production_state: Dict[str, Any],
        queued_batches_count: int = 0,
    ) -> Dict[str, Any]:
        """Build `digital_twin_state`, `production_state`, and `execution_pipeline` payloads."""
        now_s = time.time()
        now_ms = int(now_s * 1000)

        with self._lock:
            stage = self._stage
            pipeline = self._serialize_pipeline_locked(queued_batches_count=queued_batches_count)

            if stage == STAGE_TWIN_SIMULATING and self._last_twin_frame is not None:
                twin_state_out = copy.deepcopy(self._last_twin_frame)
                twin_state_out["twin_model"] = "Digital Twin Model (Virtual Simulation)"
                twin_state_out["model_role"] = MODEL_DIGITAL_TWIN
                twin_state_out["is_active"] = True
                twin_state_out["timestamp"] = now_s
                twin_state_out["timestamp_ms"] = now_ms
            elif stage == STAGE_AGENT_EVALUATING and self._last_twin_frame is not None:
                twin_state_out = build_standby_twin_state(self._last_twin_frame)
                twin_state_out["timestamp"] = now_s
                twin_state_out["timestamp_ms"] = now_ms
            else:
                # IDLE or PRODUCTION_EXECUTING: Digital Twin MUST remain strictly idle/standby
                twin_state_out = build_standby_twin_state(base_production_state)
                twin_state_out["timestamp"] = now_s
                twin_state_out["timestamp_ms"] = now_ms

        prod_state_out = copy.deepcopy(base_production_state) if isinstance(base_production_state, dict) else {}
        prod_state_out["twin_model"] = "Production Model (Physical Factory)"
        prod_state_out["model_role"] = MODEL_PRODUCTION
        prod_state_out["is_active"] = bool(
            stage == STAGE_PRODUCTION_EXECUTING
            or (stage == STAGE_IDLE and (prod_state_out.get("observed_box_count") or 0) > 0)
        )

        return {
            "digital_twin_state": twin_state_out,
            "production_state": prod_state_out,
            "execution_pipeline": pipeline,
        }


_twin_gate: Optional[TwinExecutionGate] = None


def get_twin_execution_gate() -> TwinExecutionGate:
    global _twin_gate
    if _twin_gate is None:
        _twin_gate = TwinExecutionGate()
    return _twin_gate
