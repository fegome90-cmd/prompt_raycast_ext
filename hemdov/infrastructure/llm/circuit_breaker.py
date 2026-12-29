"""Keyed single-probe circuit breaker implementing ``CircuitBreakerPort``.

Each key maintains an independent ``(state, failure_count, opened_until,
probe_in_flight, generation)`` entry guarded by an ``asyncio.Lock``.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from hemdov.domain.ports.circuit_breaker_port import (
    CircuitAdmission,
    CircuitState,
)

HALF_OPEN_DENIAL_RETRY_AFTER_SECONDS = 1.0


@dataclass
class _CircuitEntry:
    state: CircuitState = CircuitState.CLOSED
    failure_count: int = 0
    opened_until: float | None = None
    probe_in_flight: bool = False
    generation: int = 0


class KeyedCircuitBreaker:
    """Per-key circuit breaker with monotonic cooldowns and a single half-open probe."""

    def __init__(
        self,
        max_failures: int,
        cooldown_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(max_failures) is not int or max_failures < 1:
            raise ValueError("max_failures must be an integer >= 1")
        if isinstance(cooldown_seconds, bool) or not isinstance(
            cooldown_seconds, (int, float)
        ):
            raise ValueError("cooldown_seconds must be a number")
        if not math.isfinite(float(cooldown_seconds)) or float(cooldown_seconds) <= 0.0:
            raise ValueError("cooldown_seconds must be a finite number > 0")
        self._max_failures = max_failures
        self._cooldown_seconds = float(cooldown_seconds)
        self._clock = clock
        self._lock = asyncio.Lock()
        self._entries: dict[str, _CircuitEntry] = {}

    def _entry(self, key: str) -> _CircuitEntry:
        entry = self._entries.get(key)
        if entry is None:
            entry = _CircuitEntry()
            self._entries[key] = entry
        return entry

    async def try_acquire(self, key: str) -> CircuitAdmission:
        async with self._lock:
            entry = self._entry(key)
            if entry.state is CircuitState.CLOSED:
                return CircuitAdmission(
                    allowed=True,
                    state=CircuitState.CLOSED,
                    is_probe=False,
                    generation=entry.generation,
                )

            now = self._clock()
            if entry.state is CircuitState.OPEN:
                opened_until = entry.opened_until
                if opened_until is not None and now < opened_until:
                    return CircuitAdmission(
                        allowed=False,
                        state=CircuitState.OPEN,
                        is_probe=False,
                        generation=entry.generation,
                        retry_after_seconds=max(0.0, opened_until - now),
                    )
                entry.generation += 1
                entry.state = CircuitState.HALF_OPEN
                entry.probe_in_flight = True
                return CircuitAdmission(
                    allowed=True,
                    state=CircuitState.HALF_OPEN,
                    is_probe=True,
                    generation=entry.generation,
                )

            # HALF_OPEN
            if entry.probe_in_flight:
                return CircuitAdmission(
                    allowed=False,
                    state=CircuitState.HALF_OPEN,
                    is_probe=False,
                    generation=entry.generation,
                    retry_after_seconds=HALF_OPEN_DENIAL_RETRY_AFTER_SECONDS,
                )
            entry.generation += 1
            entry.probe_in_flight = True
            return CircuitAdmission(
                allowed=True,
                state=CircuitState.HALF_OPEN,
                is_probe=True,
                generation=entry.generation,
            )

    async def record_success(
        self, key: str, *, generation: int, is_probe: bool = False
    ) -> None:
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return
            if is_probe:
                if (
                    entry.state is CircuitState.HALF_OPEN
                    and entry.probe_in_flight
                    and generation == entry.generation
                ):
                    entry.probe_in_flight = False
                    entry.failure_count = 0
                    entry.opened_until = None
                    entry.generation += 1
                    entry.state = CircuitState.CLOSED
                return
            if (
                entry.state is CircuitState.CLOSED
                and generation == entry.generation
            ):
                entry.failure_count = 0

    async def record_failure(
        self, key: str, *, generation: int, is_probe: bool = False
    ) -> None:
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return
            now = self._clock()
            if is_probe:
                if (
                    entry.state is CircuitState.HALF_OPEN
                    and entry.probe_in_flight
                    and generation == entry.generation
                ):
                    entry.probe_in_flight = False
                    entry.failure_count = self._max_failures
                    entry.opened_until = now + self._cooldown_seconds
                    entry.generation += 1
                    entry.state = CircuitState.OPEN
                return
            if (
                entry.state is CircuitState.CLOSED
                and generation == entry.generation
            ):
                entry.failure_count += 1
                if entry.failure_count >= self._max_failures:
                    entry.generation += 1
                    entry.state = CircuitState.OPEN
                    entry.opened_until = now + self._cooldown_seconds

    async def release_probe(self, key: str, *, generation: int) -> None:
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return
            if (
                entry.state is CircuitState.HALF_OPEN
                and entry.probe_in_flight
                and generation == entry.generation
            ):
                entry.probe_in_flight = False

    async def get_state(self, key: str) -> CircuitState:
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return CircuitState.CLOSED
            return entry.state
