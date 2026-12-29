"""Shared single-shot ``httpx.AsyncClient`` transport and error translation."""

from __future__ import annotations

from typing import Any

import httpx

from hemdov.domain.errors import (
    LLMAuthenticationError,
    LLMIncompleteResponseError,
    LLMInsufficientBalanceError,
    LLMRateLimitError,
    LLMUpstreamFailureError,
    LLMUpstreamTimeoutError,
    LLMUpstreamUnavailableError,
)
from hemdov.domain.value_objects.model_spec import MAX_MAX_TOKENS

DEEPSEEK_MAX_TOKENS = 2000


def build_httpx_client(
    policy: Any,
    *,
    proxy_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Build an ``httpx.AsyncClient`` honoring policy and mutually exclusive seams.

    ``transport`` and ``proxy=`` are mutually exclusive because ``httpx`` gives
    explicit ``proxy=`` precedence over an injected ``transport=``. When an
    injected transport is present it always wins and ``proxy=`` is never passed.
    """
    timeout = httpx.Timeout(
        policy.read_timeout,
        connect=policy.connect_timeout,
        write=policy.write_timeout,
        pool=policy.pool_timeout,
    )

    if transport is not None:
        return httpx.AsyncClient(
            follow_redirects=policy.follow_redirects,
            trust_env=policy.trust_env,
            timeout=timeout,
            transport=transport,
        )

    return httpx.AsyncClient(
        follow_redirects=policy.follow_redirects,
        trust_env=policy.trust_env,
        proxy=proxy_url,
        timeout=timeout,
    )


def resolve_effective_max_tokens(
    *,
    default_max_tokens: int,
    requested_max_tokens: int | None,
    strict_deepseek_policy: bool,
) -> int:
    """Validate the effective max_tokens value before any HTTP call."""
    effective_max_tokens = (
        default_max_tokens if requested_max_tokens is None else requested_max_tokens
    )
    if type(effective_max_tokens) is not int:
        raise ValueError("max_tokens must be an integer")
    if strict_deepseek_policy:
        if not 1 <= effective_max_tokens <= DEEPSEEK_MAX_TOKENS:
            raise ValueError(
                f"max_tokens must be between 1 and {DEEPSEEK_MAX_TOKENS} "
                "for DeepSeek profiles"
            )
    elif not 1 <= effective_max_tokens <= MAX_MAX_TOKENS:
        raise ValueError(
            f"max_tokens must be between 1 and {MAX_MAX_TOKENS}"
        )
    return effective_max_tokens


async def post_json(
    client: httpx.AsyncClient,
    *,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Execute exactly one POST and translate failures to ``UpstreamLLMError``."""
    try:
        response = await client.post(url, headers=headers, json=payload)
    except httpx.TimeoutException:
        raise LLMUpstreamTimeoutError() from None
    except (httpx.ConnectError, httpx.NetworkError):
        raise LLMUpstreamUnavailableError() from None
    except httpx.HTTPError:
        raise LLMUpstreamFailureError() from None

    status = response.status_code
    if status == 401:
        raise LLMAuthenticationError() from None
    if status == 402:
        raise LLMInsufficientBalanceError() from None
    if status == 429:
        raise LLMRateLimitError() from None
    if status == 503:
        raise LLMUpstreamUnavailableError() from None
    if status != 200:
        raise LLMUpstreamFailureError() from None

    try:
        parsed = response.json()
    except (ValueError, RecursionError):
        raise LLMIncompleteResponseError() from None
    if not isinstance(parsed, dict):
        raise LLMIncompleteResponseError() from None
    return parsed
