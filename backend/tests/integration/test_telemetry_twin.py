"""Tests for Virtual Telemetry Ingestion and Digital Twin isolation."""
import time
import pytest
from backend.src.telemetry.ingestion import TelemetryIngestionService, SmoothedValue
from backend.src.orchestrator.engine import ProductionOrchestrator


def test_smoothed_value_sampling_and_stale():
    sv = SmoothedValue(interval_s=0.1, alpha=0.5)
    t0 = time.time()
    # First update
    updated = sv.update(100.0, t0)
    assert updated is True
    assert sv.value == 100.0

    # Sub-interval update should be ignored
    updated_sub = sv.update(200.0, t0 + 0.05)
    assert updated_sub is False
    assert sv.value == 100.0

    # Next interval update applies smoothing: 0.5 * 200 + 0.5 * 100 = 150
    updated_next = sv.update(200.0, t0 + 0.15)
    assert updated_next is True
    assert sv.value == 150.0

    # Stale test
    assert not sv.is_stale(t0 + 0.2)
    assert sv.is_stale(t0 + 1.0)


def test_telemetry_ingestion_and_twin_snapshot():
    svc = TelemetryIngestionService()
    orch = ProductionOrchestrator()
    svc.refresh(orchestrator=orch)

    snap = svc.snapshot()
    assert snap["label"] == "SIMULATED"
    assert "line_1" in snap["lines"]
    assert "line_2" in snap["lines"]
    assert "line_3" in snap["lines"]

    # Verify per-signal observations are structured
    l1 = snap["lines"]["line_1"]
    assert "motor_temperature" in l1
    assert "conveyor_speed" in l1
    assert "dispenser_state" in l1
    assert "hopper_levels" in l1
    assert "P1" in l1["hopper_levels"]
    assert l1["hopper_levels"]["P1"]["value"] == 294


def test_twin_state_endpoint_isolation():
    svc = TelemetryIngestionService()
    orch = ProductionOrchestrator()
    twin_state = svc.twin_state(orchestrator=orch)

    assert twin_state["twin_model"] == "Lightweight Digital Twin Model"
    assert "1" in twin_state["lines"]
    assert "2" in twin_state["lines"]
    assert "3" in twin_state["lines"]
    assert twin_state["lines"]["1"]["condition"] in ["HEALTHY", "DERATED", "TRIPPED"]
