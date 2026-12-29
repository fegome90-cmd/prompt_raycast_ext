"""Unit tests for the keyed single-probe circuit breaker."""

from __future__ import annotations

import asyncio

import pytest

from hemdov.domain.ports.circuit_breaker_port import CircuitState
from hemdov.infrastructure.llm.circuit_breaker import KeyedCircuitBreaker


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.asyncio
async def test_closed_failures_open_cooldown_half_open_and_probe_success() -> None:
    clock = FakeClock()
    breaker = KeyedCircuitBreaker(
        max_failures=3, cooldown_seconds=10.0, clock=clock
    )

    admission = await breaker.try_acquire("profile-a")
    assert admission.allowed is True
    assert admission.state is CircuitState.CLOSED
    assert admission.is_probe is False
    assert admission.generation == 0
    assert admission.retry_after_seconds is None
    assert await breaker.get_state("profile-a") is CircuitState.CLOSED

    await breaker.record_failure(
        "profile-a", generation=admission.generation, is_probe=False
    )
    await breaker.record_failure(
        "profile-a", generation=admission.generation, is_probe=False
    )
    assert await breaker.get_state("profile-a") is CircuitState.CLOSED

    await breaker.record_failure(
        "profile-a", generation=admission.generation, is_probe=False
    )
    assert await breaker.get_state("profile-a") is CircuitState.OPEN

    denied = await breaker.try_acquire("profile-a")
    assert denied.allowed is False
    assert denied.state is CircuitState.OPEN
    assert denied.is_probe is False
    assert denied.generation == 1
    assert denied.retry_after_seconds == pytest.approx(10.0)

    clock.advance(4.0)
    denied_partial = await breaker.try_acquire("profile-a")
    assert denied_partial.allowed is False
    assert denied_partial.retry_after_seconds == pytest.approx(6.0)

    clock.advance(6.0)
    probe = await breaker.try_acquire("profile-a")
    assert probe.allowed is True
    assert probe.state is CircuitState.HALF_OPEN
    assert probe.is_probe is True
    assert probe.generation == 2
    assert probe.retry_after_seconds is None
    assert await breaker.get_state("profile-a") is CircuitState.HALF_OPEN

    await breaker.record_success(
        "profile-a", generation=probe.generation, is_probe=True
    )
    assert await breaker.get_state("profile-a") is CircuitState.CLOSED

    fresh = await breaker.try_acquire("profile-a")
    assert fresh.allowed is True
    assert fresh.state is CircuitState.CLOSED
    assert fresh.is_probe is False
    assert fresh.generation == 3

    # Failure count was reset when the probe closed the breaker.
    await breaker.record_failure(
        "profile-a", generation=fresh.generation, is_probe=False
    )
    await breaker.record_failure(
        "profile-a", generation=fresh.generation, is_probe=False
    )
    assert await breaker.get_state("profile-a") is CircuitState.CLOSED


@pytest.mark.asyncio
async def test_half_open_single_probe_concurrency_with_ten_callers() -> None:
    clock = FakeClock()
    breaker = KeyedCircuitBreaker(
        max_failures=1, cooldown_seconds=5.0, clock=clock
    )

    closed = await breaker.try_acquire("profile-a")
    await breaker.record_failure(
        "profile-a", generation=closed.generation, is_probe=False
    )
    clock.advance(5.0)

    results = await asyncio.gather(
        *(breaker.try_acquire("profile-a") for _ in range(10))
    )
    probes = [item for item in results if item.allowed]
    denied = [item for item in results if not item.allowed]

    assert len(probes) == 1
    assert len(denied) == 9
    probe = probes[0]
    assert probe.is_probe is True
    assert probe.state is CircuitState.HALF_OPEN

    for item in denied:
        assert item.state is CircuitState.HALF_OPEN
        assert item.is_probe is False
        assert item.generation == probe.generation
        assert item.retry_after_seconds == 1.0

    # Still denied while the single probe remains in flight, even past cooldown.
    clock.advance(120.0)
    still_denied = await breaker.try_acquire("profile-a")
    assert still_denied.allowed is False
    assert still_denied.state is CircuitState.HALF_OPEN
    assert still_denied.retry_after_seconds == 1.0

    await breaker.record_success(
        "profile-a", generation=probe.generation, is_probe=True
    )
    assert await breaker.get_state("profile-a") is CircuitState.CLOSED


