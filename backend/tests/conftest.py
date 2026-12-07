"""Pytest configuration and global fixtures for backend test suite."""
import pytest
from backend.src.system.lifecycle import get_lifecycle_manager, SystemState

@pytest.fixture(autouse=True)
def run_system_lifecycle_for_tests():
    """Ensure the system lifecycle is in RUNNING state during test runs so order intake is active."""
    mgr = get_lifecycle_manager()
    prev_state = mgr._state
    mgr._state = SystemState.RUNNING
    try:
        yield
    finally:
        mgr._state = prev_state
