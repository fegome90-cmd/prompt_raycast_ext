"""Domain port for keyed single-probe circuit breakers."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class CircuitState(str, Enum):
    """Circuit breaker states."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class CircuitAdmission:
    """Result of a circuit breaker admission attempt."""

    allowed: bool
    state: CircuitState
    is_probe: bool = False
    generation: int = 0
    retry_after_seconds: float | None = None


class CircuitBreakerPort(Protocol):
    """Port for keyed circuit breaker admission and outcome recording."""

    async def try_acquire(self, key: str) -> CircuitAdmission: ...

    async def record_success(
        self, key: str, *, generation: int, is_probe: bool = False
    ) -> None: ...

    async def record_failure(
        self, key: str, *, generation: int, is_probe: bool = False
    ) -> None: ...

    async def release_probe(self, key: str, *, generation: int) -> None: ...

    async def get_state(self, key: str) -> CircuitState: ...
