"""Non-secret runtime capabilities endpoint for the prompt improver backend."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from hemdov.domain.ports.circuit_breaker_port import CircuitState
from hemdov.infrastructure.config import settings

router = APIRouter(prefix="/api/v1", tags=["capabilities"])

_VALID_CIRCUIT_STATES = frozenset(state.value for state in CircuitState)


async def _live_circuit_state(inference_breaker: Any, profile_id: str) -> str:
    """Return a live circuit state string; default to closed for unknown values."""
    if inference_breaker is None:
        return CircuitState.CLOSED.value
    state = await inference_breaker.get_state(profile_id)
    if isinstance(state, CircuitState):
        return state.value
    if isinstance(state, str) and state in _VALID_CIRCUIT_STATES:
        return state
    return CircuitState.CLOSED.value


@router.get("/capabilities")
async def get_capabilities(request: Request) -> dict[str, Any]:
    """Report engine selection, profile readiness and per-profile breaker states."""
    engine = getattr(request.app.state, "execution_engine", settings.EXECUTION_ENGINE)
    legacy_ready = getattr(request.app.state, "legacy_available", False) is True

    if engine != "direct":
        return {
            "engine": "dspy",
            "default_profile": "default",
            "default_profile_available": legacy_ready,
            "any_profile_available": legacy_ready,
            "modes": {
                "legacy": {"available": legacy_ready},
                "nlac": {"available": True},
            },
            "profiles": [
                {
                    "id": "default",
                    "provider": settings.LLM_PROVIDER,
                    "model": settings.LLM_MODEL,
                    "protocol": "dspy_legacy",
                    "available": legacy_ready,
                    "is_default": True,
                    "circuit_state": CircuitState.CLOSED.value,
                }
            ],
            "provider_auth_status": "not_verified",
        }

    registry = getattr(request.app.state, "provider_registry", None)
    if registry is None:
        return {
            "engine": "direct",
            "default_profile": None,
            "default_profile_available": False,
            "any_profile_available": False,
            "modes": {
                "legacy": {"available": False},
                "nlac": {"available": True},
            },
            "profiles": [],
            "provider_auth_status": "not_verified",
        }

    inference_breaker = getattr(
        request.app.state, "inference_circuit_breaker", None
    )
    profiles: list[dict[str, Any]] = []
    for summary in registry.list_profiles():
        profiles.append(
            {
                "id": summary.profile_id,
                "provider": summary.provider,
                "model": summary.model,
                "protocol": summary.protocol.value,
                "available": summary.available,
                "is_default": summary.is_default,
                "circuit_state": await _live_circuit_state(
                    inference_breaker, summary.profile_id
                ),
            }
        )

    default_profile_available = registry.is_default_available()
    return {
        "engine": "direct",
        "default_profile": registry.default_profile_id,
        "default_profile_available": default_profile_available,
        "any_profile_available": registry.is_any_available(),
        "modes": {
            "legacy": {"available": default_profile_available},
            "nlac": {"available": True},
        },
        "profiles": profiles,
        "provider_auth_status": "not_verified",
    }
