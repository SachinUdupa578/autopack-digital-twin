"""AutoPack Genuine Masked PPO Batch Scheduler (NumPy + Gymnasium).

Implements an Actor-Critic Masked PPO policy over batch-level scheduling
decisions using Gymnasium (`AutoPackBatchEnv`) and NumPy (`MaskableActorCriticPPO`).
Note: PyTorch / Stable-Baselines3 are not installed in this runtime, so policy
gradients, GAE-lambda advantages, clipped surrogate losses, critic regression,
entropy bonus, and Adam optimization are implemented directly in NumPy.

Also provides:
- Hard action masking for unavailable/faulted lines and permanently blocked plans
- Vectorized feature extraction (`extract_batch_state_vector`) from `BatchBaselineSnapshot`
- Plan decoding (`decode_action_to_plan`) into a complete `CandidatePlanSpec`
- Safe candidate training, held-out validation gating, checkpoint versioning,
  model registry promotion, and rollback (`train_candidate_and_maybe_promote`,
  `rollback_active_model`).
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, TYPE_CHECKING

import gymnasium as gym
import numpy as np
from gymnasium import spaces

from backend.src.agents.plan_builder import (
    assemble_candidate_plan,
    get_feed_availability_matrix,
)
from backend.src.agents.plan_contracts import (
    BatchBaselineSnapshot,
    CandidatePlanSpec,
    PlanningOrderSpec,
)

if TYPE_CHECKING:
    from backend.src.agents.error_log import SharedErrorLogService

OBS_DIM = 24
ACTION_DIM = 12
ACTION_DESCRIPTIONS = {
    0: "Pref L1 | Eco 0.80x | Consolidate",
    1: "Pref L1 | Eco 0.80x | Spread Wear",
    2: "Pref L1 | Nominal 1.00x | Consolidate",
    3: "Pref L1 | Nominal 1.00x | Spread Wear",
    4: "Pref L2 | Eco 0.80x | Consolidate",
    5: "Pref L2 | Eco 0.80x | Spread Wear",
    6: "Pref L2 | Nominal 1.00x | Consolidate",
    7: "Pref L2 | Nominal 1.00x | Spread Wear",
    8: "Pref L3 | Eco 0.80x | Consolidate",
    9: "Pref L3 | Eco 0.80x | Spread Wear",
    10: "Pref L3 | Nominal 1.00x | Consolidate",
    11: "Pref L3 | Nominal 1.00x | Spread Wear",
}

CHECKPOINT_DIR = Path(__file__).resolve().parent / "checkpoints"
ACTIVE_POINTER_PATH = CHECKPOINT_DIR / "active_ppo_model.json"
DEFAULT_CHECKPOINT_PATH = CHECKPOINT_DIR / "ppo_batch_v1.json"


# ── Observation & Decoding Helpers ──────────────────────────────────────────

def extract_batch_state_vector(baseline: BatchBaselineSnapshot) -> np.ndarray:
    """Extract deterministic 24-D float32 feature vector from BatchBaselineSnapshot."""
    vec = np.zeros(OBS_DIM, dtype=np.float32)

    for idx, ln in enumerate((1, 2, 3)):
        hopper_stocks = [
            float(baseline.available_hopper_stock.get(f"hopper-L{ln}-{sku}", 0))
            for sku in ("P1", "P2", "P3", "P4")
        ]
        min_stock_ratio = min(hopper_stocks) / 294.0 if hopper_stocks else 0.0

        line_assets = [
            f"L{ln}_PRODUCT_CONVEYOR",
            f"L{ln}_BOX_BRANCH",
            f"L{ln}_P1_FEED",
            f"L{ln}_P2_FEED",
            f"L{ln}_P3_FEED",
            f"L{ln}_P4_FEED",
        ]
        healths = [
            float(baseline.asset_states.get(aid, {}).get("health_score", 100.0)) / 100.0
            for aid in line_assets
        ]
        temps = [
            float(baseline.asset_states.get(aid, {}).get("temperature_c", 26.0))
            for aid in line_assets
        ]
        line_q = float(baseline.active_commitments.get("line_queues", {}).get(ln, 0))
        conv_st = baseline.asset_states.get(f"L{ln}_PRODUCT_CONVEYOR", {})
        branch_st = baseline.asset_states.get(f"L{ln}_BOX_BRANCH", {})
        is_avail = (
            0.0
            if (
                ln in baseline.unavailable_lines
                or conv_st.get("protected_stopped")
                or branch_st.get("protected_stopped")
                or conv_st.get("fault_code")
                or branch_st.get("fault_code")
            )
            else 1.0
        )

        vec[idx] = float(np.clip(min_stock_ratio, 0.0, 1.0))
        vec[3 + idx] = float(np.clip(sum(healths) / len(healths), 0.0, 1.0))
        vec[6 + idx] = float(np.clip(min(healths), 0.0, 1.0))
        vec[9 + idx] = float(np.clip((max(temps) - 25.0) / 60.0, 0.0, 1.5))
        vec[12 + idx] = float(np.clip(line_q / 6.0, 0.0, 1.5))
        vec[15 + idx] = is_avail

    n_orders = len(baseline.orders)
    total_balls = sum(o.total_balls for o in baseline.orders)
    rush_count = sum(1 for o in baseline.orders if o.order_type == "rush")
    active_boxes = len(baseline.active_commitments.get("active_boxes", []))

    vec[18] = float(np.clip(n_orders / 6.0, 0.0, 1.5))
    vec[19] = float(np.clip(total_balls / 240.0, 0.0, 1.5))
    vec[20] = float(rush_count / max(1, n_orders))
    vec[21] = float(np.clip(len(baseline.free_box_ids) / 6.0, 0.0, 1.0))
    vec[22] = float(np.clip(active_boxes / 6.0, 0.0, 1.0))
    vec[23] = float(np.clip(len(baseline.blocked_constraints) / 10.0, 0.0, 1.0))
    return vec


def compute_baseline_action_mask(
    baseline: BatchBaselineSnapshot,
    avoid_assets: Optional[Set[str]] = None,
) -> np.ndarray:
    """Compute hard boolean action mask [ACTION_DIM] for a BatchBaselineSnapshot."""
    avail_matrix = get_feed_availability_matrix(baseline, avoid_assets=avoid_assets)
    needed_skus: Set[str] = {
        sku
        for o in baseline.orders
        for sku, qty in o.items.items()
        if int(qty) > 0
    }

    mask = np.zeros(ACTION_DIM, dtype=bool)
    for action_idx in range(ACTION_DIM):
        pref_line = (action_idx // 4) + 1
        conv_st = baseline.asset_states.get(f"L{pref_line}_PRODUCT_CONVEYOR", {})
        br_st = baseline.asset_states.get(f"L{pref_line}_BOX_BRANCH", {})
        if (
            pref_line in baseline.unavailable_lines
            or conv_st.get("protected_stopped")
            or br_st.get("protected_stopped")
            or conv_st.get("fault_code")
            or br_st.get("fault_code")
        ):
            continue

        # Check at least one needed SKU (or any SKU if checking idle batch) is eligible
        if not needed_skus:
            line_has_any = any(avail_matrix[(pref_line, s)][0] for s in ("P1", "P2", "P3", "P4"))
        else:
            line_has_any = any(
                avail_matrix[(pref_line, sku)][0] and avail_matrix[(pref_line, sku)][1] > 0
                for sku in needed_skus
            )
        if line_has_any:
            mask[action_idx] = True

    if not mask.any():
        # Safe fallback: unmask nominal/eco strategies on lines that aren't globally down
        for ln in (1, 2, 3):
            if ln not in baseline.unavailable_lines:
                base = (ln - 1) * 4
                mask[base: base + 4] = True
    if not mask.any():
        mask[:] = True
    return mask


def decode_action_to_plan(
    baseline: BatchBaselineSnapshot,
    action_idx: int,
    policy_version: str,
    state_vec: List[float],
    avoid_assets: Optional[Set[str]] = None,
    reasoning_prefix: str = "",
) -> CandidatePlanSpec:
    """Convert a discrete PPO strategy action (0..11) into a full CandidatePlanSpec."""
    pref_line = (int(action_idx) // 4) + 1
    speed_mode = (int(action_idx) % 4) // 2  # 0 = 0.80x eco, 1 = 1.00x nominal
    balance_mode = int(action_idx) % 2       # 0 = consolidate, 1 = spread wear

    avail_matrix = get_feed_availability_matrix(baseline, avoid_assets=avoid_assets)
    stock_rem = dict(baseline.available_hopper_stock)
    line_ball_load: Dict[int, int] = {
        ln: int(baseline.active_commitments.get("line_queues", {}).get(ln, 0)) * 8
        for ln in (1, 2, 3)
    }
    line_order_count: Dict[int, int] = {
        ln: int(baseline.active_commitments.get("line_queues", {}).get(ln, 0))
        for ln in (1, 2, 3)
    }

    prioritized_orders = sorted(
        baseline.orders,
        key=lambda o: (
            0 if o.order_type == "rush" else 1,
            o.deadline_us if o.deadline_us > 0 else 10**18,
            o.created_at_us,
            o.order_id,
        ),
    )

    order_choices: Dict[str, List[Tuple[int, str, int]]] = {}
    summary_parts: List[str] = []

    for ord_spec in prioritized_orders:
        choices: List[Tuple[int, str, int]] = []
        lines_in_order: Set[int] = set()
        sku_items = sorted(
            [(sku, int(qty)) for sku, qty in ord_spec.items.items() if int(qty) > 0],
            key=lambda kv: (-kv[1], kv[0]),
        )

        for sku, qty in sku_items:
            best_score = -1e9
            chosen_ln: Optional[int] = None

            for ln in (1, 2, 3):
                ok, _, _ = avail_matrix[(ln, sku)]
                rem = int(stock_rem.get(f"hopper-L{ln}-{sku}", 0))
                if not ok or rem < qty:
                    continue

                fid = f"L{ln}_{sku}_FEED"
                cid = f"L{ln}_PRODUCT_CONVEYOR"
                f_h = float(baseline.asset_states.get(fid, {}).get("health_score", 100.0)) / 100.0
                c_h = float(baseline.asset_states.get(cid, {}).get("health_score", 100.0)) / 100.0
                t_c = max(
                    float(baseline.asset_states.get(fid, {}).get("temperature_c", 26.0)),
                    float(baseline.asset_states.get(cid, {}).get("temperature_c", 26.0)),
                )
                temp_score = max(0.0, min(1.0, (80.0 - t_c) / 55.0))
                # Apply preferred-line bias primarily for initial tie-breaking so healthy lines are never starved
                pref_bonus = (0.14 if line_order_count[ln] == 0 else 0.02) if ln == pref_line else 0.0
                consolidate_bonus = (0.16 if ln in lines_in_order else 0.0) if balance_mode == 0 else 0.0
                load_weight = 0.65 if balance_mode == 0 else 0.95
                order_pen = 0.22 * max(0, line_order_count[ln] - (1 if ln in lines_in_order else 0))
                load_pen = min(0.85, line_ball_load[ln] / 70.0) * load_weight + order_pen

                score = 0.38 * min(f_h, c_h) + 0.25 * temp_score + pref_bonus + consolidate_bonus - load_pen
                if score > best_score:
                    best_score = score
                    chosen_ln = ln

            if chosen_ln is not None:
                choices.append((chosen_ln, sku, qty))
                stock_rem[f"hopper-L{chosen_ln}-{sku}"] -= qty
                line_ball_load[chosen_ln] += qty
                if chosen_ln not in lines_in_order:
                    line_order_count[chosen_ln] += 1
                lines_in_order.add(chosen_ln)
            else:
                # Split across eligible lines if single hopper insufficient
                need = qty
                candidates = []
                for ln in (1, 2, 3):
                    ok, _, _ = avail_matrix[(ln, sku)]
                    rem = int(stock_rem.get(f"hopper-L{ln}-{sku}", 0))
                    if ok and rem > 0:
                        f_h = float(baseline.asset_states.get(f"L{ln}_{sku}_FEED", {}).get("health_score", 100.0))
                        candidates.append((f_h + (20.0 if ln == pref_line else 0.0), ln, rem))
                candidates.sort(key=lambda t: (-t[0], t[1]))
                for _, ln, rem in candidates:
                    if need <= 0:
                        break
                    take = min(need, rem)
                    choices.append((ln, sku, take))
                    stock_rem[f"hopper-L{ln}-{sku}"] -= take
                    line_ball_load[ln] += take
                    if ln not in lines_in_order:
                        line_order_count[ln] += 1
                    lines_in_order.add(ln)
                    need -= take

        order_choices[ord_spec.order_id] = choices
        summary_parts.append(f"{ord_spec.order_id}->L{sorted(lines_in_order)}")

    speed_mult = 0.80 if speed_mode == 0 else 1.00
    line_speeds = {
        ln: round(max(25.0, float(baseline.conveyor_speeds_mm_s.get(ln, 50.0)) * speed_mult), 2)
        for ln in (1, 2, 3)
    }
    main_speed = round(max(30.0, float(baseline.conveyor_speeds_mm_s.get("main", 60.0)) * speed_mult), 2)
    disp_rate = round(
        max(0.5, float(baseline.dispense_rate_balls_per_s or 1.0) * (0.85 if speed_mode == 0 else 1.0)),
        3,
    )

    desc = ACTION_DESCRIPTIONS.get(int(action_idx), f"Action {action_idx}")
    reasoning = (
        f"{reasoning_prefix}PPO policy ({desc}): "
        + ", ".join(summary_parts[:4])
        + (" ..." if len(summary_parts) > 4 else "")
    )

    return assemble_candidate_plan(
        baseline=baseline,
        agent_type="RL Agent",
        agent_version=policy_version,
        order_feed_choices=order_choices,
        dispense_rate_balls_per_s=disp_rate,
        line_speeds_mm_s=line_speeds,
        main_speed_mm_s=main_speed,
        reasoning=reasoning,
        avoid_assets=avoid_assets,
        rl_action_idx=int(action_idx),
        rl_state_vec=[round(float(x), 5) for x in state_vec],
    )


# ── Synthetic Twin-Calibrated Gymnasium Environment ─────────────────────────

def _score_plan_fast_proxy(baseline: BatchBaselineSnapshot, plan: CandidatePlanSpec) -> Tuple[float, bool]:
    """Twin-aligned 0..1 reward proxy used during offline Gymnasium PPO rollouts."""
    if not plan.safety_valid:
        return -1.5, False

    ref_s = max(15.0, float(len(baseline.orders)) * 15.0)
    makespan_s = max(1.0, float(plan.predicted_makespan_s))
    completion_score = min(1.0, ref_s / makespan_s) * 100.0

    affected_pres: List[float] = []
    worst_pres = 100.0
    for pred in plan.asset_predictions.values():
        if pred.predicted_end_health < 35.0 or pred.violates_hard_limit:
            return -1.2, False
        deg = max(0.0, pred.start_health - pred.predicted_end_health)
        if pred.asset_id.endswith("_FEED"):
            budget = 4.0
        elif "PRODUCT_CONVEYOR" in pred.asset_id:
            budget = 3.5
        elif "BRANCH" in pred.asset_id:
            budget = 2.5
        else:
            budget = 3.0
        pres = max(0.0, min(100.0, 100.0 * (1.0 - deg / max(0.5, budget))))
        affected_pres.append(pres)
        worst_pres = min(worst_pres, pres)

    mean_pres = sum(affected_pres) / max(1, len(affected_pres))
    health_score = 0.5 * mean_pres + 0.5 * worst_pres
    composite = 0.5 * (completion_score + health_score)
    return float(composite / 100.0), True


class AutoPackBatchEnv(gym.Env):
    """Gymnasium environment simulating frozen AutoPack batch scheduling decisions.

    Uses randomized thermal, health, stock, fault, and multi-order batch scenarios
    calibrated to Part 3 causal degradation dynamics (`predict_asset_degradation`).
    """

    metadata = {"render_modes": []}

    def __init__(self, seed: int = 42, horizon: int = 8) -> None:
        super().__init__()
        self._rng = np.random.default_rng(seed)
        self.horizon = horizon
        self.observation_space = spaces.Box(
            low=-0.5, high=2.0, shape=(OBS_DIM,), dtype=np.float32
        )
        self.action_space = spaces.Discrete(ACTION_DIM)
        self._step_idx = 0
        self._current_baseline: Optional[BatchBaselineSnapshot] = None

    def _sample_baseline(self) -> BatchBaselineSnapshot:
        n_orders = int(self._rng.integers(1, 5))
        orders: List[PlanningOrderSpec] = []
        for i in range(n_orders):
            skus = self._rng.choice(["P1", "P2", "P3", "P4"], size=int(self._rng.integers(1, 5)), replace=False)
            items = {str(s): int(self._rng.integers(3, 18)) for s in skus}
            orders.append(
                PlanningOrderSpec(
                    order_id=f"SIM-{self._step_idx}-{i}",
                    customer_id="sim-cust",
                    items=items,
                    order_type="rush" if self._rng.random() < 0.25 else "standard",
                    created_at_us=i * 1000,
                    deadline_us=0,
                )
            )

        stock: Dict[str, int] = {}
        asset_states: Dict[str, Dict[str, Any]] = {}
        unavail_lines: List[int] = []

        # Optional random single-line fault in 25% of steps so masking & avoidance get trained
        fault_line = int(self._rng.integers(1, 4)) if self._rng.random() < 0.25 else None

        for ln in (1, 2, 3):
            warm_bias = float(self._rng.uniform(0.0, 32.0))
            base_health = float(self._rng.uniform(55.0, 100.0))
            if ln == fault_line:
                unavail_lines.append(ln)
            asset_states[f"L{ln}_PRODUCT_CONVEYOR"] = {
                "asset_type": "production_conveyor",
                "line_number": ln,
                "ambient_temp_c": 25.0,
                "health_score": round(base_health, 2),
                "temperature_c": round(26.0 + warm_bias, 2),
                "vibration_mms": round(float(self._rng.uniform(0.4, 3.5)), 2),
                "current_amps": 1.2,
                "mechanical_resistance": 1.0,
                "imbalance_factor": 0.0,
                "cooling_factor": 1.0,
                "protected_stopped": ln == fault_line,
                "jam_active": False,
                "chute_blocked": False,
                "motor_unavailable": ln == fault_line,
                "fault_code": "SIM_FAULT" if ln == fault_line else None,
            }
            asset_states[f"L{ln}_BOX_BRANCH"] = {
                "asset_type": "transfer_branch",
                "line_number": ln,
                "ambient_temp_c": 25.0,
                "health_score": round(min(100.0, base_health + 5.0), 2),
                "temperature_c": round(25.0 + 0.5 * warm_bias, 2),
                "vibration_mms": round(float(self._rng.uniform(0.3, 2.2)), 2),
                "current_amps": 0.9,
                "mechanical_resistance": 1.0,
                "imbalance_factor": 0.0,
                "cooling_factor": 1.0,
                "protected_stopped": False,
                "jam_active": False,
                "chute_blocked": False,
                "motor_unavailable": False,
                "fault_code": None,
            }
            for pos_idx, sku in enumerate(("P1", "P2", "P3", "P4"), start=1):
                stock[f"hopper-L{ln}-{sku}"] = (
                    0 if ln == fault_line else int(self._rng.integers(40, 295))
                )
                asset_states[f"L{ln}_{sku}_FEED"] = {
                    "asset_type": "hopper_chute_dispenser",
                    "line_number": ln,
                    "position_index": pos_idx,
                    "product_sku": sku,
                    "ambient_temp_c": 25.0,
                    "health_score": round(float(np.clip(base_health + self._rng.normal(0, 6), 45.0, 100.0)), 2),
                    "temperature_c": round(25.0 + 0.7 * warm_bias, 2),
                    "vibration_mms": round(float(self._rng.uniform(0.3, 2.5)), 2),
                    "current_amps": 0.7,
                    "mechanical_resistance": 1.0,
                    "imbalance_factor": 0.0,
                    "cooling_factor": 1.0,
                    "protected_stopped": False,
                    "jam_active": False,
                    "chute_blocked": False,
                    "motor_unavailable": False,
                    "fault_code": None,
                }

        asset_states["MAIN_BOX_CONVEYOR"] = {
            "asset_type": "main_conveyor",
            "line_number": None,
            "ambient_temp_c": 25.0,
            "health_score": 96.0,
            "temperature_c": 28.0,
            "vibration_mms": 0.6,
            "current_amps": 1.5,
            "mechanical_resistance": 1.0,
            "imbalance_factor": 0.0,
            "cooling_factor": 1.0,
            "protected_stopped": False,
            "jam_active": False,
            "chute_blocked": False,
            "motor_unavailable": False,
            "fault_code": None,
        }

        return BatchBaselineSnapshot(
            baseline_version="sim-1.0",
            snapshot_tick_us=self._step_idx * 1_000_000,
            captured_at_ms=int(time.time() * 1000),
            batch_id=f"sim-batch-{self._step_idx}",
            window_start_ms=0,
            window_end_ms=60_000,
            orders=orders,
            available_hopper_stock=stock,
            asset_states=asset_states,
            conveyor_speeds_mm_s={1: 50.0, 2: 50.0, 3: 50.0, "main": 60.0},
            dispense_rate_balls_per_s=1.0,
            active_commitments={"line_queues": {1: 0, 2: 0, 3: 0}, "active_boxes": []},
            free_box_ids=[f"BOX-0{i}" for i in range(1, 7)],
            unavailable_lines=unavail_lines,
        )

    def action_masks(self) -> np.ndarray:
        if self._current_baseline is None:
            return np.ones(ACTION_DIM, dtype=bool)
        return compute_baseline_action_mask(self._current_baseline)

    def reset(self, *, seed: Optional[int] = None, options: Optional[dict] = None):
        if seed is not None:
            self._rng = np.random.default_rng(seed)
        self._step_idx = 0
        self._current_baseline = self._sample_baseline()
        return extract_batch_state_vector(self._current_baseline), {"batch_id": self._current_baseline.batch_id}

    def step(self, action: int):
        assert self._current_baseline is not None
        state_vec = extract_batch_state_vector(self._current_baseline)
        plan = decode_action_to_plan(
            self._current_baseline,
            int(action),
            "sim-ppo",
            state_vec.tolist(),
        )
        reward, is_safe = _score_plan_fast_proxy(self._current_baseline, plan)
        self._step_idx += 1
        terminated = self._step_idx >= self.horizon
        if not terminated:
            self._current_baseline = self._sample_baseline()
            next_obs = extract_batch_state_vector(self._current_baseline)
        else:
            next_obs = state_vec
        return (
            next_obs,
            float(reward),
            terminated,
            False,
            {"is_safe": is_safe, "makespan_s": plan.predicted_makespan_s},
        )


# ── Actor-Critic Masked PPO Network (NumPy + Adam) ──────────────────────────

class MaskableActorCriticPPO:
    """Two-layer tanh Actor-Critic MLP with masked softmax policy & Adam optimizer."""

    def __init__(
        self,
        obs_dim: int = OBS_DIM,
        action_dim: int = ACTION_DIM,
        hidden_dim: int = 48,
        seed: int = 42,
        version: str = "ppo-batch-v1.0.0",
    ) -> None:
        self.obs_dim = obs_dim
        self.action_dim = action_dim
        self.hidden_dim = hidden_dim
        self.version = version

        rng = np.random.default_rng(seed)
        s1 = np.sqrt(2.0 / (obs_dim + hidden_dim))
        s2 = np.sqrt(2.0 / (hidden_dim + action_dim))
        s3 = np.sqrt(2.0 / (hidden_dim + 1))

        self.params: Dict[str, np.ndarray] = {
            "pi_W1": (rng.standard_normal((obs_dim, hidden_dim)) * s1).astype(np.float64),
            "pi_b1": np.zeros(hidden_dim, dtype=np.float64),
            "pi_W2": (rng.standard_normal((hidden_dim, action_dim)) * s2).astype(np.float64),
            "pi_b2": np.zeros(action_dim, dtype=np.float64),
            "vf_W1": (rng.standard_normal((obs_dim, hidden_dim)) * s1).astype(np.float64),
            "vf_b1": np.zeros(hidden_dim, dtype=np.float64),
            "vf_W2": (rng.standard_normal((hidden_dim, 1)) * s3).astype(np.float64),
            "vf_b2": np.zeros(1, dtype=np.float64),
        }
        self._adam_m: Dict[str, np.ndarray] = {k: np.zeros_like(v) for k, v in self.params.items()}
        self._adam_v: Dict[str, np.ndarray] = {k: np.zeros_like(v) for k, v in self.params.items()}
        self._adam_t: int = 0
        self.training_steps: int = 0
        self.mean_val_score: float = 0.0
        self.val_safety_rate: float = 1.0

    @staticmethod
    def _masked_softmax(logits: np.ndarray, mask: np.ndarray) -> np.ndarray:
        masked = np.where(mask, logits, -1e9)
        shifted = masked - np.max(masked, axis=-1, keepdims=True)
        exps = np.exp(np.clip(shifted, -40.0, 0.0)) * mask
        denom = np.sum(exps, axis=-1, keepdims=True)
        probs = np.where(denom > 0, exps / np.maximum(denom, 1e-12), 1.0 / logits.shape[-1])
        return np.clip(probs, 1e-9, 1.0)

    def forward(self, obs_batch: np.ndarray, mask_batch: np.ndarray) -> Tuple[np.ndarray, np.ndarray, Dict[str, np.ndarray]]:
        x = np.asarray(obs_batch, dtype=np.float64)
        pi_h = np.tanh(x @ self.params["pi_W1"] + self.params["pi_b1"])
        logits = pi_h @ self.params["pi_W2"] + self.params["pi_b2"]
        probs = self._masked_softmax(logits, np.asarray(mask_batch, dtype=bool))

        vf_h = np.tanh(x @ self.params["vf_W1"] + self.params["vf_b1"])
        values = (vf_h @ self.params["vf_W2"] + self.params["vf_b2"]).squeeze(-1)
        cache = {"x": x, "pi_h": pi_h, "vf_h": vf_h, "probs": probs}
        return probs, values, cache

    def act(
        self,
        obs: np.ndarray,
        mask: np.ndarray,
        deterministic: bool = True,
        rng: Optional[np.random.Generator] = None,
    ) -> Tuple[int, float, float, np.ndarray]:
        probs_b, val_b, _ = self.forward(obs[None, :], mask[None, :])
        probs = probs_b[0]
        value = float(val_b[0])
        if deterministic:
            action = int(np.argmax(np.where(mask, probs, -1.0)))
        else:
            r = rng or np.random.default_rng()
            valid_probs = np.where(mask, probs, 0.0)
            valid_probs = valid_probs / np.maximum(valid_probs.sum(), 1e-12)
            action = int(r.choice(self.action_dim, p=valid_probs))
        log_prob = float(np.log(max(probs[action], 1e-9)))
        return action, log_prob, value, probs

    def ppo_update(
        self,
        obs: np.ndarray,
        masks: np.ndarray,
        actions: np.ndarray,
        old_log_probs: np.ndarray,
        advantages: np.ndarray,
        returns: np.ndarray,
        lr: float = 3e-3,
        clip_eps: float = 0.2,
        vf_coef: float = 0.5,
        ent_coef: float = 0.02,
        epochs: int = 4,
    ) -> Dict[str, float]:
        """Run Clipped PPO + Value MSE + Entropy gradient ascent/descent with Adam."""
        adv = (advantages - advantages.mean()) / (advantages.std() + 1e-8)
        n = obs.shape[0]
        total_pi_loss = 0.0
        total_vf_loss = 0.0
        total_entropy = 0.0

        for _ in range(epochs):
            probs, values, cache = self.forward(obs, masks)
            act_probs = probs[np.arange(n), actions]
            log_probs = np.log(np.maximum(act_probs, 1e-9))
            ratios = np.exp(np.clip(log_probs - old_log_probs, -10.0, 10.0))

            clipped_ratios = np.clip(ratios, 1.0 - clip_eps, 1.0 + clip_eps)
            surr1 = ratios * adv
            surr2 = clipped_ratios * adv
            unclipped_active = ((surr1 <= surr2) | ((adv >= 0) & (ratios <= 1.0 + clip_eps)) | ((adv < 0) & (ratios >= 1.0 - clip_eps))).astype(np.float64)

            pi_loss = -float(np.mean(np.minimum(surr1, surr2)))
            vf_diff = values - returns
            vf_loss = 0.5 * float(np.mean(vf_diff ** 2))
            entropy_vec = -np.sum(probs * np.log(np.maximum(probs, 1e-9)), axis=-1)
            entropy = float(np.mean(entropy_vec))

            total_pi_loss += pi_loss
            total_vf_loss += vf_loss
            total_entropy += entropy

            # Backprop policy gradient w.r.t. logits: dL/dlogits
            dlog_prob = -(ratios * adv * unclipped_active) / n
            # d/dlogits of log(probs[a]) = (one_hot(a) - probs)
            one_hot = np.zeros_like(probs)
            one_hot[np.arange(n), actions] = 1.0
            dlogits_pg = dlog_prob[:, None] * (one_hot - probs)

            # Entropy bonus gradient (-ent_coef * sum p * log p):
            # d(-sum p log p)/dz_j = -p_j * (log p_j + H(p))
            log_p = np.log(np.maximum(probs, 1e-9))
            dlogits_ent = (ent_coef / n) * probs * (log_p + entropy_vec[:, None])
            dlogits = np.where(masks, dlogits_pg + dlogits_ent, 0.0)

            d_pi_W2 = cache["pi_h"].T @ dlogits
            d_pi_b2 = np.sum(dlogits, axis=0)
            d_pi_h = (dlogits @ self.params["pi_W2"].T) * (1.0 - cache["pi_h"] ** 2)
            d_pi_W1 = cache["x"].T @ d_pi_h
            d_pi_b1 = np.sum(d_pi_h, axis=0)

            # Critic gradients
            d_val = (vf_coef * vf_diff / n)[:, None]
            d_vf_W2 = cache["vf_h"].T @ d_val
            d_vf_b2 = np.sum(d_val, axis=0)
            d_vf_h = (d_val @ self.params["vf_W2"].T) * (1.0 - cache["vf_h"] ** 2)
            d_vf_W1 = cache["x"].T @ d_vf_h
            d_vf_b1 = np.sum(d_vf_h, axis=0)

            grads = {
                "pi_W1": d_pi_W1,
                "pi_b1": d_pi_b1,
                "pi_W2": d_pi_W2,
                "pi_b2": d_pi_b2,
                "vf_W1": d_vf_W1,
                "vf_b1": d_vf_b1,
                "vf_W2": d_vf_W2,
                "vf_b2": d_vf_b2,
            }
            self._adam_step(grads, lr=lr)
            self.training_steps += 1

        return {
            "policy_loss": round(total_pi_loss / epochs, 5),
            "value_loss": round(total_vf_loss / epochs, 5),
            "entropy": round(total_entropy / epochs, 5),
        }

    def _adam_step(self, grads: Dict[str, np.ndarray], lr: float = 3e-3) -> None:
        self._adam_t += 1
        b1, b2, eps = 0.9, 0.999, 1e-8
        for name, grad in grads.items():
            g = np.clip(grad, -2.0, 2.0)
            self._adam_m[name] = b1 * self._adam_m[name] + (1.0 - b1) * g
            self._adam_v[name] = b2 * self._adam_v[name] + (1.0 - b2) * (g * g)
            m_hat = self._adam_m[name] / (1.0 - b1 ** self._adam_t)
            v_hat = self._adam_v[name] / (1.0 - b2 ** self._adam_t)
            self.params[name] -= lr * m_hat / (np.sqrt(v_hat) + eps)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "algorithm": "Masked-ActorCritic-PPO-NumPy-Gymnasium",
            "version": self.version,
            "obs_dim": self.obs_dim,
            "action_dim": self.action_dim,
            "hidden_dim": self.hidden_dim,
            "training_steps": self.training_steps,
            "mean_val_score": round(float(self.mean_val_score), 3),
            "val_safety_rate": round(float(self.val_safety_rate), 4),
            "weights": {k: v.tolist() for k, v in self.params.items()},
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "MaskableActorCriticPPO":
        model = cls(
            obs_dim=int(payload.get("obs_dim", OBS_DIM)),
            action_dim=int(payload.get("action_dim", ACTION_DIM)),
            hidden_dim=int(payload.get("hidden_dim", 48)),
            version=str(payload.get("version", "ppo-batch-v1.0.0")),
        )
        model.training_steps = int(payload.get("training_steps", 0))
        model.mean_val_score = float(payload.get("mean_val_score", 0.0))
        model.val_safety_rate = float(payload.get("val_safety_rate", 1.0))
        weights = payload.get("weights", {})
        for k, arr in weights.items():
            if k in model.params:
                model.params[k] = np.asarray(arr, dtype=np.float64)
        return model

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict()), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "MaskableActorCriticPPO":
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


# ── Training, Validation Gating, Promotion & Rollback ──────────────────────

def evaluate_policy_on_validation(
    policy: MaskableActorCriticPPO,
    n_episodes: int = 12,
    seed: int = 2026,
) -> Dict[str, float]:
    """Evaluate a PPO policy deterministically on a fixed held-out Twin-calibrated suite."""
    env = AutoPackBatchEnv(seed=seed, horizon=6)
    rewards: List[float] = []
    safe_flags: List[float] = []

    for ep in range(n_episodes):
        obs, _ = env.reset(seed=seed + ep)
        done = False
        while not done:
            mask = env.action_masks()
            act, _, _, _ = policy.act(obs, mask, deterministic=True)
            obs, reward, terminated, truncated, info = env.step(act)
            rewards.append(float(reward) * 100.0 if info.get("is_safe", True) else 0.0)
            safe_flags.append(1.0 if info.get("is_safe", False) else 0.0)
            done = bool(terminated or truncated)

    return {
        "mean_score": round(float(np.mean(rewards)) if rewards else 0.0, 3),
        "safety_rate": round(float(np.mean(safe_flags)) if safe_flags else 0.0, 4),
        "steps_evaluated": len(rewards),
    }


def _get_registry_records() -> Dict[str, Any]:
    if ACTIVE_POINTER_PATH.exists():
        try:
            return json.loads(ACTIVE_POINTER_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "active_version": "ppo-batch-v1.0.0",
        "active_checkpoint": str(DEFAULT_CHECKPOINT_PATH.name),
        "history": [],
    }


def _save_registry_records(records: Dict[str, Any]) -> None:
    CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    ACTIVE_POINTER_PATH.write_text(json.dumps(records, indent=2), encoding="utf-8")


def _record_registry_db(
    model_version: str,
    checkpoint_path: str,
    status: str,
    eval_metrics: Dict[str, Any],
    promoted: bool,
    notes: str,
) -> None:
    """Persist registry entry to SQLite when available (best-effort if DB closed)."""
    try:
        from backend.src.db.database import get_db

        db = get_db()
        if db is None:
            return
        now_ms = int(time.time() * 1000)
        if promoted:
            db.execute("UPDATE rl_model_registry SET is_promoted = 0 WHERE is_promoted = 1")
        db.execute(
            """
            INSERT INTO rl_model_registry
            (model_version, checkpoint_path, training_steps, held_out_mean_reward, action_mask_violations, is_promoted, promoted_at, notes, created_at)
            VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)
            ON CONFLICT(model_version) DO UPDATE SET
                checkpoint_path = excluded.checkpoint_path,
                training_steps = excluded.training_steps,
                held_out_mean_reward = excluded.held_out_mean_reward,
                is_promoted = excluded.is_promoted,
                promoted_at = excluded.promoted_at,
                notes = excluded.notes
            """,
            (
                model_version,
                checkpoint_path,
                int(eval_metrics.get("training_episodes", 0)),
                float(eval_metrics.get("mean_score", 0.0)),
                1 if promoted else 0,
                now_ms if promoted else None,
                notes,
                now_ms,
            ),
        )
        db.commit()
    except Exception:
        pass


def load_active_ppo_policy() -> MaskableActorCriticPPO:
    """Load the currently promoted PPO batch policy, or bootstrap & save v1."""
    reg = _get_registry_records()
    ckpt_name = reg.get("active_checkpoint")
    if ckpt_name:
        ckpt_path = CHECKPOINT_DIR / ckpt_name
        if ckpt_path.exists():
            return MaskableActorCriticPPO.load(ckpt_path)

    if DEFAULT_CHECKPOINT_PATH.exists():
        return MaskableActorCriticPPO.load(DEFAULT_CHECKPOINT_PATH)

    # First-time bootstrap: run a quick deterministic PPO training pass so
    # an authentic trained checkpoint exists immediately.
    result = train_candidate_and_maybe_promote(
        n_episodes=30,
        seed=42,
        candidate_version="ppo-batch-v1.0.0",
        force_bootstrap=True,
    )
    ckpt_path = Path(result["checkpoint_path"])
    return MaskableActorCriticPPO.load(ckpt_path)


def train_candidate_and_maybe_promote(
    n_episodes: int = 40,
    seed: int = 42,
    gamma: float = 0.95,
    gae_lambda: float = 0.92,
    lr: float = 4e-3,
    candidate_version: Optional[str] = None,
    replay_experiences: Optional[List[Dict[str, Any]]] = None,
    force_bootstrap: bool = False,
) -> Dict[str, Any]:
    """Train a candidate Masked PPO policy and promote ONLY if it clears validation.

    If `replay_experiences` (logged from Production or Counterfactual Twin) are
    passed, executes an additional guarded PPO/advantage replay step on real logged
    transitions before validation gating.
    """
    reg = _get_registry_records()
    active_ckpt_path = CHECKPOINT_DIR / str(reg.get("active_checkpoint", DEFAULT_CHECKPOINT_PATH.name))

    has_active = active_ckpt_path.exists() and not force_bootstrap
    if has_active:
        active_policy = MaskableActorCriticPPO.load(active_ckpt_path)
        active_val = evaluate_policy_on_validation(active_policy)
        candidate = MaskableActorCriticPPO.from_dict(active_policy.to_dict())
    else:
        active_policy = None
        active_val = {"mean_score": 0.0, "safety_rate": 0.0, "steps_evaluated": 0}
        candidate = MaskableActorCriticPPO(seed=seed)

    if candidate_version is None:
        candidate_version = f"ppo-batch-v{int(time.time())}"
    candidate.version = candidate_version

    env = AutoPackBatchEnv(seed=seed, horizon=6)
    rng = np.random.default_rng(seed + 7)
    episode_rewards: List[float] = []
    training_losses: List[Dict[str, float]] = []

    for ep in range(max(4, n_episodes)):
        obs_list, mask_list, act_list, lp_list, rew_list, val_list = [], [], [], [], [], []
        obs, _ = env.reset(seed=seed + ep)
        done = False
        ep_rew = 0.0

        while not done:
            mask = env.action_masks()
            act, lp, val, _ = candidate.act(obs, mask, deterministic=False, rng=rng)
            next_obs, reward, terminated, truncated, _ = env.step(act)
            obs_list.append(obs.copy())
            mask_list.append(mask.copy())
            act_list.append(act)
            lp_list.append(lp)
            rew_list.append(float(reward))
            val_list.append(val)
            obs = next_obs
            ep_rew += float(reward)
            done = bool(terminated or truncated)

        episode_rewards.append(ep_rew)

        # Compute GAE-lambda advantages & returns
        n_steps = len(rew_list)
        adv_arr = np.zeros(n_steps, dtype=np.float64)
        gae = 0.0
        next_val = 0.0
        for t in reversed(range(n_steps)):
            delta = rew_list[t] + gamma * next_val - val_list[t]
            gae = delta + gamma * gae_lambda * gae
            adv_arr[t] = gae
            next_val = val_list[t]
        ret_arr = adv_arr + np.asarray(val_list, dtype=np.float64)

        losses = candidate.ppo_update(
            obs=np.asarray(obs_list, dtype=np.float32),
            masks=np.asarray(mask_list, dtype=bool),
            actions=np.asarray(act_list, dtype=np.int64),
            old_log_probs=np.asarray(lp_list, dtype=np.float64),
            advantages=adv_arr,
            returns=ret_arr,
            lr=lr,
            epochs=3,
        )
        training_losses.append(losses)

    # Guarded replay update from real logged Production / Counterfactual transitions
    replayed_count = 0
    if replay_experiences:
        r_obs, r_masks, r_acts, r_lps, r_advs, r_rets = [], [], [], [], [], []
        all_true_mask = np.ones(ACTION_DIM, dtype=bool)
        for exp in replay_experiences:
            s_vec = exp.get("state_vec") if exp.get("state_vec") is not None else exp.get("state_vector")
            act = exp.get("action_idx")
            rew = exp.get("reward")
            if isinstance(s_vec, list) and len(s_vec) == OBS_DIM and act is not None and rew is not None:
                o = np.asarray(s_vec, dtype=np.float32)
                probs_b, val_b, _ = candidate.forward(o[None, :], all_true_mask[None, :])
                a_int = int(act) % ACTION_DIM
                weight = 1.5 if exp.get("experience_type") == "ACTUAL_PRODUCTION" else 0.75
                r_obs.append(o)
                r_masks.append(all_true_mask)
                r_acts.append(a_int)
                r_lps.append(float(np.log(max(probs_b[0, a_int], 1e-9))))
                r_advs.append(float(weight * (float(rew) - float(val_b[0]))))
                r_rets.append(float(rew))
        if len(r_obs) >= 2:
            candidate.ppo_update(
                obs=np.asarray(r_obs, dtype=np.float32),
                masks=np.asarray(r_masks, dtype=bool),
                actions=np.asarray(r_acts, dtype=np.int64),
                old_log_probs=np.asarray(r_lps, dtype=np.float64),
                advantages=np.asarray(r_advs, dtype=np.float64),
                returns=np.asarray(r_rets, dtype=np.float64),
                lr=lr * 0.5,
                epochs=2,
            )
            replayed_count = len(r_obs)

    cand_val = evaluate_policy_on_validation(candidate)
    candidate.mean_val_score = cand_val["mean_score"]
    candidate.val_safety_rate = cand_val["safety_rate"]

    ckpt_filename = (
        DEFAULT_CHECKPOINT_PATH.name
        if candidate_version == "ppo-batch-v1.0.0"
        else f"{candidate_version}.json"
    )
    ckpt_path = CHECKPOINT_DIR / ckpt_filename
    candidate.save(ckpt_path)

    promoted = (
        not has_active
        or (
            cand_val["safety_rate"] >= 0.98
            and cand_val["mean_score"] >= (active_val["mean_score"] - 0.5)
        )
    )
    status = "promoted" if promoted else "rejected"
    notes = (
        f"Promoted candidate {candidate_version} (val_score={cand_val['mean_score']} vs active={active_val['mean_score']}, safety={cand_val['safety_rate']})"
        if promoted
        else f"Rejected candidate {candidate_version} (val_score={cand_val['mean_score']} < threshold or safety={cand_val['safety_rate']}); kept active {reg.get('active_version')}"
    )

    history = list(reg.get("history", []))
    history.append({
        "model_version": candidate_version,
        "checkpoint": ckpt_filename,
        "status": status,
        "candidate_val": cand_val,
        "previous_active_val": active_val,
        "training_episodes": n_episodes,
        "replayed_transitions": replayed_count,
        "timestamp_ms": int(time.time() * 1000),
        "notes": notes,
    })

    if promoted:
        reg["active_version"] = candidate_version
        reg["active_checkpoint"] = ckpt_filename
    reg["history"] = history[-25:]
    _save_registry_records(reg)

    _record_registry_db(
        model_version=candidate_version,
        checkpoint_path=str(ckpt_path),
        status=status,
        eval_metrics={
            **cand_val,
            "training_episodes": n_episodes,
            "replayed_transitions": replayed_count,
            "last_loss": training_losses[-1] if training_losses else {},
        },
        promoted=promoted,
        notes=notes,
    )

    return {
        "candidate_version": candidate_version,
        "active_version": reg["active_version"],
        "promoted": promoted,
        "status": status,
        "checkpoint_path": str(ckpt_path),
        "candidate_validation": cand_val,
        "previous_active_validation": active_val,
        "training_episodes": n_episodes,
        "replayed_transitions": replayed_count,
        "mean_episode_reward": round(float(np.mean(episode_rewards)), 4),
        "last_losses": training_losses[-1] if training_losses else {},
        "notes": notes,
    }


def rollback_active_model(target_version: str) -> Dict[str, Any]:
    """Roll back the active RL batch policy to an earlier saved checkpoint version."""
    reg = _get_registry_records()
    ckpt_name = DEFAULT_CHECKPOINT_PATH.name if target_version == "ppo-batch-v1.0.0" else f"{target_version}.json"
    ckpt_path = CHECKPOINT_DIR / ckpt_name
    if not ckpt_path.exists():
        raise FileNotFoundError(f"Checkpoint for version '{target_version}' not found at {ckpt_path}")

    policy = MaskableActorCriticPPO.load(ckpt_path)
    val = evaluate_policy_on_validation(policy)
    prev_version = reg.get("active_version")
    reg["active_version"] = target_version
    reg["active_checkpoint"] = ckpt_name
    history = list(reg.get("history", []))
    history.append({
        "model_version": target_version,
        "checkpoint": ckpt_name,
        "status": "promoted",
        "candidate_val": val,
        "notes": f"Admin/safety rollback from {prev_version} to {target_version}",
        "timestamp_ms": int(time.time() * 1000),
    })
    reg["history"] = history[-25:]
    _save_registry_records(reg)

    _record_registry_db(
        model_version=target_version,
        checkpoint_path=str(ckpt_path),
        status="promoted",
        eval_metrics=val,
        promoted=True,
        notes=f"Rolled back from {prev_version} to {target_version}",
    )

    return {
        "rolled_back_from": prev_version,
        "active_version": target_version,
        "validation": val,
    }


def get_rl_registry_status() -> Dict[str, Any]:
    """Return current promoted PPO model version, checkpoint metadata, and version history."""
    reg = _get_registry_records()
    policy = load_active_ppo_policy()
    return {
        "algorithm": "Masked Actor-Critic PPO (NumPy + Gymnasium)",
        "active_version": reg.get("active_version", policy.version),
        "active_checkpoint": reg.get("active_checkpoint", DEFAULT_CHECKPOINT_PATH.name),
        "obs_dim": policy.obs_dim,
        "action_dim": policy.action_dim,
        "training_steps": policy.training_steps,
        "eval_mean_score": policy.mean_val_score,
        "eval_safety_rate": policy.val_safety_rate,
        "history": reg.get("history", []),
    }
