"""Main Agent — Independent Sandbox Evaluator, Scorer & Plan Arbiter.

Implements all Part 4 Main Agent guarantees:
- Evaluates Rule-Based Agent (Candidate A) and RL Agent (Candidate B) sequentially
  using completely isolated Twin/orchestrator sandboxes cloned from the same
  immutable baseline snapshot without ever disturbing live Production or Twin.
- Scores plans 0–100 on Order Completion Performance and 0–100 on Asset Health
  Preservation using calibrated asset budgets from config/scoring_calibration.json.
- Computes final_score = 0.5 * order_completion_score + 0.5 * health_preservation_score
  and breaks exact ties by faster predicted_makespan_s.
- Rejects candidates with hard safety/feasibility violations, retries with bounded
  constraints if both are unsafe, permanently blocks rejected canonical signatures,
  and logs COUNTERFACTUAL_TWIN vs ACTUAL_PRODUCTION RL experience distinctly.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, TYPE_CHECKING

from backend.src.agents.error_log import SharedErrorLogService, get_error_log_service
from backend.src.agents.plan_contracts import (
    AssetTrajectoryPrediction,
    BatchBaselineSnapshot,
    CandidatePlanSpec,
    PlanScoreBreakdown,
    TwinEvaluationReport,
)
from backend.src.simulation.health.degradation import get_health_calibration

if TYPE_CHECKING:
    from backend.src.agents.rl_agent.inference import RLAgent
    from backend.src.agents.rule_based.agent import RuleBasedAgent
    from backend.src.orchestrator.engine import ProductionOrchestrator

MAIN_AGENT_VERSION = "main-arbiter-v1.0.0"

_SCORING_CONFIG_PATH = Path(__file__).resolve().parents[4] / "config" / "scoring_calibration.json"
_CACHED_SCORING_CAL: Optional[Dict[str, Any]] = None


def get_scoring_calibration() -> Dict[str, Any]:
    """Load and cache scoring calibration weights & asset budgets."""
    global _CACHED_SCORING_CAL
    if _CACHED_SCORING_CAL is None:
        if _SCORING_CONFIG_PATH.exists():
            _CACHED_SCORING_CAL = json.loads(_SCORING_CONFIG_PATH.read_text(encoding="utf-8"))
        else:
            _CACHED_SCORING_CAL = {
                "weights_version": "scoring-v1.0.0",
                "order_completion": {
                    "default_batch_service_target_s": 45.0,
                    "rush_target_multiplier": 0.65,
                    "incomplete_penalty_exponent": 1.0,
                },
                "health_preservation": {
                    "mean_weight": 0.5,
                    "worst_asset_weight": 0.5,
                    "allowed_degradation_budget": {
                        "hopper_chute_dispenser": 0.08,
                        "production_conveyor": 0.06,
                        "main_conveyor": 0.06,
                        "transfer_branch": 0.07,
                    },
                },
                "final_score": {
                    "order_completion_weight": 0.5,
                    "health_preservation_weight": 0.5,
                    "tie_break_rule": "faster_predicted_makespan_s",
                },
            }
    return _CACHED_SCORING_CAL


def score_evaluation_metrics(
    baseline: BatchBaselineSnapshot,
    predicted_completion_pct: float,
    predicted_makespan_s: float,
    predicted_orders_per_s: float,
    asset_predictions: Dict[str, AssetTrajectoryPrediction],
) -> PlanScoreBreakdown:
    """Compute transparent 0–100 Order Completion, Health Preservation, and 50/50 Final scores."""
    cal = get_scoring_calibration()
    health_cal = get_health_calibration()

    oc_cfg = cal.get("order_completion", {})
    hp_cfg = cal.get("health_preservation", {})
    fs_cfg = cal.get("final_score", {})

    n_orders = max(1, len(baseline.orders))
    total_balls = max(1, sum(o.total_balls for o in baseline.orders))
    rush_count = sum(1 for o in baseline.orders if o.order_type == "rush")
    rush_frac = rush_count / n_orders

    base_target = float(oc_cfg.get("default_batch_service_target_s", 45.0))
    rush_mult = float(oc_cfg.get("rush_target_multiplier", 0.65))
    effective_rush_scale = (1.0 - rush_frac) + rush_frac * rush_mult
    ref_time_s = round(
        max(15.0, base_target * (0.70 + 0.30 * n_orders) * effective_rush_scale),
        3,
    )

    completion_fraction = max(0.0, min(1.0, float(predicted_completion_pct) / 100.0))
    exp = float(oc_cfg.get("incomplete_penalty_exponent", 1.0))
    time_ratio = min(1.0, ref_time_s / max(0.5, float(predicted_makespan_s)))
    order_completion_score = round(100.0 * (completion_fraction ** exp) * time_ratio, 3)

    # Health preservation: compare affected assets against configured degradation budgets
    budgets: Dict[str, float] = hp_cfg.get("allowed_degradation_budget", {})
    load_scale = max(1.0, total_balls / 40.0)

    preservations: List[Tuple[str, float]] = []
    for aid, pred in asset_predictions.items():
        if pred.expected_run_s <= 0.0 and pred.predicted_degradation <= 1e-6:
            continue
        budget = float(budgets.get(pred.asset_type, 0.07)) * load_scale
        deg = max(0.0, float(pred.predicted_degradation))
        pres = max(0.0, min(100.0, 100.0 * (1.0 - deg / max(1e-4, budget))))
        preservations.append((aid, pres))

    if preservations:
        mean_pres = sum(p for _, p in preservations) / len(preservations)
        worst_aid, worst_pres = min(preservations, key=lambda kv: kv[1])
    else:
        mean_pres = 100.0
        worst_aid, worst_pres = None, 100.0

    mw = float(hp_cfg.get("mean_weight", 0.5))
    ww = float(hp_cfg.get("worst_asset_weight", 0.5))
    health_preservation_score = round(mw * mean_pres + ww * worst_pres, 3)

    cw = float(fs_cfg.get("order_completion_weight", 0.5))
    hw = float(fs_cfg.get("health_preservation_weight", 0.5))
    final_score = round(cw * order_completion_score + hw * health_preservation_score, 3)

    return PlanScoreBreakdown(
        order_completion_score=order_completion_score,
        health_preservation_score=health_preservation_score,
        final_score=final_score,
        completion_fraction=round(completion_fraction, 4),
        reference_batch_time_s=ref_time_s,
        predicted_batch_completion_time_s=round(float(predicted_makespan_s), 3),
        orders_per_second=round(float(predicted_orders_per_s), 4),
        mean_affected_preservation=round(mean_pres, 3),
        worst_affected_preservation=round(worst_pres, 3),
        worst_asset_id=worst_aid,
        model_version=health_cal.model_version,
        weights_version=str(cal.get("weights_version", "scoring-v1.0.0")),
    )


def evaluate_plan_in_sandbox(
    live_orch: "ProductionOrchestrator",
    baseline: BatchBaselineSnapshot,
    plan: CandidatePlanSpec,
    horizon_s: float = 300.0,
) -> TwinEvaluationReport:
    """Execute one candidate plan in a completely isolated Twin sandbox clone.

    Always clones fresh from `live_orch` so prior candidate sandboxes and live
    Production state are completely isolated from each other.
    """
    cal = get_health_calibration()
    now_ms = int(time.time() * 1000)
    violations: List[str] = list(plan.feasibility_issues)
    is_feasible = bool(plan.safety_valid)

    # Short-circuit only if plan itself has impossible stock/equipment allocations,
    # still scoring it cleanly as 0.0 / unsafe so comparison records are complete.
    if not is_feasible:
        breakdown = score_evaluation_metrics(
            baseline=baseline,
            predicted_completion_pct=0.0,
            predicted_makespan_s=max(1.0, plan.predicted_makespan_s),
            predicted_orders_per_s=0.0,
            asset_predictions=plan.asset_predictions,
        )
        return TwinEvaluationReport(
            plan_id=plan.plan_id,
            agent_type=plan.agent_type,
            plan_signature=plan.plan_signature,
            is_safe=False,
            is_feasible=False,
            safety_violations=violations or ["Plan infeasible at baseline"],
            predicted_makespan_s=round(float(plan.predicted_makespan_s), 3),
            predicted_completion_pct=0.0,
            predicted_on_time_orders=0,
            predicted_orders_per_s=0.0,
            asset_predictions=plan.asset_predictions,
            score_breakdown=breakdown,
            sandbox_steps_executed=0,
            evaluated_at_ms=now_ms,
        )

    sandbox = live_orch.clone_isolated_sandbox()
    start_tick_us = sandbox.sim.sim_tick_us
    start_prot_count = len(sandbox.protection_events)
    initially_stopped = {
        aid for aid, st in sandbox.asset_states.items() if st.protected_stopped
    }
    initially_faulted_or_latched: Set[str] = set()
    for aid, st in sandbox.asset_states.items():
        ac_0 = cal.asset_classes.get(st.asset_type)
        crit_t0 = ac_0.thresholds["temperature_c"].critical if (ac_0 and "temperature_c" in ac_0.thresholds) else 95.0
        crit_v0 = ac_0.thresholds["vibration_mms"].critical if (ac_0 and "vibration_mms" in ac_0.thresholds) else 8.0
        crit_c0 = ac_0.thresholds["current_amps"].critical if (ac_0 and "current_amps" in ac_0.thresholds) else 999.0
        b_ast = baseline.asset_states.get(aid, {})
        if (
            st.protected_stopped
            or bool(st.latched_critical_metrics)
            or st.jam_active
            or st.chute_blocked
            or st.motor_unavailable
            or st.fault_state in ("CRITICAL", "PROTECTED_STOP", "UNAVAILABLE", "RESTORED_PENDING_APPROVAL")
            or st.temperature_c >= crit_t0
            or st.vibration_mms >= crit_v0
            or st.current_amps >= crit_c0
            or st.health_score < 35.0
            or bool(b_ast.get("protected_stopped"))
            or bool(b_ast.get("latched_critical_metrics"))
            or b_ast.get("fault_state") in ("PROTECTED_STOP", "UNAVAILABLE", "RESTORED_PENDING_APPROVAL")
        ):
            initially_faulted_or_latched.add(aid)

    used_lines: Set[int] = set()
    used_assets: Set[str] = set(plan.asset_predictions.keys())
    for al in getattr(plan, "allocations", []):
        for ln in getattr(al, "line_sequence", []):
            used_lines.add(int(ln))
        for fa in getattr(al, "feed_assignments", []):
            used_assets.add(fa.feed_asset_id)
            used_lines.add(int(fa.line))
    for ln in used_lines:
        used_assets.add(f"L{ln}_PRODUCT_CONVEYOR")
        used_assets.add(f"L{ln}_BOX_BRANCH")
    if getattr(plan, "allocations", None):
        used_assets.add("MAIN_BOX_CONVEYOR")

    # Enforce strict pre-plan routing safety: used lines/conveyors/feeds must not be faulted/latched
    if getattr(plan, "allocations", None) and "MAIN_BOX_CONVEYOR" in initially_faulted_or_latched:
        violations.append("MAIN_BOX_CONVEYOR is faulted/stopped at baseline")
    for ln in sorted(used_lines):
        if (
            ln in baseline.unavailable_lines
            or f"L{ln}_PRODUCT_CONVEYOR" in initially_faulted_or_latched
            or f"L{ln}_BOX_BRANCH" in initially_faulted_or_latched
        ):
            violations.append(f"Plan routes orders onto faulted/unavailable Line {ln}")

    start_states = {
        aid: {
            "health": float(st.health_score),
            "temp": float(st.temperature_c),
            "vib": float(st.vibration_mms),
            "curr": float(st.current_amps),
            "type": st.asset_type,
        }
        for aid, st in sandbox.asset_states.items()
    }

    try:
        sandbox.apply_winning_plan(plan)
    except Exception as exc:
        violations.append(f"Sandbox commit/revalidation rejected: {exc}")
        breakdown = score_evaluation_metrics(
            baseline=baseline,
            predicted_completion_pct=0.0,
            predicted_makespan_s=max(1.0, plan.predicted_makespan_s),
            predicted_orders_per_s=0.0,
            asset_predictions=plan.asset_predictions,
        )
        return TwinEvaluationReport(
            plan_id=plan.plan_id,
            agent_type=plan.agent_type,
            plan_signature=plan.plan_signature,
            is_safe=False,
            is_feasible=False,
            safety_violations=violations,
            predicted_makespan_s=round(float(plan.predicted_makespan_s), 3),
            predicted_completion_pct=0.0,
            predicted_on_time_orders=0,
            predicted_orders_per_s=0.0,
            asset_predictions=plan.asset_predictions,
            score_breakdown=breakdown,
            sandbox_steps_executed=0,
            evaluated_at_ms=now_ms,
        )

    steps = sandbox.run_until_complete(max_ticks_us=start_tick_us + int(horizon_s * 1_000_000))
    end_tick_us = sandbox.sim.sim_tick_us
    sim_makespan_s = max(0.5, round((end_tick_us - start_tick_us) / 1_000_000.0, 3))

    # Measure order completion & on-time performance in isolated sandbox
    completed_orders = 0
    on_time_orders = 0
    order_deadlines = {o.order_id: o.deadline_us for o in plan.orders}
    for ord_spec in plan.orders:
        s_ord = sandbox.orders.get(ord_spec.order_id)
        if s_ord and s_ord.state == "COMPLETED":
            completed_orders += 1
            dl = order_deadlines.get(ord_spec.order_id, 0)
            if dl <= 0 or (s_ord.completed_at_us or end_tick_us) <= dl:
                on_time_orders += 1
        else:
            violations.append(f"Order {ord_spec.order_id} failed to finish within {horizon_s:.0f}s sandbox horizon")

    n_orders = max(1, len(plan.orders))
    completion_pct = round(100.0 * completed_orders / n_orders, 2)
    orders_per_s = round(completed_orders / max(0.5, sim_makespan_s), 4)

    if len(sandbox.protection_events) > start_prot_count:
        new_events = sandbox.protection_events[start_prot_count:]
        for pev in new_events:
            pev_aid = pev.get("asset_id")
            if pev_aid not in used_assets and pev_aid in initially_faulted_or_latched:
                continue
            violations.append(
                f"Protection stop triggered in sandbox for {pev_aid}: {pev.get('reason')}"
            )

    if not sandbox.ledger.verify_conservation():
        violations.append("Inventory conservation check failed in sandbox")

    # Combine sandbox end states with pre-plan peak estimates for affected assets
    combined_preds: Dict[str, AssetTrajectoryPrediction] = {}
    for aid, st in sandbox.asset_states.items():
        is_used = aid in used_assets
        was_pre_faulted = aid in initially_faulted_or_latched
        if not is_used and was_pre_faulted:
            # Pre-existing scenario/latched fault on an avoided line/asset must NOT
            # classify a healthy bypass plan as UNSAFE or penalize its health score.
            continue

        s0 = start_states[aid]
        pre_pred = plan.asset_predictions.get(aid)
        actual_deg = max(0.0, round(s0["health"] - float(st.health_score), 5))
        newly_stopped = st.protected_stopped and aid not in initially_stopped
        ac = cal.asset_classes[st.asset_type]
        crit_t = ac.thresholds["temperature_c"].critical if "temperature_c" in ac.thresholds else 95.0
        crit_v = ac.thresholds["vibration_mms"].critical if "vibration_mms" in ac.thresholds else 8.0
        crit_c = ac.thresholds["current_amps"].critical if "current_amps" in ac.thresholds else 999.0
        peak_t = max(float(st.temperature_c), pre_pred.peak_temp_c if pre_pred else float(st.temperature_c))
        peak_v = max(float(st.vibration_mms), pre_pred.peak_vibration_mms if pre_pred else float(st.vibration_mms))
        peak_c = max(float(st.current_amps), pre_pred.peak_current_amps if pre_pred else float(st.current_amps))
        hard_limit = bool(
            newly_stopped
            or peak_t >= crit_t
            or peak_v >= crit_v
            or peak_c >= crit_c
            or st.health_score < 35.0
            or (pre_pred.violates_hard_limit if pre_pred else False)
        )
        if hard_limit:
            reason = f"{aid} violated safety envelope (T={peak_t:.1f}C, V={peak_v:.2f}mm/s, H={st.health_score:.1f}%)"
            if reason not in violations:
                violations.append(reason)

        # Include any asset that participated in plan predictions or degraded in sandbox
        if pre_pred is not None or actual_deg > 1e-6 or newly_stopped:
            combined_preds[aid] = AssetTrajectoryPrediction(
                asset_id=aid,
                asset_type=st.asset_type,
                model_version=cal.model_version,
                expected_run_s=pre_pred.expected_run_s if pre_pred else round(sim_makespan_s, 2),
                expected_load_ratio=pre_pred.expected_load_ratio if pre_pred else 0.5,
                start_health=round(s0["health"], 4),
                predicted_end_health=round(float(st.health_score), 4),
                predicted_degradation=max(actual_deg, pre_pred.predicted_degradation if pre_pred else 0.0),
                peak_temp_c=round(peak_t, 2),
                peak_vibration_mms=round(peak_v, 3),
                peak_current_amps=round(peak_c, 3),
                violates_hard_limit=hard_limit,
                limiting_reason=pre_pred.limiting_reason if (pre_pred and pre_pred.limiting_reason) else (
                    "sandbox_protection_trip" if newly_stopped else None
                ),
            )

    is_safe = len(violations) == 0 and completed_orders == len(plan.orders)
    breakdown = score_evaluation_metrics(
        baseline=baseline,
        predicted_completion_pct=completion_pct,
        predicted_makespan_s=sim_makespan_s,
        predicted_orders_per_s=orders_per_s,
        asset_predictions=combined_preds,
    )

    return TwinEvaluationReport(
        plan_id=plan.plan_id,
        agent_type=plan.agent_type,
        plan_signature=plan.plan_signature,
        is_safe=is_safe,
        is_feasible=True,
        safety_violations=violations,
        predicted_makespan_s=sim_makespan_s,
        predicted_completion_pct=completion_pct,
        predicted_on_time_orders=on_time_orders,
        predicted_orders_per_s=orders_per_s,
        asset_predictions=combined_preds,
        score_breakdown=breakdown,
        sandbox_steps_executed=steps,
        evaluated_at_ms=int(time.time() * 1000),
    )


class MainAgent:
    """Independent arbiter sequentially testing Rule-Based and RL candidates in Twin sandboxes."""

    def __init__(
        self,
        error_log: Optional[SharedErrorLogService] = None,
        max_retries: int = 3,
    ) -> None:
        self.error_log = error_log or get_error_log_service()
        self.max_retries = max_retries
        self.version = MAIN_AGENT_VERSION

    @staticmethod
    def _extract_offending_assets(report: TwinEvaluationReport) -> Set[str]:
        offending: Set[str] = set()
        for aid, pred in report.asset_predictions.items():
            if pred.violates_hard_limit:
                offending.add(aid)
        for v in report.safety_violations:
            for aid in report.asset_predictions:
                if aid in v:
                    offending.add(aid)
        return offending

    def evaluate_batch(
        self,
        live_orch: "ProductionOrchestrator",
        baseline: BatchBaselineSnapshot,
        rule_agent: "RuleBasedAgent",
        rl_agent: "RLAgent",
    ) -> Dict[str, Any]:
        """Run sequential isolated sandbox comparisons and select a safe winning plan.

        Never modifies `live_orch`. Returns structured arbitration result with
        both candidates, reports, winning_plan (or None if safely deferred),
        retry count, and recorded history entry.
        """
        avoid_assets: Set[str] = set()
        attempts_log: List[Dict[str, Any]] = []

        for attempt in range(self.max_retries):
            # 1. Both planning agents observe the IDENTICAL frozen baseline
            rule_plan = rule_agent.plan_batch(
                baseline,
                error_log=self.error_log,
                attempt_idx=attempt,
                extra_avoid_assets=avoid_assets,
            )
            rl_plan = rl_agent.plan_batch(
                baseline,
                error_log=self.error_log,
                attempt_idx=attempt,
                extra_avoid_assets=avoid_assets,
            )

            # 2. Enforce permanent block gate before/alongside Twin evaluation
            rule_blocked = self.error_log.is_plan_blocked(rule_plan.plan_signature)
            rl_blocked = self.error_log.is_plan_blocked(rl_plan.plan_signature)
            rule_plan.blocked_by_history = rule_blocked
            rl_plan.blocked_by_history = rl_blocked

            # 3. Sequential isolated Twin sandbox A (Rule-Based) -> fresh isolate -> Sandbox B (RL)
            rule_report = evaluate_plan_in_sandbox(live_orch, baseline, rule_plan)
            rl_report = evaluate_plan_in_sandbox(live_orch, baseline, rl_plan)

            rule_eligible = rule_report.is_safe and rule_report.is_feasible and not rule_blocked
            rl_eligible = rl_report.is_safe and rl_report.is_feasible and not rl_blocked

            attempts_log.append({
                "attempt": attempt + 1,
                "rule_score": rule_report.score_breakdown.final_score,
                "rule_safe": rule_eligible,
                "rl_score": rl_report.score_breakdown.final_score,
                "rl_safe": rl_eligible,
            })

            winning_plan: Optional[CandidatePlanSpec] = None
            rejected_plan: Optional[CandidatePlanSpec] = None
            winning_report: Optional[TwinEvaluationReport] = None
            tie_broken_by_time = False
            rejection_category = "SCORE_REJECTED"
            reason = ""

            if rule_eligible and rl_eligible:
                s_rule = rule_report.score_breakdown.final_score
                s_rl = rl_report.score_breakdown.final_score
                if abs(s_rule - s_rl) <= 1e-6:
                    tie_broken_by_time = True
                    if rl_report.predicted_makespan_s < rule_report.predicted_makespan_s - 1e-6:
                        winning_plan, rejected_plan = rl_plan, rule_plan
                        winning_report = rl_report
                        reason = (
                            f"Exact composite score tie ({s_rl:.3f}); RL Agent won tie-breaker "
                            f"on faster predicted completion ({rl_report.predicted_makespan_s:.2f}s vs "
                            f"{rule_report.predicted_makespan_s:.2f}s)."
                        )
                    else:
                        winning_plan, rejected_plan = rule_plan, rl_plan
                        winning_report = rule_report
                        reason = (
                            f"Exact composite score tie ({s_rule:.3f}); Rule-Based Agent won tie-breaker "
                            f"({rule_report.predicted_makespan_s:.2f}s vs {rl_report.predicted_makespan_s:.2f}s)."
                        )
                elif s_rl > s_rule:
                    winning_plan, rejected_plan = rl_plan, rule_plan
                    winning_report = rl_report
                    reason = (
                        f"RL Agent won on higher composite Twin score "
                        f"({s_rl:.2f} vs {s_rule:.2f}; perf={rl_report.score_breakdown.order_completion_score:.1f}, "
                        f"health={rl_report.score_breakdown.health_preservation_score:.1f})."
                    )
                else:
                    winning_plan, rejected_plan = rule_plan, rl_plan
                    winning_report = rule_report
                    reason = (
                        f"Rule-Based Agent won on higher composite Twin score "
                        f"({s_rule:.2f} vs {s_rl:.2f}; perf={rule_report.score_breakdown.order_completion_score:.1f}, "
                        f"health={rule_report.score_breakdown.health_preservation_score:.1f})."
                    )

            elif rl_eligible and not rule_eligible:
                winning_plan, rejected_plan = rl_plan, rule_plan
                winning_report = rl_report
                rejection_category = "SAFETY_REJECTED"
                reason = (
                    f"RL Agent selected (score={rl_report.score_breakdown.final_score:.2f}); "
                    f"Rule-Based candidate ineligible ({'; '.join(rule_report.safety_violations[:2]) or 'blocked'})."
                )
            elif rule_eligible and not rl_eligible:
                winning_plan, rejected_plan = rule_plan, rl_plan
                winning_report = rule_report
                rejection_category = "SAFETY_REJECTED"
                reason = (
                    f"Rule-Based Agent selected (score={rule_report.score_breakdown.final_score:.2f}); "
                    f"RL candidate ineligible ({'; '.join(rl_report.safety_violations[:2]) or 'blocked'})."
                )
            else:
                # BOTH unsafe/infeasible/blocked: log both permanently and retry with tighter constraints
                rejection_category = "SAFETY_REJECTED"
                reason = (
                    f"Attempt {attempt + 1}: Both candidates unsafe or blocked. "
                    f"Rule=[{'; '.join(rule_report.safety_violations[:1])}], "
                    f"RL=[{'; '.join(rl_report.safety_violations[:1])}]"
                )
                self.error_log.record_comparison(
                    baseline=baseline,
                    rule_plan=rule_plan,
                    rule_report=rule_report,
                    rl_plan=rl_plan,
                    rl_report=rl_report,
                    winning_plan=None,
                    rejected_plan=rule_plan,
                    decision_reason=reason,
                    rejection_category=rejection_category,
                    tie_broken_by_time=False,
                )
                avoid_assets.update(self._extract_offending_assets(rule_report))
                avoid_assets.update(self._extract_offending_assets(rl_report))
                if attempt + 1 < self.max_retries:
                    continue

                # Exhausted retries: NEVER execute unsafe plans
                return {
                    "status": "SAFE_DEFER_NO_EXECUTABLE_PLAN",
                    "batch_id": baseline.batch_id,
                    "winning_plan": None,
                    "winning_report": None,
                    "rule_plan": rule_plan,
                    "rule_report": rule_report,
                    "rl_plan": rl_plan,
                    "rl_report": rl_report,
                    "decision_reason": (
                        f"Safely deferred batch {baseline.batch_id}: no safe candidate found "
                        f"after {self.max_retries} bounded retries."
                    ),
                    "attempts": attempts_log,
                }

            # Winner found! Persist comparison + permanent block on rejected plan + counterfactual RL experience
            record = self.error_log.record_comparison(
                baseline=baseline,
                rule_plan=rule_plan,
                rule_report=rule_report,
                rl_plan=rl_plan,
                rl_report=rl_report,
                winning_plan=winning_plan,
                rejected_plan=rejected_plan,
                decision_reason=reason,
                rejection_category=rejection_category,
                tie_broken_by_time=tie_broken_by_time,
            )

            # Log Twin counterfactual RL experience explicitly separated from ACTUAL_PRODUCTION
            if rl_plan.rl_state_vec is not None and rl_plan.rl_action_idx is not None:
                self.error_log.record_rl_experience(
                    experience_type="COUNTERFACTUAL_TWIN",
                    batch_id=baseline.batch_id,
                    plan_id=rl_plan.plan_id,
                    state_vec=list(rl_plan.rl_state_vec),
                    action_idx=int(rl_plan.rl_action_idx),
                    reward=round(rl_report.score_breakdown.final_score / 100.0, 4) if rl_report.is_safe else -1.0,
                    outcome={
                        "predicted_score": rl_report.score_breakdown.final_score,
                        "predicted_completion_pct": rl_report.predicted_completion_pct,
                        "predicted_makespan_s": rl_report.predicted_makespan_s,
                        "was_winner": winning_plan.plan_id == rl_plan.plan_id,
                        "is_safe": rl_report.is_safe,
                        "notes": "Twin sandbox counterfactual evaluation",
                    },
                )

            return {
                "status": "WINNER_SELECTED",
                "batch_id": baseline.batch_id,
                "decision_id": record.get("decision_id"),
                "winning_plan": winning_plan,
                "winning_report": winning_report,
                "rejected_plan": rejected_plan,
                "rule_plan": rule_plan,
                "rule_report": rule_report,
                "rl_plan": rl_plan,
                "rl_report": rl_report,
                "decision_reason": reason,
                "tie_broken_by_time": tie_broken_by_time,
                "attempts": attempts_log,
            }

        raise RuntimeError("Unreachable retry loop end")
