"""Deterministic integer event-driven simulation engine.

Section 15 requirements:
- Integer microsecond simulation ticks
- Signed 64-bit timestamps
- Event key: (simulation_tick, event_priority, sequence_number)
- Maximum single run: 10 simulated years
- Explicit deterministic rounding
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Callable, Optional


class EventPriority(IntEnum):
    EMERGENCY_STOP = 0
    SAFETY_INTERLOCK = 5
    EQUIPMENT_FAULT = 10
    AMBIENT_CHANGE = 20
    MAINTENANCE = 30
    CONVEYOR_MOVEMENT = 40
    DISPENSER = 50
    BALL_TRANSFER = 60
    BATCH_LIFECYCLE = 70
    TELEMETRY = 80
    AGENT_DECISION = 90
    ANALYTICS = 100


MAX_SIM_TICKS = 10 * 365 * 24 * 3600 * 1_000_000  # 10 years in µs


@dataclass(order=True)
class Event:
    tick_us: int
    priority: int
    sequence: int
    event_type: str = field(compare=False)
    payload: Any = field(compare=False, default=None)
    entity_id: Optional[str] = field(compare=False, default=None)
    generation: int = field(compare=False, default=0)

    @classmethod
    def make(
        cls,
        tick_us: int,
        priority: EventPriority,
        sequence: int,
        event_type: str,
        payload: Any = None,
        entity_id: Optional[str] = None,
        generation: int = 0,
    ) -> "Event":
        return cls(
            tick_us=tick_us,
            priority=priority.value,
            sequence=sequence,
            event_type=event_type,
            payload=payload,
            entity_id=entity_id,
            generation=generation,
        )


EventHandler = Callable[[Event, "SimulationEngine"], None]


class SimulationEngine:
    """Deterministic integer event-driven simulation engine."""

    def __init__(self, start_tick_us: int = 0) -> None:
        self._queue: list[Event] = []
        self._sequence: int = 0
        self._sim_tick_us: int = start_tick_us
        self._deadline_tick_us: int = start_tick_us
        self._paused: bool = False
        self._handlers: dict[str, list[EventHandler]] = {}
        self._generation: dict[str, int] = {}

    @property
    def sim_tick_us(self) -> int:
        return self._sim_tick_us

    def restore_clock(self, sim_tick_us: int) -> None:
        self._sim_tick_us = int(sim_tick_us)

    @property
    def deadline_tick_us(self) -> int:
        return self._deadline_tick_us

    def schedule(
        self,
        tick_us: int,
        priority: EventPriority,
        event_type: str,
        payload: Any = None,
        entity_id: Optional[str] = None,
    ) -> Event:
        if tick_us < self._sim_tick_us:
            raise ValueError(f"Cannot schedule event in the past: {tick_us} < {self._sim_tick_us}")
        self._sequence += 1
        gen = self._generation.get(entity_id, 0) if entity_id else 0
        event = Event.make(
            tick_us=tick_us,
            priority=priority,
            sequence=self._sequence,
            event_type=event_type,
            payload=payload,
            entity_id=entity_id,
            generation=gen,
        )
        heapq.heappush(self._queue, event)
        return event

    def schedule_immediate_safety(
        self,
        event_type: str,
        payload: Any = None,
        entity_id: Optional[str] = None,
    ) -> Event:
        return self.schedule(
            tick_us=self._sim_tick_us,
            priority=EventPriority.EMERGENCY_STOP,
            event_type=event_type,
            payload=payload,
            entity_id=entity_id,
        )

    def invalidate_entity(self, entity_id: str) -> int:
        self._generation[entity_id] = self._generation.get(entity_id, 0) + 1
        return self._generation[entity_id]

    def register_handler(self, event_type: str, handler: EventHandler) -> None:
        if event_type not in self._handlers:
            self._handlers[event_type] = []
        self._handlers[event_type].append(handler)

    def step(self) -> Optional[Event]:
        if not self._queue:
            return None

        event = heapq.heappop(self._queue)

        if event.entity_id is not None:
            current_gen = self._generation.get(event.entity_id, 0)
            if event.generation < current_gen:
                return event

        if not self._paused:
            self._sim_tick_us = event.tick_us
        self._deadline_tick_us = max(self._deadline_tick_us, event.tick_us)

        for handler in self._handlers.get(event.event_type, []):
            handler(event, self)

        return event

    def advance_deadline_clock(self, delta_us: int) -> int:
        """Advance the real-world customer deadline clock without advancing paused production sim clock."""
        self._deadline_tick_us += delta_us
        return self._deadline_tick_us

    def run_until(self, end_tick_us: int) -> int:
        count = 0
        while self._queue and self._queue[0].tick_us <= end_tick_us:
            if self._paused:
                break
            self.step()
            count += 1
        if not self._paused:
            self._sim_tick_us = max(self._sim_tick_us, min(end_tick_us, MAX_SIM_TICKS))
        self._deadline_tick_us = max(self._deadline_tick_us, min(end_tick_us, MAX_SIM_TICKS))
        return count

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def sequence_cursor(self) -> int:
        return self._sequence

    def export_state(self) -> dict:
        return {
            "sim_tick_us": self._sim_tick_us,
            "deadline_tick_us": self._deadline_tick_us,
            "sequence": self._sequence,
            "paused": self._paused,
            "generation": dict(self._generation),
            "queue": [
                {
                    "tick_us": ev.tick_us,
                    "priority": ev.priority,
                    "sequence": ev.sequence,
                    "event_type": ev.event_type,
                    "payload": ev.payload,
                    "entity_id": ev.entity_id,
                    "generation": ev.generation,
                }
                for ev in sorted(self._queue)
            ],
        }

    def restore_state(self, state: dict) -> None:
        self._sim_tick_us = int(state.get("sim_tick_us", 0))
        self._deadline_tick_us = int(state.get("deadline_tick_us", self._sim_tick_us))
        self._sequence = int(state.get("sequence", 0))
        self._paused = bool(state.get("paused", False))
        self._generation = {str(k): int(v) for k, v in state.get("generation", {}).items()}
        self._queue = []
        for item in state.get("queue", []):
            ev = Event(
                tick_us=int(item["tick_us"]),
                priority=int(item["priority"]),
                sequence=int(item["sequence"]),
                event_type=str(item["event_type"]),
                payload=item.get("payload"),
                entity_id=item.get("entity_id"),
                generation=int(item.get("generation", 0)),
            )
            heapq.heappush(self._queue, ev)

    def queue_size(self) -> int:
        return len(self._queue)
