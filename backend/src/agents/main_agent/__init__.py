"""Main Agent package — independent sandbox evaluator and candidate arbiter."""
from .agent import (
    MAIN_AGENT_VERSION,
    MainAgent,
    evaluate_plan_in_sandbox,
    get_scoring_calibration,
    score_evaluation_metrics,
)

__all__ = [
    "MAIN_AGENT_VERSION",
    "MainAgent",
    "evaluate_plan_in_sandbox",
    "get_scoring_calibration",
    "score_evaluation_metrics",
]
