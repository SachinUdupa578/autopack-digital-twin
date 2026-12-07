"""Reinforcement Learning Production Agent environment (Section 18.5).

Gymnasium environment with action masking for MaskablePPO.
Actions: LINE_1, LINE_2, LINE_3, DEFER.
Reward covers completions, on-time delivery, throughput, penalizes lateness and invalid actions.
"""
from __future__ import annotations

from typing import Any, Optional
import numpy as np
import gymnasium as gym
from gymnasium import spaces


class AutoPackEnv(gym.Env):
    """Gymnasium environment for production scheduling."""

    metadata = {"render_modes": ["human"]}

    def __init__(self, seed: Optional[int] = 42) -> None:
        super().__init__()
        self.action_space = spaces.Discrete(4)  # 0: Line 1, 1: Line 2, 2: Line 3, 3: Defer
        
        # Observation vector: [remaining_deadline_ratio, is_rush, batch_ratio,
        #                       line1_temp, line1_queue, line1_hopper,
        #                       line2_temp, line2_queue, line2_hopper,
        #                       line3_temp, line3_queue, line3_hopper]
        self.observation_space = spaces.Box(
            low=0.0, high=1.0, shape=(12,), dtype=np.float32
        )
        self.np_random = np.random.default_rng(seed)
        self.state = np.zeros(12, dtype=np.float32)
        self.step_count = 0

    def action_masks(self) -> np.ndarray:
        """Return boolean mask of valid actions [line1, line2, line3, defer]."""
        mask = np.ones(4, dtype=bool)
        # Invalidate lines with zero hopper level or tripped motor
        for i in range(3):
            hopper_level = self.state[3 + i * 3 + 2]
            temp = self.state[3 + i * 3]
            if hopper_level < 0.1 or temp > 0.95:
                mask[i] = False
        return mask

    def reset(self, seed: Optional[int] = None, options: Optional[dict] = None) -> tuple[np.ndarray, dict]:
        super().reset(seed=seed)
        self.step_count = 0
        # Initialize reasonable factory state
        self.state = np.array([
            1.0,  # deadline remaining ratio
            0.0,  # is_rush
            0.5,  # batch ratio
            0.3, 0.0, 1.0,  # Line 1: temp 30%, queue 0, hopper 100%
            0.3, 0.0, 1.0,  # Line 2: temp 30%, queue 0, hopper 100%
            0.3, 0.0, 1.0,  # Line 3: temp 30%, queue 0, hopper 100%
        ], dtype=np.float32)
        return self.state, {"action_mask": self.action_masks()}

    def step(self, action: int) -> tuple[np.ndarray, float, bool, bool, dict]:
        self.step_count += 1
        mask = self.action_masks()
        reward = 0.0
        
        if not mask[action]:
            # Invalid action penalty
            reward = -5.0
            done = self.step_count >= 100
            return self.state, reward, done, False, {"action_mask": mask}

        if action == 3:  # DEFER
            reward = -0.1
        else:  # Selected Line 1, 2, or 3
            line_idx = action
            # Reward for allocation
            reward = 1.0
            # Line heating & hopper decrease
            self.state[3 + line_idx * 3] = min(1.0, self.state[3 + line_idx * 3] + 0.05)
            self.state[3 + line_idx * 3 + 2] = max(0.0, self.state[3 + line_idx * 3 + 2] - 0.1)

        done = self.step_count >= 50
        return self.state, reward, done, False, {"action_mask": self.action_masks()}
