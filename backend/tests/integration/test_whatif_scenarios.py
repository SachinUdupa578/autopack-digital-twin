"""Tests for What-If Scenarios and Shadow Simulation Isolation."""
import pytest
from backend.src.scenarios.engine import WhatIfEngine
from backend.src.orchestrator.engine import ProductionOrchestrator


def test_whatif_snapshot_orchestrator():
    engine = WhatIfEngine()
    orch = ProductionOrchestrator()
    snap = engine.snapshot_orchestrator(orch)

    assert snap["version"] == "1.0"
    assert "boxes" in snap
    assert len(snap["boxes"]) == 6
    assert "thermal_states" in snap
    assert len(snap["thermal_states"]) == 3
    assert "hoppers" in snap
    assert len(snap["hoppers"]) == 12


def test_whatif_isolated_shadow_does_not_mutate_live():
    engine = WhatIfEngine()
    live_orch = ProductionOrchestrator()
    live_orders_before = len(live_orch.orders)

    # Run high ambient scenario
    res = engine.run_isolated_shadow(preset_id="high_ambient", ambient_temp_c=45.0, order_count=5)
    assert res["total_orders"] == 5
    assert "scenario_id" in res
    assert res["on_time_percentage"] >= 0.0

    # Ensure live orchestrator has 0 orders and was untouched
    assert len(live_orch.orders) == live_orders_before


def test_whatif_csv_export():
    engine = WhatIfEngine()
    engine.run_isolated_shadow(preset_id="rush_surge", order_count=3)
    csv_str = engine.export_csv()
    assert "scenario_id,preset_id,agent" in csv_str
    assert "rush_surge" in csv_str
