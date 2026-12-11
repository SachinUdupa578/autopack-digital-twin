"""Alarm & Automatic Protection Service.

Authoritative thresholds & severities (Part 3 §H + SPEC §27):
- HOPPER_LOW:         WARNING  (< 20%, clears >= 22%)  — visual only
- HOPPER_CRITICAL:    CRITICAL (< 10%, clears >= 12%)  — 1 continuous 5-second beep
- CONVEYOR_FAULT:     CRITICAL (jam / unexpected stop)  — 1 continuous 5-second beep
- DISPENSER_FAULT:    ERROR    (chute block / misfeed)  — visual only
- SENSOR_TIMEOUT:     WARNING  (> 5s stale or dropout)  — visual only
- SCHEDULE_OVERRUN:   WARNING  (> 10% deadline overrun) — visual only
- MOTOR_HIGH_TEMP:    ERROR    (>= error temp band)     — visual only
- MOTOR_OVERHEAT:     CRITICAL (>= critical temp band)  — 1 continuous 5-second beep
- HIGH_VIBRATION:     WARNING  (>= warning vib band)    — visual only
- CRITICAL_VIBRATION: CRITICAL (>= critical vib band)   — 1 continuous 5-second beep
- MOTOR_OVERCURRENT:  ERROR    (>= error curr band)     — visual only
- CRITICAL_OVERCURRENT: CRITICAL (>= critical curr)     — 1 continuous 5-second beep
- ASSET_PROTECTED_STOP: CRITICAL (automatic protection) — 1 continuous 5-second beep

Only CRITICAL alarms require audio (ONE continuous 5-second beep).
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..assets.registry import resolve_asset_id
from ..config.physical_baseline import get_physical_baseline
from ..simulation.health.degradation import get_health_calibration


class AlarmType(str, Enum):
    HOPPER_LOW = "HOPPER_LOW"
    HOPPER_CRITICAL = "HOPPER_CRITICAL"
    CONVEYOR_FAULT = "CONVEYOR_FAULT"
    DISPENSER_FAULT = "DISPENSER_FAULT"
    SENSOR_TIMEOUT = "SENSOR_TIMEOUT"
    SCHEDULE_OVERRUN = "SCHEDULE_OVERRUN"
    MOTOR_HIGH_TEMP = "MOTOR_HIGH_TEMP"
    MOTOR_OVERHEAT = "MOTOR_OVERHEAT"
    HIGH_VIBRATION = "HIGH_VIBRATION"
    CRITICAL_VIBRATION = "CRITICAL_VIBRATION"
    MOTOR_OVERCURRENT = "MOTOR_OVERCURRENT"
    CRITICAL_OVERCURRENT = "CRITICAL_OVERCURRENT"
    ASSET_PROTECTED_STOP = "ASSET_PROTECTED_STOP"


class AlarmSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


ALARM_META: Dict[AlarmType, Dict[str, Any]] = {
    AlarmType.HOPPER_LOW: {"severity": AlarmSeverity.WARNING, "beeps": 0, "beep_duration_s": 0.0},
    AlarmType.HOPPER_CRITICAL: {"severity": AlarmSeverity.CRITICAL, "beeps": 1, "beep_duration_s": 5.0},
    AlarmType.CONVEYOR_FAULT: {"severity": AlarmSeverity.CRITICAL, "beeps": 1, "beep_duration_s": 5.0},
    AlarmType.DISPENSER_FAULT: {"severity": AlarmSeverity.ERROR, "beeps": 0, "beep_duration_s": 0.0},
    AlarmType.SENSOR_TIMEOUT: {"severity": AlarmSeverity.WARNING, "beeps": 0, "beep_duration_s": 0.0},
    AlarmType.SCHEDULE_OVERRUN: {"severity": AlarmSeverity.WARNING, "beeps": 0, "beep_duration_s": 0.0},
    AlarmType.MOTOR_HIGH_TEMP: {"severity": AlarmSeverity.ERROR, "beeps": 0, "beep_duration_s": 0.0},
    AlarmType.MOTOR_OVERHEAT: {"severity": AlarmSeverity.CRITICAL, "beeps": 1, "beep_duration_s": 5.0},
    AlarmType.HIGH_VIBRATION: {"severity": AlarmSeverity.WARNING, "beeps": 0, "beep_duration_s": 0.0},
    AlarmType.CRITICAL_VIBRATION: {"severity": AlarmSeverity.CRITICAL, "beeps": 1, "beep_duration_s": 5.0},
    AlarmType.MOTOR_OVERCURRENT: {"severity": AlarmSeverity.ERROR, "beeps": 0, "beep_duration_s": 0.0},
    AlarmType.CRITICAL_OVERCURRENT: {"severity": AlarmSeverity.CRITICAL, "beeps": 1, "beep_duration_s": 5.0},
    AlarmType.ASSET_PROTECTED_STOP: {"severity": AlarmSeverity.CRITICAL, "beeps": 1, "beep_duration_s": 5.0},
}

HOPPER_LOW_PCT = 0.20      # < 20%
HOPPER_LOW_CLEAR_PCT = 0.22
HOPPER_CRIT_PCT = 0.10     # < 10% (Part 3 §H & SPEC §27)
HOPPER_CRIT_CLEAR_PCT = 0.12
SENSOR_TIMEOUT_S = 5.0
SCHEDULE_OVERRUN_RATIO = 1.10  # > 10% overrun


class Alarm:
    def __init__(
        self,
        alarm_type: AlarmType,
        entity_id: str,
        message: str,
        alarm_id: Optional[str] = None,
        diagnosis: Optional[str] = None,
        action_taken: Optional[str] = None,
    ):
        self.alarm_id = alarm_id or str(uuid.uuid4())
        self.alarm_type = alarm_type
        meta = ALARM_META[alarm_type]
        self.severity: AlarmSeverity = meta["severity"]
        self.beeps: int = meta["beeps"]
        self.beep_duration_s: float = meta["beep_duration_s"]
        self.beep_audio_required: bool = (self.severity == AlarmSeverity.CRITICAL)
        self.entity_id = resolve_asset_id(entity_id) or entity_id
        self.message = message
        self.diagnosis = diagnosis
        self.action_taken = action_taken
        self.raised_at = time.time()
        self.acknowledged_at: Optional[float] = None
        self.cleared_at: Optional[float] = None
        self.state: str = "ACTIVE"  # ACTIVE | ACKNOWLEDGED | CLEARED

    def to_dict(self) -> dict:
        return {
            "alarm_id": self.alarm_id,
            "alarm_type": self.alarm_type.value,
            "severity": self.severity.value,
            "beeps": self.beeps,
            "beep_duration_s": self.beep_duration_s,
            "beep_audio_required": self.beep_audio_required,
            "entity_id": self.entity_id,
            "asset_id": self.entity_id,
            "message": self.message,
            "diagnosis": self.diagnosis,
            "action_taken": self.action_taken,
            "raised_at": self.raised_at,
            "acknowledged_at": self.acknowledged_at,
            "cleared_at": self.cleared_at,
            "state": self.state,
        }


class AlarmService:
    """Alarm evaluator, dedupe/hysteresis registry, and SQLite durability."""

    def __init__(self, db_path: Optional[str] = None):
        self._alarms: Dict[str, Alarm] = {}
        self._dedup: Dict[str, str] = {}
        self._db_path: Optional[str] = db_path
        self._persisted_protection_ids: set[str] = set()

    def set_db_path(self, db_path: Optional[str]) -> None:
        self._db_path = db_path

    # ------------------------------------------------------------------ #
    # Condition Evaluators
    # ------------------------------------------------------------------ #

    def check_conditions(self, orchestrator: Any, ingestion_service: Optional[Any] = None) -> None:
        """Evaluate all alarm conditions against orchestrator & virtual sensor observations."""
        if orchestrator is not None and getattr(orchestrator, "db_path", None) and not self._db_path:
            self._db_path = orchestrator.db_path

        try:
            self._check_hopper_levels(orchestrator)
        except Exception:
            pass
        try:
            self._check_asset_health_and_faults(orchestrator)
        except Exception:
            pass
        try:
            self._check_schedule_overruns(orchestrator)
        except Exception:
            pass
        if ingestion_service is not None:
            try:
                self._check_sensor_timeouts(ingestion_service)
            except Exception:
                pass

    def _check_hopper_levels(self, orchestrator: Any) -> None:
        ledger = orchestrator.ledger
        capacity = get_physical_baseline().hopper_capacity or 294
        for line in (1, 2, 3):
            for pos in (1, 2, 3, 4):
                hid = f"hopper-L{line}-P{pos}"
                asset_id = f"L{line}_P{pos}_FEED"
                avail = len(ledger.available_in_hopper(hid))
                pct = avail / max(1, capacity)

                dk_crit = f"HOPPER_CRITICAL:{asset_id}"
                dk_low = f"HOPPER_LOW:{asset_id}"

                if pct < HOPPER_CRIT_PCT:
                    if dk_crit not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.HOPPER_CRITICAL,
                                asset_id,
                                f"{asset_id} hopper critically low: {avail}/{capacity} balls ({pct*100:.1f}% < 10%)",
                            ),
                            dk_crit,
                        )
                elif pct >= HOPPER_CRIT_CLEAR_PCT and dk_crit in self._dedup:
                    self._auto_clear_key(dk_crit)

                if HOPPER_CRIT_PCT <= pct < HOPPER_LOW_PCT:
                    if dk_low not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.HOPPER_LOW,
                                asset_id,
                                f"{asset_id} hopper low: {avail}/{capacity} balls ({pct*100:.1f}% < 20%)",
                            ),
                            dk_low,
                        )
                elif pct >= HOPPER_LOW_CLEAR_PCT and dk_low in self._dedup:
                    self._auto_clear_key(dk_low)

    def _check_asset_health_and_faults(self, orchestrator: Any) -> None:
        cal = get_health_calibration()
        asset_states = getattr(orchestrator, "asset_states", {})

        for aid, gt in asset_states.items():
            ac = cal.asset_classes.get(gt.asset_type)
            if not ac:
                continue

            # 1. Thermal checks with hysteresis
            t_thr = ac.thresholds.get("temperature_c")
            if t_thr:
                dk_over = f"MOTOR_OVERHEAT:{aid}"
                dk_high = f"MOTOR_HIGH_TEMP:{aid}"
                if gt.temperature_c >= t_thr.critical:
                    if dk_over not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.MOTOR_OVERHEAT,
                                aid,
                                f"{aid} motor overheat: {gt.temperature_c:.1f}°C >= {t_thr.critical:.1f}°C",
                                diagnosis=gt.diagnosis,
                            ),
                            dk_over,
                        )
                elif gt.temperature_c <= t_thr.reset and dk_over in self._dedup:
                    self._auto_clear_key(dk_over)

                if t_thr.error <= gt.temperature_c < t_thr.critical:
                    if dk_high not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.MOTOR_HIGH_TEMP,
                                aid,
                                f"{aid} high motor temp: {gt.temperature_c:.1f}°C >= {t_thr.error:.1f}°C",
                            ),
                            dk_high,
                        )
                elif gt.temperature_c <= (t_thr.error - 5.0) and dk_high in self._dedup:
                    self._auto_clear_key(dk_high)

            # 2. Vibration checks with hysteresis
            v_thr = ac.thresholds.get("vibration_mms")
            if v_thr:
                dk_vc = f"CRITICAL_VIBRATION:{aid}"
                dk_vw = f"HIGH_VIBRATION:{aid}"
                if gt.vibration_mms >= v_thr.critical:
                    if dk_vc not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.CRITICAL_VIBRATION,
                                aid,
                                f"{aid} critical vibration: {gt.vibration_mms:.2f} mm/s >= {v_thr.critical:.2f} mm/s",
                            ),
                            dk_vc,
                        )
                elif gt.vibration_mms <= v_thr.reset and dk_vc in self._dedup:
                    self._auto_clear_key(dk_vc)

                if v_thr.warning <= gt.vibration_mms < v_thr.critical:
                    if dk_vw not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.HIGH_VIBRATION,
                                aid,
                                f"{aid} elevated vibration: {gt.vibration_mms:.2f} mm/s >= {v_thr.warning:.2f} mm/s",
                            ),
                            dk_vw,
                        )
                elif gt.vibration_mms <= v_thr.reset and dk_vw in self._dedup:
                    self._auto_clear_key(dk_vw)

            # 3. Current checks with hysteresis
            c_thr = ac.thresholds.get("current_amps")
            if c_thr:
                dk_cc = f"CRITICAL_OVERCURRENT:{aid}"
                dk_ce = f"MOTOR_OVERCURRENT:{aid}"
                if gt.current_amps >= c_thr.critical:
                    if dk_cc not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.CRITICAL_OVERCURRENT,
                                aid,
                                f"{aid} critical overcurrent: {gt.current_amps:.2f} A >= {c_thr.critical:.2f} A",
                            ),
                            dk_cc,
                        )
                elif gt.current_amps <= c_thr.reset and dk_cc in self._dedup:
                    self._auto_clear_key(dk_cc)

                if c_thr.error <= gt.current_amps < c_thr.critical:
                    if dk_ce not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.MOTOR_OVERCURRENT,
                                aid,
                                f"{aid} motor overcurrent: {gt.current_amps:.2f} A >= {c_thr.error:.2f} A",
                            ),
                            dk_ce,
                        )
                elif gt.current_amps <= c_thr.reset and dk_ce in self._dedup:
                    self._auto_clear_key(dk_ce)

            # 4. Conveyor / Dispenser fault & Protected Stop
            if gt.asset_type in ("production_conveyor", "main_conveyor", "transfer_branch"):
                dk_cf = f"CONVEYOR_FAULT:{aid}"
                if gt.jam_active or gt.motor_unavailable:
                    if dk_cf not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.CONVEYOR_FAULT,
                                aid,
                                f"{aid} conveyor fault (jam={gt.jam_active}, unavailable={gt.motor_unavailable})",
                                diagnosis=gt.diagnosis,
                                action_taken="Conveyor stopped by protection logic",
                            ),
                            dk_cf,
                        )
                elif not gt.protected_stopped and dk_cf in self._dedup:
                    self._auto_clear_key(dk_cf)
            elif gt.asset_type == "hopper_chute_dispenser":
                dk_df = f"DISPENSER_FAULT:{aid}"
                if gt.chute_blocked or gt.misfeed_active or gt.motor_unavailable:
                    if dk_df not in self._dedup:
                        self._raise(
                            Alarm(
                                AlarmType.DISPENSER_FAULT,
                                aid,
                                f"{aid} dispenser fault (chute_blocked={gt.chute_blocked}, misfeed={gt.misfeed_active}, unavailable={gt.motor_unavailable})",
                                diagnosis=gt.diagnosis,
                            ),
                            dk_df,
                        )
                elif not gt.protected_stopped and dk_df in self._dedup:
                    self._auto_clear_key(dk_df)

            dk_prot = f"ASSET_PROTECTED_STOP:{aid}"
            if gt.protected_stopped:
                if dk_prot not in self._dedup:
                    self._raise(
                        Alarm(
                            AlarmType.ASSET_PROTECTED_STOP,
                            aid,
                            f"{aid} automatically protected/stopped: {gt.protection_reason}",
                            diagnosis=gt.diagnosis,
                            action_taken=gt.recommended_recovery,
                        ),
                        dk_prot,
                    )
            elif dk_prot in self._dedup:
                self._auto_clear_key(dk_prot)

        # Persist any newly recorded protection events
        for pe in getattr(orchestrator, "protection_events", []):
            pid = pe.get("action_id")
            if pid and pid not in self._persisted_protection_ids:
                self._persisted_protection_ids.add(pid)
                self._persist_protective_action(pe)

    def _check_sensor_timeouts(self, ingestion_service: Any) -> None:
        timeouts = ingestion_service.get_sensor_timeout_assets()
        timed_out_assets = {aid for aid, _, _ in timeouts}
        for aid, sig, age in timeouts:
            dk = f"SENSOR_TIMEOUT:{aid}"
            if dk not in self._dedup:
                self._raise(
                    Alarm(
                        AlarmType.SENSOR_TIMEOUT,
                        aid,
                        f"{aid} sensor '{sig}' stale or disconnected ({age:.1f}s > {SENSOR_TIMEOUT_S}s)",
                    ),
                    dk,
                )
        for dk in [k for k in list(self._dedup.keys()) if k.startswith("SENSOR_TIMEOUT:")]:
            aid = dk.split(":", 1)[1]
            if aid not in timed_out_assets and aid != "telemetry":
                self._auto_clear_key(dk)

    def _check_schedule_overruns(self, orchestrator: Any) -> None:
        now_us = orchestrator.sim.sim_tick_us
        for oid, ord_obj in getattr(orchestrator, "orders", {}).items():
            if ord_obj.state in ("COMPLETED", "CANCELLED"):
                continue
            if ord_obj.deadline_us > 0 and ord_obj.deadline_us > ord_obj.created_at_us:
                budget = ord_obj.deadline_us - ord_obj.created_at_us
                elapsed = now_us - ord_obj.created_at_us
                if elapsed > budget * SCHEDULE_OVERRUN_RATIO:
                    self.notify_schedule_overrun(oid)

    def notify_sensor_timeout(self, entity_id: str = "telemetry") -> None:
        dk = f"SENSOR_TIMEOUT:{entity_id}"
        if dk not in self._dedup:
            self._raise(
                Alarm(
                    AlarmType.SENSOR_TIMEOUT,
                    entity_id,
                    f"Telemetry refresh for {entity_id} has not occurred for >{SENSOR_TIMEOUT_S}s",
                ),
                dk,
            )

    def notify_schedule_overrun(self, order_id: str) -> None:
        dk = f"SCHEDULE_OVERRUN:{order_id}"
        if dk not in self._dedup:
            self._raise(
                Alarm(
                    AlarmType.SCHEDULE_OVERRUN,
                    order_id,
                    f"Order {order_id} overran scheduled deadline by >10%",
                ),
                dk,
            )

    # ------------------------------------------------------------------ #
    # Lifecycle & Persistence
    # ------------------------------------------------------------------ #

    def _raise(self, alarm: Alarm, dedup_key: str) -> None:
        self._alarms[alarm.alarm_id] = alarm
        self._dedup[dedup_key] = alarm.alarm_id
        self._persist_alarm(alarm, dedup_key)

    def _auto_clear_key(self, dedup_key: str) -> None:
        aid = self._dedup.pop(dedup_key, None)
        if aid:
            self._auto_clear(aid)

    def _auto_clear(self, alarm_id: str) -> None:
        if alarm_id in self._alarms:
            alarm = self._alarms[alarm_id]
            if alarm.state in ("ACTIVE", "ACKNOWLEDGED"):
                alarm.state = "CLEARED"
                alarm.cleared_at = time.time()
                self._persist_alarm_update(alarm)

    def acknowledge(self, alarm_id: str) -> Optional[dict]:
        if alarm_id not in self._alarms:
            return None
        alarm = self._alarms[alarm_id]
        if alarm.state == "ACTIVE":
            alarm.state = "ACKNOWLEDGED"
            alarm.acknowledged_at = time.time()
            self._persist_alarm_update(alarm)
        return alarm.to_dict()

    def clear(self, alarm_id: str) -> Optional[dict]:
        if alarm_id not in self._alarms:
            return None
        alarm = self._alarms[alarm_id]
        alarm.state = "CLEARED"
        alarm.cleared_at = time.time()
        for k in [k for k, v in self._dedup.items() if v == alarm_id]:
            del self._dedup[k]
        self._persist_alarm_update(alarm)
        return alarm.to_dict()

    def list_alarms(
        self,
        state: Optional[str] = None,
        alarm_type: Optional[str] = None,
        severity: Optional[str] = None,
        asset_id: Optional[str] = None,
    ) -> List[dict]:
        alarms = list(self._alarms.values())
        if state:
            alarms = [a for a in alarms if a.state == state]
        if alarm_type:
            alarms = [a for a in alarms if a.alarm_type.value == alarm_type]
        if severity:
            alarms = [a for a in alarms if a.severity.value == severity]
        if asset_id:
            canon = resolve_asset_id(asset_id) or asset_id
            alarms = [a for a in alarms if a.entity_id == canon]
        alarms.sort(key=lambda a: a.raised_at, reverse=True)
        return [a.to_dict() for a in alarms]

    def _persist_alarm(self, alarm: Alarm, dedup_key: str) -> None:
        if not self._db_path or not Path(self._db_path).exists():
            return
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            # Ensure asset FK exists if entity_id is one of the 19 assets; otherwise store under MAIN_BOX_CONVEYOR or skip FK failure
            cur = conn.execute("SELECT 1 FROM machine_assets WHERE id = ?", (alarm.entity_id,))
            fk_asset = alarm.entity_id if cur.fetchone() else "MAIN_BOX_CONVEYOR"
            conn.execute(
                """INSERT OR REPLACE INTO alarms
                   (id, asset_id, severity, title, message, beep_audio_required, is_active,
                    triggered_at, acknowledged_at, resolved_at, alarm_type, state, beeps, dedup_key, diagnosis, action_taken)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    alarm.alarm_id,
                    fk_asset,
                    alarm.severity.value,
                    alarm.alarm_type.value,
                    alarm.message,
                    1 if alarm.beep_audio_required else 0,
                    1 if alarm.state == "ACTIVE" else 0,
                    int(alarm.raised_at * 1000),
                    int(alarm.acknowledged_at * 1000) if alarm.acknowledged_at else None,
                    int(alarm.cleared_at * 1000) if alarm.cleared_at else None,
                    alarm.alarm_type.value,
                    alarm.state,
                    alarm.beeps,
                    dedup_key,
                    alarm.diagnosis,
                    alarm.action_taken,
                ),
            )
            if alarm.severity == AlarmSeverity.CRITICAL:
                conn.execute(
                    """INSERT OR IGNORE INTO outbox (id, event_type, aggregate_id, payload_json, state, created_at)
                       VALUES (?, 'CRITICAL_ALARM', ?, ?, 'PENDING', ?)""",
                    (
                        f"outbox-alarm-{alarm.alarm_id}",
                        alarm.alarm_id,
                        json.dumps(alarm.to_dict()),
                        int(alarm.raised_at * 1000),
                    ),
                )
            conn.commit()
            conn.close()
        except Exception:
            pass

    def _persist_alarm_update(self, alarm: Alarm) -> None:
        if not self._db_path or not Path(self._db_path).exists():
            return
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """UPDATE alarms
                   SET state = ?, is_active = ?, acknowledged_at = ?, resolved_at = ?
                   WHERE id = ?""",
                (
                    alarm.state,
                    1 if alarm.state == "ACTIVE" else 0,
                    int(alarm.acknowledged_at * 1000) if alarm.acknowledged_at else None,
                    int(alarm.cleared_at * 1000) if alarm.cleared_at else None,
                    alarm.alarm_id,
                ),
            )
            conn.commit()
            conn.close()
        except Exception:
            pass

    def _persist_protective_action(self, pe: dict) -> None:
        if not self._db_path or not Path(self._db_path).exists():
            return
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """INSERT OR IGNORE INTO protective_actions
                   (action_id, asset_id, event_type, reason, diagnosis, recommended_recovery, escalated_zone, status, created_at)
                   VALUES (?, ?, 'PROTECTIVE_STOP', ?, ?, ?, ?, 'PENDING_APPROVAL', ?)""",
                (
                    pe["action_id"],
                    pe["asset_id"],
                    pe["reason"],
                    pe.get("diagnosis"),
                    pe.get("recommended_recovery"),
                    pe.get("escalated_zone"),
                    int(time.time() * 1000),
                ),
            )
            conn.commit()
            conn.close()
        except Exception:
            pass

    def clear_fault_alarms(self, db_path: Optional[str] = None) -> int:
        """Clear in-memory & persisted fault alarms and pending protective approvals when healthy."""
        target_db = db_path or self._db_path
        fault_types = {
            AlarmType.MOTOR_OVERHEAT.value,
            AlarmType.MOTOR_HIGH_TEMP.value,
            AlarmType.CRITICAL_VIBRATION.value,
            AlarmType.HIGH_VIBRATION.value,
            AlarmType.CRITICAL_OVERCURRENT.value,
            AlarmType.MOTOR_OVERCURRENT.value,
            AlarmType.CONVEYOR_FAULT.value,
            AlarmType.DISPENSER_FAULT.value,
            AlarmType.ASSET_PROTECTED_STOP.value,
            AlarmType.SENSOR_TIMEOUT.value,
        }
        cleared = 0
        now_s = time.time()
        for aid, alarm in list(self._alarms.items()):
            if alarm.alarm_type.value in fault_types and alarm.state in ("ACTIVE", "ACKNOWLEDGED"):
                alarm.state = "CLEARED"
                alarm.cleared_at = now_s
                for k in [k for k, v in self._dedup.items() if v == aid]:
                    del self._dedup[k]
                cleared += 1

        if target_db and Path(target_db).exists():
            now_ms = int(now_s * 1000)
            try:
                conn = sqlite3.connect(target_db, timeout=10.0)
                conn.execute("PRAGMA journal_mode=WAL")
                placeholders = ",".join("?" for _ in fault_types)
                cur = conn.execute(
                    f"""UPDATE alarms
                        SET state = 'CLEARED', is_active = 0, resolved_at = COALESCE(resolved_at, ?)
                        WHERE (state IN ('ACTIVE', 'ACKNOWLEDGED') OR is_active = 1 OR resolved_at IS NULL)
                          AND alarm_type IN ({placeholders})""",
                    (now_ms, *sorted(fault_types)),
                )
                cleared = max(cleared, cur.rowcount or 0)
                conn.execute(
                    """UPDATE protective_actions
                       SET status = 'APPROVED_RESTART',
                           actor_id = COALESCE(actor_id, 'system-recovery'),
                           actor_role = COALESCE(actor_role, 'system'),
                           resolved_at = COALESCE(resolved_at, ?)
                       WHERE status = 'PENDING_APPROVAL'""",
                    (now_ms,),
                )
                conn.commit()
                conn.close()
            except Exception:
                pass
        return cleared

    def mark_protection_approved(self, asset_id: str, actor_id: str, actor_role: str) -> None:
        if not self._db_path or not Path(self._db_path).exists():
            return
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """UPDATE protective_actions
                   SET status = 'APPROVED_RESTART', actor_id = ?, actor_role = ?, resolved_at = ?
                   WHERE asset_id = ? AND status = 'PENDING_APPROVAL'""",
                (actor_id, actor_role, int(time.time() * 1000), asset_id),
            )
            conn.commit()
            conn.close()
        except Exception:
            pass

    def list_protective_actions(self) -> List[dict]:
        if not self._db_path or not Path(self._db_path).exists():
            return []
        try:
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM protective_actions ORDER BY created_at DESC LIMIT 100"
            ).fetchall()
            conn.close()
            return [dict(r) for r in rows]
        except Exception:
            return []

    @property
    def active_count(self) -> int:
        return sum(1 for a in self._alarms.values() if a.state == "ACTIVE")

    @property
    def unacknowledged_count(self) -> int:
        return sum(1 for a in self._alarms.values() if a.state == "ACTIVE")


# Module-level singleton
_alarm_service: Optional[AlarmService] = None


def get_alarm_service() -> AlarmService:
    global _alarm_service
    if _alarm_service is None:
        _alarm_service = AlarmService()
    return _alarm_service
