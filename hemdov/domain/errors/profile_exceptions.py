"""Domain exceptions for provider profile configuration and availability.

Pure standard-library + ``hemdov.domain`` module: no IO, no async orchestration,
no third-party imports.
"""

from __future__ import annotations

from hemdov.domain.errors.llm_exceptions import LLMUpstreamUnavailableError


class ProfileConfigError(ValueError):
    """Raised when provider profile configuration is invalid."""


class UnknownProfileError(ValueError):
    """Raised when a requested profile ID is not present in the registry."""

    def __init__(self, profile_id: str) -> None:
        self.profile_id = profile_id
        super().__init__(f"Unknown profile: {profile_id}")


class ProfileUnavailableError(RuntimeError):
    """Raised when no usable profile/adapter exists for a request."""

    def __init__(self, profile_id: str | None) -> None:
        self.profile_id = profile_id
        if profile_id is None:
            message = "No default LLM profile is configured."
        else:
            message = f"LLM profile is unavailable: {profile_id}"
        super().__init__(message)


class InferenceCircuitOpenError(LLMUpstreamUnavailableError):
    """Raised when the per-profile inference circuit breaker denies admission."""

    def __init__(
        self, profile_id: str, retry_after_seconds: float | None = None
    ) -> None:
        self.profile_id = profile_id
        self.retry_after_seconds = retry_after_seconds
        super().__init__()
