"""Raisable request-path exceptions for upstream LLM failures.

Pure standard-library module: no IO, no async orchestration, no third-party
imports. Each exception carries a fixed HTTP status, machine-readable
``error_code`` and public ``detail`` so API layers can respond without
leaking provider messages, credentials, or tracebacks.
"""

from __future__ import annotations


class UpstreamLLMError(RuntimeError):
    """Base exception for upstream LLM provider transport/response failures.

    Inherits from ``RuntimeError`` to preserve compatibility with existing
    strict-route error handling while exposing fixed public error metadata.
    """

    http_status: int = 502
    error_code: str = "llm_upstream_error"
    public_detail: str = "LLM provider returned an error."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message if message is not None else self.public_detail)


class LLMAuthenticationError(UpstreamLLMError):
    """Upstream provider rejected the configured credentials (HTTP 401)."""

    http_status = 502
    error_code = "llm_authentication_failed"
    public_detail = "LLM provider authentication failed."


class LLMInsufficientBalanceError(UpstreamLLMError):
    """Upstream provider account has insufficient balance (HTTP 402)."""

    http_status = 502
    error_code = "llm_insufficient_balance"
    public_detail = "LLM provider account has insufficient balance."


class LLMRateLimitError(UpstreamLLMError):
    """Upstream provider rate limit exceeded (HTTP 429)."""

    http_status = 429
    error_code = "llm_rate_limited"
    public_detail = "LLM provider rate limit exceeded. Please try again later."


class LLMUpstreamUnavailableError(UpstreamLLMError):
    """Upstream provider temporarily unavailable (HTTP 503 or connection error)."""

    http_status = 503
    error_code = "llm_unavailable"
    public_detail = "LLM provider is temporarily unavailable. Please try again."


class LLMUpstreamTimeoutError(UpstreamLLMError):
    """Upstream provider request timed out."""

    http_status = 504
    error_code = "llm_timeout"
    public_detail = "LLM provider request timed out. Please try again."


class LLMUpstreamFailureError(UpstreamLLMError):
    """Upstream provider returned an unexpected error or redirect."""

    http_status = 502
    error_code = "llm_upstream_error"
    public_detail = "LLM provider returned an error."


class LLMIncompleteResponseError(UpstreamLLMError):
    """Upstream provider returned an empty, malformed, or incomplete response."""

    http_status = 502
    error_code = "llm_incomplete_response"
    public_detail = "LLM provider returned an incomplete response."
