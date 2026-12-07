"""Tests for Maskable RL Agent and Training Pipeline."""
import os
import pytest
import numpy as np

from backend.src.agents.rl_agent.agent import AutoPackEnv
from backend.src.agents.rl_agent.train import MaskablePolicy, train_maskable_policy
from backend.src.agents.rl_agent.inference import RLAgent
from backend.src.agents.rule_based.agent import AgentObservation, LineObservation


def test_autopack_env_action_masking():
    env = AutoPackEnv(seed=42)
    obs, info = env.reset()
    assert obs.shape == (12,)
    mask = info["action_mask"]
    assert len(mask) == 4
    # Defer is always valid
    assert mask[3] is True or mask[3] == 1


def test_maskable_policy_respects_masks():
    policy = MaskablePolicy(obs_dim=12, act_dim=4, seed=42)
    obs = np.ones(12, dtype=np.float32)
    # Mask out lines 1 and 2
    mask = np.array([False, False, True, True])
    probs = policy.forward(obs, mask)
    assert probs[0] == 0.0
    assert probs[1] == 0.0
    assert probs[2] > 0.0
    assert probs[3] > 0.0
    assert np.isclose(np.sum(probs), 1.0)


def test_rl_agent_inference_loads_checkpoint():
    agent = RLAgent()
    assert agent.policy is not None

    # Test decide() with mock observation
    line_obs = {
        1: LineObservation(
            line=1, eligible=True, conveyor_state="running",
            motor_temp_mdeg=40_000, motor_temp_fresh=True, motor_temp_confidence=1.0,
            hopper_level=200, hopper_level_fresh=True, hopper_level_confidence=1.0,
            derating=False, queue_length=0
        ),
        2: LineObservation(
            line=2, eligible=True, conveyor_state="running",
            motor_temp_mdeg=42_000, motor_temp_fresh=True, motor_temp_confidence=1.0,
            hopper_level=200, hopper_level_fresh=True, hopper_level_confidence=1.0,
            derating=False, queue_length=1
        ),
        3: LineObservation(
            line=3, eligible=False, conveyor_state="fault",
            motor_temp_mdeg=80_000, motor_temp_fresh=True, motor_temp_confidence=1.0,
            hopper_level=10, hopper_level_fresh=True, hopper_level_confidence=1.0,
            derating=True, queue_length=2
        ),
    }

    obs = AgentObservation(
        order_id="test-ord-1",
        product="P1",
        candidate_batch=40,
        reservation_count=40,
        deadline_remaining_us=1_000_000_000,
        is_rush=False,
        line_observations=line_obs,
        eligibility_mask={1: True, 2: True, 3: False},
        observation_tick_us=0,
    )

    decision = agent.decide(obs, tick_us=100)
    assert decision.action in ["LINE_1", "LINE_2", "DEFER"]
    assert decision.selected_line != 3  # Line 3 was faulted and ineligible
    assert decision.policy_version == "maskable-ppo-v0.1.0"
