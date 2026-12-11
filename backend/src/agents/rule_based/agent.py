"""Rule-Based Production Agent (Section 18.4).

Deterministic, explainable, versioned weighted scoring.
Logs: candidate batch, eligible lines, observations, scores, action, rejections, explanation, policy version.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from backend.src.agents.error_log import SharedErrorLogService
    from backend.src.agents.plan_contracts import BatchBaselineSnapshot, CandidatePlanSpec

AGENT_VERSION = "rule-based-v0.2.0"


class AgentAction(str, Enum):
    LINE_1 = "LINE_1"
    LINE_2 = "LINE_2"
    LINE_3 = "LINE_3"
    DEFER = "DEFER"


@dataclass
class LineObservation:
    line: int
    eligible: bool
    conveyor_state: str     # "running" | "stopped" | "fault"
    motor_temp_mdeg: int    # milli-°C
    motor_temp_fresh: bool
    motor_temp_confidence: float
    hopper_level: int       # ball count
    hopper_level_fresh: bool
    hopper_level_confidence: float
    derating: bool
    queue_length: int


@dataclass
class AgentObservation:
    order_id: str
    product: str
    candidate_batch: int
    reservation_count: int
    deadline_remaining_us: int
    is_rush: bool
    line_observations: dict[int, LineObservation]
    eligibility_mask: dict[int, bool]
    observation_tick_us: int


@dataclass
class AgentDecision:
    agent_id: str = AGENT_VERSION
    action: AgentAction = AgentAction.DEFER
    selected_line: Optional[int] = None
    scores: dict[int, float] = field(default_factory=dict)
    score_breakdown: dict[int, dict] = field(default_factory=dict)
    rejection_reasons: dict[int, str] = field(default_factory=dict)
    explanation: str = ""
    defer_reason: Optional[str] = None
    observation_tick_us: int = 0
    decision_tick_us: int = 0
    policy_version: str = AGENT_VERSION


class RuleBasedAgent:
    W_TEMP_HEADROOM = 0.35
    W_QUEUE_LENGTH = 0.30
    W_HOPPER_LEVEL = 0.25
    W_DEADLINE = 0.10

    TEMP_TRIP_MDEG = 95_000
    TEMP_DERATE_MDEG = 80_000
    MAX_CONSECUTIVE_DEFERS = 10

    def __init__(self) -> None:
        self._consecutive_defers = 0

    def decide(
        self,
        obs: AgentObservation,
        tick_us: int,
    ) -> AgentDecision:
        decision = AgentDecision(
            observation_tick_us=obs.observation_tick_us,
            decision_tick_us=tick_us,
        )

        eligible_lines = []
        for line in [1, 2, 3]:
            if not obs.eligibility_mask.get(line, False):
                decision.rejection_reasons[line] = "ineligible_mask"
                continue

            line_obs = obs.line_observations.get(line)
            if line_obs is None:
                decision.rejection_reasons[line] = "no_observation"
                continue

            if line_obs.conveyor_state == "fault":
                decision.rejection_reasons[line] = "conveyor_fault"
                continue

            if not line_obs.motor_temp_fresh or line_obs.motor_temp_confidence < 0.5:
                decision.rejection_reasons[line] = "stale_motor_temp"
                continue

            if not line_obs.hopper_level_fresh or line_obs.hopper_level_confidence < 0.5:
                decision.rejection_reasons[line] = "stale_hopper_level"
                continue

            if line_obs.hopper_level < obs.candidate_batch:
                decision.rejection_reasons[line] = f"insufficient_hopper_level_{line_obs.hopper_level}<{obs.candidate_batch}"
                continue

            eligible_lines.append(line)
            score, breakdown = self._score_line(line_obs, obs)
            decision.scores[line] = score
            decision.score_breakdown[line] = breakdown

        if not eligible_lines:
            self._consecutive_defers += 1
            decision.action = AgentAction.DEFER
            decision.defer_reason = f"No eligible lines: {decision.rejection_reasons}"
            decision.explanation = f"DEFER: {decision.defer_reason}"
            return decision

        best_line = max(
            eligible_lines,
            key=lambda l: (decision.scores.get(l, 0), -l)
        )

        self._consecutive_defers = 0
        line_to_action = {1: AgentAction.LINE_1, 2: AgentAction.LINE_2, 3: AgentAction.LINE_3}
        decision.action = line_to_action[best_line]
        decision.selected_line = best_line
        decision.explanation = f"Selected Line {best_line} (score={decision.scores[best_line]:.3f})"
        return decision

    def _score_line(
        self,
        line_obs: LineObservation,
        global_obs: AgentObservation,
    ) -> tuple[float, dict]:
        temp_headroom_raw = max(0, self.TEMP_TRIP_MDEG - line_obs.motor_temp_mdeg)
        temp_score = min(1.0, temp_headroom_raw / 75_000)
        if line_obs.derating:
            temp_score *= 0.5

        queue_score = (
            1.0
            if line_obs.queue_length == 0
            else max(0.0, 0.20 - 0.10 * (line_obs.queue_length - 1))
        )
        hopper_score = min(1.0, line_obs.hopper_level / 294.0)
        urgency = 1.0 - min(1.0, global_obs.deadline_remaining_us / 3_600_000_000)

        total = (
            self.W_TEMP_HEADROOM * temp_score
            + self.W_QUEUE_LENGTH * queue_score
            + self.W_HOPPER_LEVEL * hopper_score
            + self.W_DEADLINE * urgency
        )
        return total, {
            "temp": temp_score,
            "queue": queue_score,
            "hopper": hopper_score,
            "urgency": urgency,
            "total": total
        }

    # ── Part 4: Full Batch Planning on Immutable Baseline Snapshot ─────────

    def plan_batch(
        self,
        baseline: "BatchBaselineSnapshot",
        error_log: Optional["SharedErrorLogService"] = None,
        attempt_idx: int = 0,
        extra_avoid_assets: Optional[Set[str]] = None,
    ) -> "CandidatePlanSpec":
        """Produce a complete deterministic CandidatePlanSpec for a frozen batch.

        Never submits a permanently blocked canonical signature when an unblocked
        alternative allocation/speed schedule exists. Preserves all active
        commitments and hard equipment constraints from ``baseline``.
        """
        from backend.src.agents.plan_builder import (
            assemble_candidate_plan,
            get_feed_availability_matrix,
        )

        blocked_sigs: Set[str] = set(baseline.blocked_signatures or [])
        if error_log is not None:
            blocked_sigs.update(error_log.get_active_blocked_signatures())

        avoid: Set[str] = set(extra_avoid_assets or set())
        for c in baseline.blocked_constraints or []:
            ctype = c.get("type") or c.get("constraint_type")
            if ctype in ("avoid_asset", "avoid_overstressed_asset", "AVOID_UNSAFE_ASSET") and c.get("asset_id"):
                if attempt_idx > 0:
                    avoid.add(str(c["asset_id"]))

        avail_matrix = get_feed_availability_matrix(baseline, avoid_assets=avoid)

        # Prioritise rush / tighter-deadline orders deterministically when allocating stock
        prioritized_orders = sorted(
            baseline.orders,
            key=lambda o: (
                0 if o.order_type == "rush" else 1,
                o.deadline_us if o.deadline_us > 0 else 10**18,
                o.created_at_us,
                o.order_id,
            ),
        )

        base_line_speeds = {
            1: float(baseline.conveyor_speeds_mm_s.get(1, 50.0)),
            2: float(baseline.conveyor_speeds_mm_s.get(2, 50.0)),
            3: float(baseline.conveyor_speeds_mm_s.get(3, 50.0)),
        }
        base_main_speed = float(baseline.conveyor_speeds_mm_s.get("main", 60.0))
        base_dispense = float(baseline.dispense_rate_balls_per_s or 1.0)

        # Deterministic candidate strategies searched in priority order
        speed_factors = [1.0, 0.85, 0.72] if attempt_idx == 0 else [0.85, 0.72, 1.0]
        rank_shifts = [0, 1, 2]
        if attempt_idx > 0:
            shift_start = attempt_idx % 3
            rank_shifts = [(shift_start + i) % 3 for i in range(3)]

        best_fallback: Optional["CandidatePlanSpec"] = None

        for s_factor in speed_factors:
            for r_shift in rank_shifts:
                stock_rem = dict(baseline.available_hopper_stock)
                line_ball_load: Dict[int, int] = {
                    ln: int(baseline.active_commitments.get("line_queues", {}).get(ln, 0)) * 8
                    for ln in (1, 2, 3)
                }
                line_order_count: Dict[int, int] = {
                    ln: int(baseline.active_commitments.get("line_queues", {}).get(ln, 0))
                    for ln in (1, 2, 3)
                }
                order_choices: Dict[str, List[Tuple[int, str, int]]] = {}
                rationales: List[str] = []

                for ord_spec in prioritized_orders:
                    choices: List[Tuple[int, str, int]] = []
                    lines_in_order: Set[int] = set()

                    # Allocate higher-quantity SKUs first so fewer lines are needed per order
                    sku_items = sorted(
                        [(sku, int(qty)) for sku, qty in ord_spec.items.items() if int(qty) > 0],
                        key=lambda kv: (-kv[1], kv[0]),
                    )

                    for sku, qty in sku_items:
                        scored_lines: List[Tuple[float, int]] = []
                        for ln in (1, 2, 3):
                            ok, _, _reason = avail_matrix[(ln, sku)]
                            hid = f"hopper-L{ln}-{sku}"
                            rem = int(stock_rem.get(hid, 0))
                            if not ok or rem < qty:
                                continue

                            fid = f"L{ln}_{sku}_FEED"
                            cid = f"L{ln}_PRODUCT_CONVEYOR"
                            f_st = baseline.asset_states.get(fid, {})
                            c_st = baseline.asset_states.get(cid, {})

                            f_health = float(f_st.get("health_score", 100.0)) / 100.0
                            c_health = float(c_st.get("health_score", 100.0)) / 100.0
                            temp_c = max(
                                float(f_st.get("temperature_c", 26.0)),
                                float(c_st.get("temperature_c", 26.0)),
                            )
                            temp_headroom = max(0.0, min(1.0, (80.0 - temp_c) / 55.0))
                            vib = float(c_st.get("vibration_mms", c_st.get("vibration_mm_s", 0.5)))
                            vib_score = max(0.0, 1.0 - vib / 10.0)
                            stock_score = min(1.0, rem / 294.0)
                            order_penalty = 0.52 * max(0, line_order_count[ln] - (1 if ln in lines_in_order else 0))
                            prior_load = max(0, line_ball_load[ln] - (sum(q for l2, _, q in choices if l2 == ln)))
                            load_penalty = min(0.55, prior_load / 100.0) + order_penalty
                            consolidate_bonus = 0.28 if ln in lines_in_order else 0.0
                            tie_bias = -0.001 * ((ln - 1 + r_shift) % 3)

                            score = (
                                0.34 * min(f_health, c_health)
                                + 0.24 * temp_headroom
                                + 0.14 * vib_score
                                + 0.16 * stock_score
                                + consolidate_bonus
                                - load_penalty
                                + tie_bias
                            )
                            scored_lines.append((score, ln))

                        if scored_lines:
                            scored_lines.sort(key=lambda t: (-t[0], (t[1] - 1 + r_shift) % 3))
                            chosen_ln = scored_lines[0][1]
                            choices.append((chosen_ln, sku, qty))
                            stock_rem[f"hopper-L{chosen_ln}-{sku}"] -= qty
                            line_ball_load[chosen_ln] += qty
                            if chosen_ln not in lines_in_order:
                                line_order_count[chosen_ln] += 1
                            lines_in_order.add(chosen_ln)
                        else:
                            # Fallback if no single hopper covers qty: split across eligible lines
                            remaining_needed = qty
                            split_candidates: List[Tuple[float, int, int]] = []
                            for ln in (1, 2, 3):
                                ok, _, _ = avail_matrix[(ln, sku)]
                                rem = int(stock_rem.get(f"hopper-L{ln}-{sku}", 0))
                                if ok and rem > 0:
                                    f_h = float(baseline.asset_states.get(f"L{ln}_{sku}_FEED", {}).get("health_score", 100.0))
                                    split_candidates.append((f_h, ln, rem))
                            split_candidates.sort(key=lambda t: (-t[0], t[1]))
                            for _fh, ln, rem in split_candidates:
                                if remaining_needed <= 0:
                                    break
                                take = min(remaining_needed, rem)
                                choices.append((ln, sku, take))
                                stock_rem[f"hopper-L{ln}-{sku}"] -= take
                                line_ball_load[ln] += take
                                if ln not in lines_in_order:
                                    line_order_count[ln] += 1
                                lines_in_order.add(ln)
                                remaining_needed -= take

                    order_choices[ord_spec.order_id] = choices
                    rationales.append(f"{ord_spec.order_id}->L{sorted(lines_in_order)}")

                # Protect warm lines via deterministic thermal derating when s_factor == 1.0
                line_speeds: Dict[int, float] = {}
                derated_lines: List[int] = []
                for ln in (1, 2, 3):
                    c_st = baseline.asset_states.get(f"L{ln}_PRODUCT_CONVEYOR", {})
                    temp_c = float(c_st.get("temperature_c", 26.0))
                    health = float(c_st.get("health_score", 100.0))
                    thermal_mult = 0.80 if (temp_c >= 48.0 or health < 78.0) else 1.0
                    if thermal_mult < 1.0:
                        derated_lines.append(ln)
                    line_speeds[ln] = round(max(25.0, base_line_speeds[ln] * s_factor * thermal_mult), 2)

                disp_rate = round(max(0.5, base_dispense * min(1.0, s_factor + 0.05)), 3)
                main_spd = round(max(30.0, base_main_speed * s_factor), 2)

                reasoning = (
                    f"Rule-Based heuristic (speed={s_factor:.2f}x, shift={r_shift}"
                    + (f", thermal_derate=L{derated_lines}" if derated_lines else "")
                    + f"): {', '.join(rationales[:4])}"
                    + (" ..." if len(rationales) > 4 else "")
                )
                plan = assemble_candidate_plan(
                    baseline=baseline,
                    agent_type="Rule-Based Agent",
                    agent_version=AGENT_VERSION,
                    order_feed_choices=order_choices,
                    dispense_rate_balls_per_s=disp_rate,
                    line_speeds_mm_s=line_speeds,
                    main_speed_mm_s=main_spd,
                    reasoning=reasoning,
                    avoid_assets=avoid,
                )
                if best_fallback is None:
                    best_fallback = plan
                if plan.plan_signature not in blocked_sigs and plan.safety_valid:
                    return plan
                if plan.plan_signature not in blocked_sigs and not best_fallback.safety_valid:
                    best_fallback = plan

        assert best_fallback is not None
        return best_fallback