@pytest.mark.asyncio
async def test_release_probe_allows_next_single_probe_and_probe_failure_reopens() -> None:
    clock = FakeClock()
    breaker = KeyedCircuitBreaker(
        max_failures=2, cooldown_seconds=20.0, clock=clock
    )

    for _ in range(2):
        closed = await breaker.try_acquire("profile-a")
        await breaker.record_failure(
            "profile-a", generation=closed.generation, is_probe=False
        )
    assert await breaker.get_state("profile-a") is CircuitState.OPEN

    clock.advance(20.0)
    first_probe = await breaker.try_acquire("profile-a")
    assert first_probe.allowed is True
    assert first_probe.is_probe is True

    await breaker.release_probe("profile-a", generation=first_probe.generation)
    assert await breaker.get_state("profile-a") is CircuitState.HALF_OPEN

    second_probe = await breaker.try_acquire("profile-a")
    assert second_probe.allowed is True
    assert second_probe.is_probe is True
    assert second_probe.generation == first_probe.generation + 1

    # Releasing a stale probe generation is ignored.
    await breaker.release_probe("profile-a", generation=first_probe.generation)
    denied = await breaker.try_acquire("profile-a")
    assert denied.allowed is False
    assert denied.state is CircuitState.HALF_OPEN

    # Probe failure reopens immediately regardless of max_failures.
    await breaker.record_failure(
        "profile-a",
        generation=second_probe.generation,
        is_probe=True,
    )
    assert await breaker.get_state("profile-a") is CircuitState.OPEN

    reopened_denial = await breaker.try_acquire("profile-a")
    assert reopened_denial.allowed is False
    assert reopened_denial.state is CircuitState.OPEN
    assert reopened_denial.retry_after_seconds == pytest.approx(20.0)

    clock.advance(20.0)
    third_probe = await breaker.try_acquire("profile-a")
    assert third_probe.allowed is True
    assert third_probe.is_probe is True
    await breaker.record_success(
        "profile-a", generation=third_probe.generation, is_probe=True
    )
    assert await breaker.get_state("profile-a") is CircuitState.CLOSED


@pytest.mark.asyncio
async def test_stale_non_probe_outcomes_ignored_while_closed_open_and_half_open() -> None:
    clock = FakeClock()
    breaker = KeyedCircuitBreaker(
        max_failures=2, cooldown_seconds=10.0, clock=clock
    )

    initial = await breaker.try_acquire("profile-a")
    assert initial.generation == 0

    # Stale generation while CLOSED is ignored.
    await breaker.record_failure("profile-a", generation=99, is_probe=False)
    assert await breaker.get_state("profile-a") is CircuitState.CLOSED

    await breaker.record_failure(
        "profile-a", generation=initial.generation, is_probe=False
    )
    # Stale success cannot reset the failure count.
    await breaker.record_success("profile-a", generation=99, is_probe=False)
    await breaker.record_failure(
        "profile-a", generation=initial.generation, is_probe=False
    )
    assert await breaker.get_state("profile-a") is CircuitState.OPEN
    open_generation = initial.generation + 1

    # All non-probe outcomes are ignored while OPEN, even current generation.
    await breaker.record_success(
        "profile-a", generation=initial.generation, is_probe=False
    )
    await breaker.record_failure(
        "profile-a", generation=initial.generation, is_probe=False
    )
    await breaker.record_success(
        "profile-a", generation=open_generation, is_probe=False
    )
    await breaker.record_failure(
        "profile-a", generation=open_generation, is_probe=False
    )
    assert await breaker.get_state("profile-a") is CircuitState.OPEN

    clock.advance(10.0)
    probe = await breaker.try_acquire("profile-a")
    assert probe.allowed is True
    assert probe.state is CircuitState.HALF_OPEN
    assert probe.generation == open_generation + 1

    # Non-probe outcomes and wrong-generation probe outcomes are ignored.
    await breaker.record_success(
        "profile-a", generation=probe.generation, is_probe=False
    )
    await breaker.record_failure(
        "profile-a", generation=probe.generation, is_probe=False
    )
    await breaker.record_success(
        "profile-a", generation=probe.generation - 1, is_probe=True
    )
    await breaker.record_failure(
        "profile-a", generation=probe.generation - 1, is_probe=True
    )
    assert await breaker.get_state("profile-a") is CircuitState.HALF_OPEN

    # The active probe remains in flight; a new caller is denied.
    denied = await breaker.try_acquire("profile-a")
    assert denied.allowed is False

    await breaker.record_success(
        "profile-a", generation=probe.generation, is_probe=True
    )
    assert await breaker.get_state("profile-a") is CircuitState.CLOSED


@pytest.mark.asyncio
async def test_independent_keys_and_unknown_state() -> None:
    clock = FakeClock()
    breaker = KeyedCircuitBreaker(
        max_failures=1, cooldown_seconds=5.0, clock=clock
    )

    assert await breaker.get_state("unknown") is CircuitState.CLOSED

    admission = await breaker.try_acquire("key-a")
    await breaker.record_failure(
        "key-a", generation=admission.generation, is_probe=False
    )
    assert await breaker.get_state("key-a") is CircuitState.OPEN
    assert await breaker.get_state("key-b") is CircuitState.CLOSED

    other = await breaker.try_acquire("key-b")
    assert other.allowed is True
    assert other.state is CircuitState.CLOSED

    # Recording outcomes for an unknown key is a safe no-op.
    await breaker.record_success("missing", generation=0, is_probe=False)
    await breaker.record_failure("missing", generation=0, is_probe=False)
    await breaker.release_probe("missing", generation=0)
    assert await breaker.get_state("missing") is CircuitState.CLOSED


def test_constructor_validation() -> None:
    for kwargs in (
        {"max_failures": 0, "cooldown_seconds": 1.0},
        {"max_failures": True, "cooldown_seconds": 1.0},
        {"max_failures": 1, "cooldown_seconds": 0.0},
        {"max_failures": 1, "cooldown_seconds": -1.0},
        {"max_failures": 1, "cooldown_seconds": float("inf")},
        {"max_failures": 1, "cooldown_seconds": float("-inf")},
        {"max_failures": 1, "cooldown_seconds": float("nan")},
        {"max_failures": 1, "cooldown_seconds": True},
    ):
        with pytest.raises(ValueError):
            KeyedCircuitBreaker(**kwargs)
