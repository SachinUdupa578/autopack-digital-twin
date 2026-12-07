"""Unit tests for AutoPack core modules."""
import pytest
from decimal import Decimal

from backend.src.inventory.models import (
    InventoryLedger, HopperConfig, Product, BallState,
    TOTAL_INITIAL_BALLS, TOTAL_HOPPERS, INITIAL_BALLS_PER_HOPPER
)
from backend.src.simulation.geometry.box import (
    CANDIDATE_BOX, capacity_in_dimension, box_capacity
)
from backend.src.simulation.thermal.exp_table import exp_neg_x_fixed, FIXED_POINT_SCALE
from backend.src.simulation.thermal.engine import (
    ThermalParams, ThermalState, advance_thermal
)
from backend.src.orders.deadline import DeadlinePolicy, UnloadedCycleTimeEstimator
from backend.src.orders.saga import OrderSaga, PRODUCT_PRICES_PAISE
from backend.src.agents.rule_based.agent import (
    RuleBasedAgent, AgentObservation, LineObservation, AgentAction
)


def test_inventory_conservation():
    """Verify inventory invariant: 3 lines × 4 hoppers = 12 hoppers, 294 balls each = 3,528 total."""
    ledger = InventoryLedger()
    configs = []
    for line in (1, 2, 3):
        for pos, prod in [(1, Product.P1), (2, Product.P2), (3, Product.P3), (4, Product.P4)]:
            configs.append(HopperConfig(f"hopper-L{line}-P{pos}", line, pos, prod))
    
    assert len(configs) == 12
    total = ledger.receive_opening_stock("TEST_RECEIPT", configs, tick_us=0)
    assert total == 3528
    assert ledger.verify_conservation()
    
    # Check counts per product
    for p in Product:
        assert ledger.count_available_by_product(p) == 3 * 294

    # Test reservation
    ok = ledger.reserve_product_level("res-1", "ord-1", Product.P1, 40, tick_us=100)
    assert ok
    assert ledger.count_available_by_product(Product.P1) == (3 * 294) - 40
    assert ledger.verify_conservation()


def test_box_capacity_arithmetic():
    """Verify exact integer floor division: N = max(0, (U - d) // p + 1) and 5x4x2 = 40 balls."""
    # d = 3000, p = 3050
    assert capacity_in_dimension(15200) == 5
    assert capacity_in_dimension(12150) == 4
    assert capacity_in_dimension(6050) == 2
    assert CANDIDATE_BOX.capacity == 40
    assert CANDIDATE_BOX.nx == 5
    assert CANDIDATE_BOX.ny == 4
    assert CANDIDATE_BOX.nz == 2


def test_thermal_exp_lookup_table():
    """Verify fixed-point exp(-x) accuracy within 0.01 error."""
    # exp(0) = 1.0 -> FIXED_POINT_SCALE
    assert exp_neg_x_fixed(0, 10000) == FIXED_POINT_SCALE
    
    # exp(-1) ≈ 0.36787944117
    val = exp_neg_x_fixed(10000, 10000) / FIXED_POINT_SCALE
    expected = float((-Decimal(1)).exp())
    assert abs(val - expected) < 0.001


def test_thermal_advance():
    """Verify motor heating under duty cycle."""
    params = ThermalParams(tau_us=300_000_000, delta_t_max_mdeg=60_000)
    state = ThermalState(
        motor_id="motor_1",
        t_motor_mdeg=25_000,
        t_ambient_mdeg=25_000,
        duty_ppm=1_000_000,  # 100% duty
        last_tick_us=0
    )
    # Advance 300 seconds (1 tau): should reach 25 + 60*(1 - 1/e) ≈ 25 + 37.9 = 62.9°C
    advanced = advance_thermal(state, params, to_tick_us=300_000_000)
    temp_c = advanced.t_motor_mdeg / 1000.0
    assert 62.0 <= temp_c <= 64.0


def test_deadline_policy_and_estimator():
    """Verify standard (1.50x) and rush (1.15x) deadline calculations."""
    policy = DeadlinePolicy()
    estimator = UnloadedCycleTimeEstimator()
    items = {"P1": 10, "P2": 10}
    
    cycle_time_us, deadline_std = estimator.estimate(items, policy, "standard")
    _, deadline_rush = estimator.estimate(items, policy, "rush")
    
    assert cycle_time_us > 0
    assert deadline_std > cycle_time_us
    assert deadline_rush < deadline_std
    # std should be approximately 1.50 * cycle_time
    assert abs(deadline_std - int(1.50 * cycle_time_us)) <= 1000


def test_order_saga_validation():
    """Verify order limit checks (max 20 per product, max 80 total, rush surcharge)."""
    # 1. Valid order
    saga = OrderSaga("key-1", "cust-1", "uid-1", {"P1": 20, "P2": 20}, "standard", "sess-1")
    valid, _, total_paise = saga.validate_items()
    assert valid
    assert total_paise == (20 * 10000) + (20 * 20000)

    # 2. Rush surcharge (20%)
    saga_rush = OrderSaga("key-2", "cust-1", "uid-1", {"P1": 10}, "rush", "sess-1")
    valid, _, total_rush = saga_rush.validate_items()
    assert valid
    base = 10 * 10000  # 100,000 paise
    expected_rush = base + int(base * 0.20)  # 120,000 paise
    assert total_rush == expected_rush

    # 3. Limit violation > 20 per product
    saga_invalid = OrderSaga("key-3", "cust-1", "uid-1", {"P1": 21}, "standard", "sess-1")
    valid, reason, _ = saga_invalid.validate_items()
    assert not valid
    assert "exceeds max 20" in reason

    # 4. Limit violation > 80 total balls
    saga_invalid_total = OrderSaga("key-4", "cust-1", "uid-1", {"P1": 20, "P2": 20, "P3": 20, "P4": 20, "P5": 5}, "standard", "sess-1")
    valid, reason, _ = saga_invalid_total.validate_items()
    assert not valid


def test_rule_based_agent_deterministic_choice():
    """Verify Rule-Based Agent deterministic scoring and line selection."""
    agent = RuleBasedAgent()
    line_obs = {
        1: LineObservation(
            line=1, eligible=True, conveyor_state="running",
            motor_temp_mdeg=70_000, motor_temp_fresh=True, motor_temp_confidence=1.0,
            hopper_level=294, hopper_level_fresh=True, hopper_level_confidence=1.0,
            derating=False, queue_length=3
        ),
        2: LineObservation(
            line=2, eligible=True, conveyor_state="running",
            motor_temp_mdeg=35_000, motor_temp_fresh=True, motor_temp_confidence=1.0,
            hopper_level=294, hopper_level_fresh=True, hopper_level_confidence=1.0,
            derating=False, queue_length=0
        ),
        3: LineObservation(
            line=3, eligible=True, conveyor_state="running",
            motor_temp_mdeg=45_000, motor_temp_fresh=True, motor_temp_confidence=1.0,
            hopper_level=294, hopper_level_fresh=True, hopper_level_confidence=1.0,
            derating=False, queue_length=1
        ),
    }
    obs = AgentObservation(
        order_id="ord-test",
        product="P1",
        candidate_batch=40,
        reservation_count=40,
        deadline_remaining_us=3_600_000_000,
        is_rush=False,
        line_observations=line_obs,
        eligibility_mask={1: True, 2: True, 3: True},
        observation_tick_us=0,
    )
    decision = agent.decide(obs, tick_us=100)
    # Line 2 is cooler (35°C vs 70°C and 45°C) and has 0 queue, so it must win
    assert decision.action == AgentAction.LINE_2
    assert decision.selected_line == 2
