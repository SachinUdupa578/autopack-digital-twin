"""Shared Plan / Error History, Permanent Rejected-Plan Blocker & RL Experience Log.

Enforces:
- Permanent blocking of materially equivalent rejected plans (never auto-expires).
- Explicit admin-only unblock with audit trail (unblocked_at, unblocked_by, unblock_reason).
- Extraction of reusable unsafe/impossible asset constraints from failed/rejected candidates.
- Persistent storage of both candidate plans, baseline, scores, decision, and post-production actuals.
- Strict separation of ACTUAL_PRODUCTION vs COUNTERFACTUAL_TWIN RL experience.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from ..assets.registry import CANONICAL_ASSET_IDS
from .plan_contracts import (
    BatchBaselineSnapshot,
    CandidatePlanSpec,
    TwinEvaluationReport,
)


class SharedErrorLogService:
    """Authoritative SQLite-backed shared plan/error history and permanent blocker."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path
        self._mem_blocks: Dict[str, Dict[str, Any]] = {}
        self._mem_decisions: List[Dict[str, Any]] = []
        self._mem_plans: Dict[str, Dict[str, Any]] = {}
        self._mem_rl_exp: List[Dict[str, Any]] = []

    def set_db_path(self, db_path: Optional[str]) -> None:
        self.db_path = db_path

    def _connect(self) -> Optional[sqlite3.Connection]:
        if not self.db_path or not Path(self.db_path).exists():
            return None
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    # ------------------------------------------------------------------ #
    # Permanent Blocks & Reusable Constraints
    # ------------------------------------------------------------------ #

    def get_active_blocked_signatures(self) -> Set[str]:
        conn = self._connect()
        if conn is not None:
            try:
                rows = conn.execute(
                    "SELECT plan_signature FROM plan_blocks WHERE unblocked_at IS NULL"
                ).fetchall()
                return {r["plan_signature"] for r in rows}
            finally:
                conn.close()
        return {sig for sig, blk in self._mem_blocks.items() if blk.get("unblocked_at") is None}

    def is_plan_blocked(self, signature: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        if conn is not None:
            try:
                row = conn.execute(
                    "SELECT * FROM plan_blocks WHERE plan_signature = ? AND unblocked_at IS NULL",
                    (signature,),
                ).fetchone()
                if row:
                    return dict(row)
                return None
            finally:
                conn.close()
        blk = self._mem_blocks.get(signature)
        if blk and blk.get("unblocked_at") is None:
            return dict(blk)
        return None

    def list_blocks(self, include_unblocked: bool = True) -> List[Dict[str, Any]]:
        conn = self._connect()
        if conn is not None:
            try:
                sql = "SELECT * FROM plan_blocks"
                if not include_unblocked:
                    sql += " WHERE unblocked_at IS NULL"
                sql += " ORDER BY blocked_at DESC LIMIT 200"
                rows = conn.execute(sql).fetchall()
                out = []
                for r in rows:
                    d = dict(r)
                    for jf in ("context_json", "constraints_json", "rejected_plan_json", "winning_plan_json"):
                        if d.get(jf):
                            try:
                                d[jf.replace("_json", "")] = json.loads(d[jf])
                            except Exception:
                                pass
                    out.append(d)
                return out
            finally:
                conn.close()
        items = list(self._mem_blocks.values())
        if not include_unblocked:
            items = [b for b in items if b.get("unblocked_at") is None]
        items.sort(key=lambda b: b.get("blocked_at", 0), reverse=True)
        return items

    def admin_unblock_plan(
        self,
        plan_signature: str,
        admin_uid: str,
        admin_role: str,
        reason: str,
    ) -> Dict[str, Any]:
        """Explicit administrator-only maintenance unblock with permanent audit fields."""
        if str(admin_role).lower() != "admin":
            raise PermissionError("Unblocking a permanent plan block requires admin role.")
        if not reason or not reason.strip():
            raise ValueError("An explicit audit reason is required to unblock a plan signature.")

        now_ms = int(time.time() * 1000)
        conn = self._connect()
        if conn is not None:
            try:
                row = conn.execute(
                    "SELECT * FROM plan_blocks WHERE plan_signature = ?",
                    (plan_signature,),
                ).fetchone()
                if not row:
                    raise KeyError(f"Block signature '{plan_signature}' not found.")
                if row["unblocked_at"] is not None:
                    return dict(row)
                conn.execute(
                    """UPDATE plan_blocks
                       SET unblocked_at = ?, unblocked_by = ?, unblock_reason = ?
                       WHERE plan_signature = ?""",
                    (now_ms, admin_uid, reason.strip(), plan_signature),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM plan_blocks WHERE plan_signature = ?",
                    (plan_signature,),
                ).fetchone()
                return dict(updated)
            finally:
                conn.close()

        blk = self._mem_blocks.get(plan_signature)
        if not blk:
            raise KeyError(f"Block signature '{plan_signature}' not found.")
        blk["unblocked_at"] = now_ms
        blk["unblocked_by"] = admin_uid
        blk["unblock_reason"] = reason.strip()
        return dict(blk)

    def extract_reusable_constraints(self, baseline: Optional[BatchBaselineSnapshot] = None) -> List[Dict[str, Any]]:
        """Extract active reusable safety/feasibility constraints from recent blocks."""
        constraints: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for blk in self.list_blocks(include_unblocked=False)[:50]:
            raw_c = blk.get("constraints") or []
            if not raw_c and blk.get("constraints_json"):
                try:
                    raw_c = json.loads(blk["constraints_json"])
                except Exception:
                    raw_c = []
            for c in raw_c:
                aid = c.get("asset_id")
                ctype = c.get("type")
                key = f"{ctype}:{aid}"
                if key in seen:
                    continue
                # Only enforce an asset avoidance constraint if that asset is currently faulted/unhealthy in baseline
                if baseline is not None and aid in baseline.asset_states:
                    ast = baseline.asset_states[aid]
                    still_bad = (
                        ast.get("protected_stopped")
                        or ast.get("motor_unavailable")
                        or ast.get("chute_blocked")
                        or ast.get("jam_active")
                        or ast.get("health_score", 100.0) < 40.0
                    )
                    if not still_bad:
                        continue
                seen.add(key)
                constraints.append(c)
        return constraints

    # ------------------------------------------------------------------ #
    # Candidate Comparison & Decision Recording
    # ------------------------------------------------------------------ #

    def record_comparison(
        self,
        baseline: BatchBaselineSnapshot,
        rule_plan: CandidatePlanSpec,
        rule_report: TwinEvaluationReport,
        rl_plan: CandidatePlanSpec,
        rl_report: TwinEvaluationReport,
        winning_plan: Optional[CandidatePlanSpec],
        rejected_plan: Optional[CandidatePlanSpec],
        decision_reason: str,
        rejection_category: str = "SCORE_REJECTED",
        tie_broken_by_time: bool = False,
    ) -> Dict[str, Any]:
        """Persist both candidate plans, score comparison, decision, and permanent block."""
        now_ms = int(time.time() * 1000)
        decision_id = f"dec-{uuid.uuid4().hex[:12]}"

        def _store_plan_dict(plan: CandidatePlanSpec, report: TwinEvaluationReport, is_winner: bool) -> Dict[str, Any]:
            rej_reason = None if is_winner else (
                "; ".join(report.safety_violations) if report.safety_violations else decision_reason
            )
            return {
                "plan_id": plan.plan_id,
                "batch_id": plan.batch_id,
                "agent_type": plan.agent_type,
                "agent_version": plan.agent_version,
                "baseline_version": plan.baseline_version,
                "plan_signature": plan.plan_signature,
                "plan_json": json.dumps(plan.to_dict()),
                "predicted_makespan_s": report.predicted_makespan_s,
                "health_impact_score": report.score_breakdown.health_preservation_score,
                "performance_score": report.score_breakdown.order_completion_score,
                "final_score": report.score_breakdown.final_score,
                "is_safe": 1 if report.is_safe and report.is_feasible else 0,
                "is_blocked": 1 if plan.blocked_by_history else 0,
                "predicted_completion_pct": report.predicted_completion_pct,
                "predicted_orders_per_s": report.predicted_orders_per_s,
                "score_breakdown_json": json.dumps(report.score_breakdown.to_dict()),
                "safety_violations_json": json.dumps(report.safety_violations),
                "rejection_reason": rej_reason,
                "created_at": now_ms,
            }

        p_rule_row = _store_plan_dict(rule_plan, rule_report, winning_plan is not None and winning_plan.plan_id == rule_plan.plan_id)
        p_rl_row = _store_plan_dict(rl_plan, rl_report, winning_plan is not None and winning_plan.plan_id == rl_plan.plan_id)

        # Build reusable constraints from any unsafe violations
        def _derive_constraints(report: TwinEvaluationReport) -> List[Dict[str, Any]]:
            out = []
            text = " ".join(report.safety_violations)
            for aid in CANONICAL_ASSET_IDS:
                if aid in text:
                    out.append({"type": "AVOID_UNSAFE_ASSET", "asset_id": aid, "reason": text})
            for aid, pred in report.asset_predictions.items():
                if pred.violates_hard_limit:
                    out.append({
                        "type": "AVOID_UNSAFE_ASSET",
                        "asset_id": aid,
                        "reason": pred.limiting_reason or "hard_limit_violation",
                    })
            return out

        blocks_to_write: List[Dict[str, Any]] = []
        if winning_plan is not None and rejected_plan is not None:
            # Never permanently block the winning signature itself if both agents produced identical plans
            if rejected_plan.plan_signature != winning_plan.plan_signature:
                rej_report = rl_report if rejected_plan.plan_id == rl_plan.plan_id else rule_report
                blocks_to_write.append({
                    "plan_signature": rejected_plan.plan_signature,
                    "reason": decision_reason if rejection_category == "SCORE_REJECTED" else (
                        "; ".join(rej_report.safety_violations) or decision_reason
                    ),
                    "original_plan_id": rejected_plan.plan_id,
                    "winning_plan_id": winning_plan.plan_id,
                    "batch_id": baseline.batch_id,
                    "rejection_category": rejection_category,
                    "context_json": json.dumps({
                        "unavailable_lines": baseline.unavailable_lines,
                        "baseline_version": baseline.baseline_version,
                    }),
                    "constraints_json": json.dumps(_derive_constraints(rej_report)),
                    "rejected_plan_json": json.dumps(rejected_plan.to_dict()),
                    "winning_plan_json": json.dumps(winning_plan.to_dict()),
                    "blocked_at": now_ms,
                })
        else:
            # Both unsafe -> block both failed signatures so next retry must produce different plans
            for cand, rep in ((rule_plan, rule_report), (rl_plan, rl_report)):
                if cand.plan_signature:
                    blocks_to_write.append({
                        "plan_signature": cand.plan_signature,
                        "reason": "; ".join(rep.safety_violations) or decision_reason,
                        "original_plan_id": cand.plan_id,
                        "winning_plan_id": None,
                        "batch_id": baseline.batch_id,
                        "rejection_category": "HARD_SAFETY_VIOLATION" if not rep.is_safe else "INFEASIBLE",
                        "context_json": json.dumps({"unavailable_lines": baseline.unavailable_lines}),
                        "constraints_json": json.dumps(_derive_constraints(rep)),
                        "rejected_plan_json": json.dumps(cand.to_dict()),
                        "winning_plan_json": None,
                        "blocked_at": now_ms,
                    })

        decision_row = {
            "decision_id": decision_id,
            "batch_id": baseline.batch_id,
            "winning_plan_id": winning_plan.plan_id if winning_plan else "NONE_SAFE",
            "rejected_plan_id": rejected_plan.plan_id if rejected_plan else None,
            "winning_agent": winning_plan.agent_type if winning_plan else "NONE_SAFE",
            "rule_plan_id": rule_plan.plan_id,
            "rl_plan_id": rl_plan.plan_id,
            "rule_plan_score": rule_report.score_breakdown.final_score,
            "rl_plan_score": rl_report.score_breakdown.final_score,
            "winning_signature": winning_plan.plan_signature if winning_plan else None,
            "rejected_signature": rejected_plan.plan_signature if rejected_plan else None,
            "reason": decision_reason,
            "tie_broken_by_time": 1 if tie_broken_by_time else 0,
            "decided_at": now_ms,
            "baseline_json": json.dumps(baseline.to_dict()),
        }

        conn = self._connect()
        if conn is not None:
            try:
                # Ensure parent order_batches row exists if called standalone
                conn.execute(
                    """INSERT OR IGNORE INTO order_batches
                       (id, window_start_ms, window_end_ms, total_orders, total_balls, status, created_at)
                       VALUES (?, ?, ?, ?, ?, 'PLANNING', ?)""",
                    (
                        baseline.batch_id,
                        baseline.window_start_ms,
                        baseline.window_end_ms,
                        len(baseline.orders),
                        sum(o.total_balls for o in baseline.orders),
                        now_ms,
                    ),
                )
                for pr in (p_rule_row, p_rl_row):
                    conn.execute(
                        """INSERT OR REPLACE INTO candidate_plans (
                            plan_id, batch_id, agent_type, plan_signature, plan_json,
                            predicted_makespan_s, health_impact_score, performance_score, final_score,
                            is_safe, is_blocked, created_at,
                            agent_version, baseline_version, predicted_completion_pct,
                            predicted_orders_per_s, score_breakdown_json, safety_violations_json, rejection_reason
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            pr["plan_id"], pr["batch_id"], pr["agent_type"], pr["plan_signature"], pr["plan_json"],
                            pr["predicted_makespan_s"], pr["health_impact_score"], pr["performance_score"], pr["final_score"],
                            pr["is_safe"], pr["is_blocked"], pr["created_at"],
                            pr["agent_version"], pr["baseline_version"], pr["predicted_completion_pct"],
                            pr["predicted_orders_per_s"], pr["score_breakdown_json"], pr["safety_violations_json"], pr["rejection_reason"],
                        ),
                    )
                for blk in blocks_to_write:
                    conn.execute(
                        """INSERT OR IGNORE INTO plan_blocks (
                            plan_signature, reason, original_plan_id, blocked_at,
                            batch_id, winning_plan_id, rejection_category,
                            context_json, constraints_json, rejected_plan_json, winning_plan_json
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            blk["plan_signature"], blk["reason"], blk["original_plan_id"], blk["blocked_at"],
                            blk["batch_id"], blk["winning_plan_id"], blk["rejection_category"],
                            blk["context_json"], blk["constraints_json"], blk["rejected_plan_json"], blk["winning_plan_json"],
                        ),
                    )
                if winning_plan is not None:
                    conn.execute(
                        """INSERT INTO plan_decisions (
                            decision_id, batch_id, winning_plan_id, winning_agent,
                            rule_plan_score, rl_plan_score, reason, decided_at,
                            rejected_plan_id, rule_plan_id, rl_plan_id,
                            winning_signature, rejected_signature, baseline_json, tie_broken_by_time
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            decision_row["decision_id"], decision_row["batch_id"], decision_row["winning_plan_id"],
                            decision_row["winning_agent"], decision_row["rule_plan_score"], decision_row["rl_plan_score"],
                            decision_row["reason"], decision_row["decided_at"],
                            decision_row["rejected_plan_id"], decision_row["rule_plan_id"], decision_row["rl_plan_id"],
                            decision_row["winning_signature"], decision_row["rejected_signature"],
                            decision_row["baseline_json"], decision_row["tie_broken_by_time"],
                        ),
                    )
                    conn.execute(
                        "UPDATE order_batches SET winning_plan_id = ?, planning_status = 'SELECTED' WHERE id = ?",
                        (winning_plan.plan_id, baseline.batch_id),
                    )
                conn.commit()
            finally:
                conn.close()
        else:
            self._mem_plans[p_rule_row["plan_id"]] = p_rule_row
            self._mem_plans[p_rl_row["plan_id"]] = p_rl_row
            for blk in blocks_to_write:
                self._mem_blocks.setdefault(blk["plan_signature"], {**blk, "unblocked_at": None, "unblocked_by": None})
            self._mem_decisions.append(decision_row)

        return decision_row

    def append_actual_outcome(
        self,
        batch_id: str,
        actual_makespan_s: float,
        actual_completion_pct: float,
        actual_orders_per_s: float,
        actual_health_delta: float,
        details: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Append actual Production outcome after batch completes & compute prediction errors."""
        now_ms = int(time.time() * 1000)
        conn = self._connect()
        if conn is not None:
            try:
                dec = conn.execute(
                    "SELECT * FROM plan_decisions WHERE batch_id = ? ORDER BY decided_at DESC LIMIT 1",
                    (batch_id,),
                ).fetchone()
                if not dec:
                    return None
                win_plan = conn.execute(
                    "SELECT * FROM candidate_plans WHERE plan_id = ?",
                    (dec["winning_plan_id"],),
                ).fetchone()
                pred_makespan = win_plan["predicted_makespan_s"] if win_plan else actual_makespan_s
                pred_comp = win_plan["predicted_completion_pct"] if win_plan else actual_completion_pct
                pred_err = {
                    "makespan_error_s": round(actual_makespan_s - pred_makespan, 3),
                    "completion_pct_error": round(actual_completion_pct - pred_comp, 2),
                    "details": details or {},
                }
                conn.execute(
                    """UPDATE plan_decisions
                       SET actual_recorded_at = ?, actual_makespan_s = ?, actual_completion_pct = ?,
                           actual_orders_per_s = ?, actual_health_delta = ?, prediction_error_json = ?
                       WHERE decision_id = ?""",
                    (
                        now_ms,
                        round(actual_makespan_s, 3),
                        round(actual_completion_pct, 2),
                        round(actual_orders_per_s, 4),
                        round(actual_health_delta, 4),
                        json.dumps(pred_err),
                        dec["decision_id"],
                    ),
                )
                conn.execute(
                    "UPDATE order_batches SET status = 'COMPLETED', planning_status = 'COMPLETED' WHERE id = ?",
                    (batch_id,),
                )
                conn.commit()
                return {"batch_id": batch_id, "decision_id": dec["decision_id"], **pred_err}
            finally:
                conn.close()

        for dec in reversed(self._mem_decisions):
            if dec["batch_id"] == batch_id:
                win = self._mem_plans.get(dec["winning_plan_id"], {})
                pred_makespan = win.get("predicted_makespan_s", actual_makespan_s)
                pred_err = {"makespan_error_s": round(actual_makespan_s - pred_makespan, 3), "details": details or {}}
                dec["actual_recorded_at"] = now_ms
                dec["actual_makespan_s"] = round(actual_makespan_s, 3)
                dec["actual_completion_pct"] = round(actual_completion_pct, 2)
                dec["actual_orders_per_s"] = round(actual_orders_per_s, 4)
                dec["actual_health_delta"] = round(actual_health_delta, 4)
                dec["prediction_error_json"] = json.dumps(pred_err)
                return {"batch_id": batch_id, "decision_id": dec["decision_id"], **pred_err}
        return None

    def list_decision_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._connect()
        if conn is not None:
            try:
                rows = conn.execute(
                    "SELECT * FROM plan_decisions ORDER BY decided_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
                out = []
                for r in rows:
                    d = dict(r)
                    rule_p = conn.execute(
                        "SELECT * FROM candidate_plans WHERE plan_id = ?", (d.get("rule_plan_id"),)
                    ).fetchone()
                    rl_p = conn.execute(
                        "SELECT * FROM candidate_plans WHERE plan_id = ?", (d.get("rl_plan_id"),)
                    ).fetchone()
                    d["rule_plan"] = _hydrate_plan_row(rule_p) if rule_p else None
                    d["rl_plan"] = _hydrate_plan_row(rl_p) if rl_p else None
                    if d.get("prediction_error_json"):
                        try:
                            d["prediction_error"] = json.loads(d["prediction_error_json"])
                        except Exception:
                            pass
                    out.append(d)
                return out
            finally:
                conn.close()
        return list(reversed(self._mem_decisions[-limit:]))

    # ------------------------------------------------------------------ #
    # RL Experience Log (ACTUAL_PRODUCTION vs COUNTERFACTUAL_TWIN)
    # ------------------------------------------------------------------ #

    def record_rl_experience(
        self,
        experience_type: str,
        batch_id: str,
        plan_id: str,
        state_vec: List[float],
        action_idx: int,
        reward: float,
        outcome: Dict[str, Any],
    ) -> str:
        if experience_type not in ("ACTUAL_PRODUCTION", "COUNTERFACTUAL_TWIN"):
            raise ValueError(f"Invalid experience_type '{experience_type}'")
        exp_id = f"rlexp-{uuid.uuid4().hex[:12]}"
        now_ms = int(time.time() * 1000)

        conn = self._connect()
        if conn is not None:
            try:
                conn.execute(
                    """INSERT INTO rl_experience_log
                       (exp_id, experience_type, batch_id, plan_id, state_vec_json, action_idx, reward, outcome_json, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        exp_id,
                        experience_type,
                        batch_id,
                        plan_id,
                        json.dumps(state_vec),
                        int(action_idx),
                        float(reward),
                        json.dumps(outcome),
                        now_ms,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        else:
            self._mem_rl_exp.append({
                "exp_id": exp_id,
                "experience_type": experience_type,
                "batch_id": batch_id,
                "plan_id": plan_id,
                "state_vec": state_vec,
                "action_idx": int(action_idx),
                "reward": float(reward),
                "outcome": outcome,
                "created_at": now_ms,
            })
        return exp_id

    def list_rl_experience(
        self,
        experience_type: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        conn = self._connect()
        if conn is not None:
            try:
                if experience_type:
                    rows = conn.execute(
                        "SELECT * FROM rl_experience_log WHERE experience_type = ? ORDER BY created_at DESC LIMIT ?",
                        (experience_type, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM rl_experience_log ORDER BY created_at DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                out = []
                for r in rows:
                    d = dict(r)
                    d["state_vec"] = json.loads(d.pop("state_vec_json", "[]"))
                    d["outcome"] = json.loads(d.pop("outcome_json", "{}"))
                    out.append(d)
                return out
            finally:
                conn.close()
        items = list(self._mem_rl_exp)
        if experience_type:
            items = [e for e in items if e["experience_type"] == experience_type]
        return list(reversed(items[-limit:]))


def _hydrate_plan_row(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    for jf in ("plan_json", "score_breakdown_json", "safety_violations_json"):
        if d.get(jf):
            try:
                d[jf.replace("_json", "")] = json.loads(d[jf])
            except Exception:
                pass
    return d


_error_log_service: Optional[SharedErrorLogService] = None


def get_error_log_service() -> SharedErrorLogService:
    global _error_log_service
    if _error_log_service is None:
        try:
            from ..config.settings import get_settings
            db_path = get_settings().db_path
        except Exception:
            db_path = None
        _error_log_service = SharedErrorLogService(db_path=db_path)
    return _error_log_service
