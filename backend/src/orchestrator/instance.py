"""Singleton instance of the ProductionOrchestrator for the backend application."""
from __future__ import annotations

from typing import Optional
from .engine import ProductionOrchestrator
from ..config.settings import get_settings

_orchestrator: Optional[ProductionOrchestrator] = None


def get_orchestrator() -> ProductionOrchestrator:
    global _orchestrator
    if _orchestrator is None:
        try:
            db_path = get_settings().db_path
        except Exception:
            db_path = None
        if db_path:
            _orchestrator = ProductionOrchestrator.from_persisted_checkpoint(db_path)
        else:
            _orchestrator = ProductionOrchestrator()
    return _orchestrator
