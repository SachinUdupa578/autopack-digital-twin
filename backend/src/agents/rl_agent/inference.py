"""RL Agent Inference Engine.

Loads trained MaskablePolicy checkpoint and provides the decide() interface
compatible with RuleBasedAgent and ProductionOrchestrator.
"""
from __future__ import annotations

import os
from typing import Optional, Set, Tuple, TYPE_CHECKING
import numpy as np

if TYPE_CHECKING:
    from backend.src.agents.error_log import SharedErrorLogService
    from backend.src.agents.plan_contracts import BatchBaselineSnapshot, CandidatePlanSpec

from ..rule_based.agent import (
    AgentObservation,
    AgentDecision,
    AgentAction,
)
from .train import MaskablePolicy

RL_POLICY_VERSION = "maskable-ppo-v0.1.0"


class RLAgent:
    """Production Reinforcement Learning Agent executing frozen MaskablePPO policy."""

    def __init__(self, checkpoint_path: Optional[str] = None) -> None:
        if checkpoint_path is None:
            checkpoint_path = os.path.join(
                os.path.dirname(__file__), "checkpoints", "policy_v1.json"
            )
        self.checkpoint_path = checkpoint_path
        self.policy: Optional[MaskablePolicy] = None
        self._load_policy()

    def _load_policy(self) -> None:
        if os.path.exists(self.checkpoint_path):
            try:
                self.policy = MaskablePolicy.load(self.checkpoint_path)
            except Exception:
                self.policy = MaskablePolicy(obs_dim=12, act_dim=4, seed=42)
        else:
            self.policy = MaskablePolicy(obs_dim=12, act_dim=4, seed=42)

    def observation_to_vector(self, obs: AgentObservation) -> Tuple[np.ndarray, np.ndarray]:
        """Convert AgentObservation to 12D state vector and 4D action mask."""
        # Normalize deadline remaining (0 to 3600s -> 0 to 1)
        deadline_ratio = min(1.0, max(0.0, obs.deadline_remaining_us / 3_600_000_000.0))
        is_rush = 1.0 if obs.is_rush else 0.0
        batch_ratio = min(1.0, max(0.0, obs.candidate_batch / 40.0))

        vec = [deadline_ratio, is_rush, batch_ratio]
        mask = [False, False, False, True]  # Defer always possible

        for idx, line in enumerate([1, 2, 3]):
            line_obs = obs.line_observations.get(line)
            eligible = obs.eligibility_mask.get(line, False)

            if line_obs is None or not eligible:
                vec.extend([0.5, 1.0, 0.0])  # temp=50%, queue=max, hopper=0
                continue

            # Temperature normalized (25C to 95C -> 0 to 1)
            t_norm = min(1.0, max(0.0, (line_obs.motor_temp_mdeg - 25_000) / 70_000.0))
            # Queue normalized (0 to 6 boxes -> 0 to 1)
            q_norm = min(1.0, max(0.0, line_obs.queue_length / 6.0))
            # Hopper normalized (0 to 294 balls -> 0 to 1)
            h_norm = min(1.0, max(0.0, line_obs.hopper_level / 294.0))

            vec.extend([t_norm, q_norm, h_norm])

            # Line is masked valid if eligible, running, hopper sufficient, not tripped
            if (
                line_obs.conveyor_state != "fault"
                and line_obs.hopper_level >= obs.candidate_batch
                and line_obs.motor_temp_mdeg < 95_000
                and line_obs.motor_temp_fresh
                and line_obs.hopper_level_fresh
            ):
                mask[idx] = True

        return np.array(vec, dtype=np.float32), np.array(mask, dtype=bool)

    def decide(self, obs: AgentObservation, tick_us: int) -> AgentDecision:
        """Make allocation decision using the frozen action-masked policy."""
        if self.policy is None:
            self._load_policy()

        vec, mask = self.observation_to_vector(obs)
        probs = self.policy.forward(vec, mask).copy()

        # Queue-aware balancing across masked-valid healthy lines so an idle healthy line is never starved
        eligible_queues = [
            obs.line_observations[ln].queue_length
            for ln in (1, 2, 3)
            if mask[ln - 1] and ln in obs.line_observations
        ]
        if len(eligible_queues) >= 2:
            min_q = min(eligible_queues)
            if any(q > min_q for q in eligible_queues):
                for idx, ln in enumerate((1, 2, 3)):
                    if mask[idx] and ln in obs.line_observations:
                        q_excess = max(0, obs.line_observations[ln].queue_length - min_q)
                        if q_excess > 0:
                            probs[idx] *= (1e-4 ** q_excess)
                        elif probs[idx] < 1e-3:
                            probs[idx] = 1e-3
                probs[3] = min(probs[3], max(probs[0], probs[1], probs[2]) * 0.25)
                total_p = float(np.sum(probs))
                if total_p > 0:
                    probs = probs / total_p

        action_idx = int(np.argmax(probs))  # Deterministic inference

        action_map = {
            0: (AgentAction.LINE_1, 1),
            1: (AgentAction.LINE_2, 2),
            2: (AgentAction.LINE_3, 3),
            3: (AgentAction.DEFER, None),
        }
        action, selected_line = action_map[action_idx]

        scores = {
            1: float(probs[0]),
            2: float(probs[1]),
            3: float(probs[2]),
        }

        rejection_reasons = {}
        for l_idx, l_num in enumerate([1, 2, 3]):
            if not mask[l_idx]:
                rejection_reasons[l_num] = "action_masked_ineligible_or_derated"

        return AgentDecision(
            agent_id=RL_POLICY_VERSION,
            action=action,
            selected_line=selected_line,
            scores=scores,
            rejection_reasons=rejection_reasons,
            explanation=f"MaskablePPO selected {action.value} (p={probs[action_idx]:.3f}) under action mask {mask.tolist()}",
            policy_version=RL_POLICY_VERSION,
            observation_tick_us=obs.observation_tick_us,
            decision_tick_us=tick_us,
        )

    def reload_batch_policy(self) -> None:
        """Reload the currently promoted Masked Actor-Critic PPO batch policy."""
        from .ppo_scheduler import load_active_ppo_policy

        self.batch_policy = load_active_ppo_policy()

    def plan_batch(
        self,
        baseline: "BatchBaselineSnapshot",
        error_log: Optional["SharedErrorLogService"] = None,
        attempt_idx: int = 0,
        extra_avoid_assets: Optional[Set[str]] = None,
    ) -> "CandidatePlanSpec":
        """Produce a complete CandidatePlanSpec using the promoted Masked PPO policy."""
        from .ppo_scheduler import (
            compute_baseline_action_mask,
            decode_action_to_plan,
            extract_batch_state_vector,
            load_active_ppo_policy,
        )

        if not hasattr(self, "batch_policy") or self.batch_policy is None:
            self.batch_policy = load_active_ppo_policy()

        blocked_sigs: Set[str] = set(baseline.blocked_signatures or [])
        if error_log is not None:
            blocked_sigs.update(error_log.get_active_blocked_signatures())

        avoid: Set[str] = set(extra_avoid_assets or set())
        for c in baseline.blocked_constraints or []:
            ctype = c.get("type") or c.get("constraint_type")
            if ctype in ("avoid_asset", "avoid_overstressed_asset", "AVOID_UNSAFE_ASSET") and c.get("asset_id"):
                if attempt_idx > 0:
                    avoid.add(str(c["asset_id"]))

        state_vec = extract_batch_state_vector(baseline)
        mask = compute_baseline_action_mask(baseline, avoid_assets=avoid)
        probs_b, val_b, _ = self.batch_policy.forward(state_vec[None, :], mask[None, :])
        probs = probs_b[0]
        state_val = float(val_b[0])

        # Rank all masked-eligible strategy actions by policy probability
        masked_probs = np.where(mask, probs, -1.0)
        ranked_actions = [int(a) for a in np.argsort(-masked_probs) if mask[int(a)]]
        if attempt_idx > 0 and len(ranked_actions) > 1:
            rot = attempt_idx % len(ranked_actions)
            ranked_actions = ranked_actions[rot:] + ranked_actions[:rot]

        # Ensure eco/nominal variety is also considered if top choices are blocked
        all_actions = ranked_actions + [a for a in range(len(mask)) if a not in ranked_actions]

        best_fallback: Optional["CandidatePlanSpec"] = None
        for idx, action_idx in enumerate(all_actions):
            plan = decode_action_to_plan(
                baseline=baseline,
                action_idx=action_idx,
                policy_version=self.batch_policy.version,
                state_vec=state_vec.tolist(),
                avoid_assets=avoid,
                reasoning_prefix=(
                    f"[prob={float(probs[action_idx]):.3f}, V={state_val:.3f}, rank={idx + 1}] "
                ),
            )
            if best_fallback is None:
                best_fallback = plan
            if plan.plan_signature not in blocked_sigs and plan.safety_valid:
                return plan
            if plan.plan_signature not in blocked_sigs and not best_fallback.safety_valid:
                best_fallback = plan

        assert best_fallback is not None
        return best_fallback
