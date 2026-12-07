"""Tests for Production Orchestration & Simulation Engine (Part 2)."""
import pytest

from backend.src.orchestrator.engine import ProductionOrchestrator, BOX_CAPACITY, STORAGE_COORD
from backend.src.orchestrator.models import BatchState, BoxState
from backend.src.inventory.models import BallState


def test_80_ball_single_box_order():
    """Verify Part 2 capacity: 80-ball box carries an entire max order (20 each SKU) in 1 box."""
    orch = ProductionOrchestrator()
    assert BOX_CAPACITY == 80
    assert len(orch.boxes) == 6
    # All 6 boxes start overlapping at exact same storage coordinates
    for b in orch.boxes.values():
        assert b.state == BoxState.STORAGE
        assert (b.x_mm, b.y_mm, b.z_mm) == STORAGE_COORD

    order = orch.submit_order(
        order_id="ord-max-80",
        customer_id="cust-1",
        items={"P1": 20, "P2": 20, "P3": 20, "P4": 20},
        order_type="standard",
        deadline_us=30_000_000,
    )

    assert order.total_balls == 80
    assert len(order.batches) == 1
    assert sum(order.batches[0].items_to_fill.values()) == 80


def test_end_to_end_orchestration_run():
    """Verify continuous execution: box dispatch, path traversal, dispensing, sink delivery, and reset."""
    orch = ProductionOrchestrator()
    assert orch.ledger.verify_conservation()

    order = orch.submit_order(
        order_id="ord-exec-10",
        customer_id="cust-1",
        items={"P1": 5, "P2": 5},
        order_type="rush",
        deadline_us=30_000_000,
    )

    assert order.state == "ACCEPTED"
    assert len(order.batches) == 1

    events_run = orch.run_until_complete(max_ticks_us=60_000_000)
    assert events_run > 0
    assert order.state == "COMPLETED"
    assert order.filled_balls == 10
    assert order.batches[0].state == BatchState.COMPLETED
    assert len(order.batches[0].filled_ball_ids) == 10

    # Delivered balls moved to SHIPPED and removed from active scene / box
    assert orch.ledger.verify_conservation()
    state_counts = orch.ledger.count_by_state()
    assert state_counts[BallState.SHIPPED] == 10
    assert state_counts[BallState.IN_BOX] == 0
    assert state_counts[BallState.AVAILABLE] == 3528 - 10
    assert len(orch.ledger.get_active_balls_for_visualization(orch.sim.sim_tick_us)) == 0

    # Box reset to exact storage coordinates
    for b in orch.boxes.values():
        assert b.state == BoxState.STORAGE
        assert b.fill_count == 0
        assert (b.x_mm, b.y_mm, b.z_mm) == STORAGE_COORD


def test_multi_line_allocation_under_thermal_load():
    """Verify that when Line 1 is hot, agent allocates to cooler lines."""
    orch = ProductionOrchestrator()
    orch.thermal_states[1].t_motor_mdeg = 85_000
    orch.thermal_states[1].derated = True

    order = orch.submit_order(
        order_id="ord-thermal-dist",
        customer_id="cust-1",
        items={"P1": 10},
        order_type="standard",
        deadline_us=60_000_000,
    )

    orch.run_until_complete(max_ticks_us=60_000_000)
    assert order.state == "COMPLETED"
    assert order.batches[0].line in (2, 3)


def test_clock_and_pause_behavior_separates_sim_and_deadline():
    """Verify pausing production stops sim_tick_us while customer deadline progresses."""
    orch = ProductionOrchestrator()
    order = orch.submit_order(
        order_id="ord-clock-test",
        customer_id="cust-clock",
        items={"P1": 5},
        order_type="rush",
        deadline_us=60_000_000,
    )

    orch.pause()
    assert orch.is_paused is True
    assert orch.sim.sim_tick_us == 0

    orch.advance(5_000_000)
    assert orch.sim.sim_tick_us == 0

    orch.sim.advance_deadline_clock(3_000_000)
    assert orch.sim.sim_tick_us == 0
    assert orch.sim.deadline_tick_us >= 3_000_000

    orch.resume()
    assert orch.is_paused is False

    events_run = orch.run_until_complete(max_ticks_us=60_000_000)
    assert events_run > 0
    assert orch.sim.sim_tick_us > 0
    assert order.state == "COMPLETED"
