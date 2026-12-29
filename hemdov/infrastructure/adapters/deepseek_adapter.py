"""
Direct DeepSeek API adapter — bypasses LiteLLM entirely.

Uses the OpenAI Python SDK with DeepSeek's OpenAI-compatible endpoint.
DeepSeek API: https://api.deepseek.com
"""

from __future__ import annotations

import logging
import os
import random
import re
import time
from typing import Any, cast

import dspy
import httpx
import openai
from dspy.adapters.base import Adapter
from dspy.adapters.chat_adapter import ChatAdapter
from openai import DefaultHttpxClient, OpenAI
from openai.types.chat import ChatCompletionMessageParam

from hemdov.domain.errors import (
    LLMAuthenticationError,
    LLMIncompleteResponseError,
    LLMInsufficientBalanceError,
    LLMRateLimitError,
    LLMUpstreamFailureError,
    LLMUpstreamTimeoutError,
    LLMUpstreamUnavailableError,
)

logger = logging.getLogger(__name__)

# DeepSeek V4 maximum output tokens (verified via API behavior)
_DEEPSEEK_V4_MAX_OUTPUT = 384_000

_SECRET_PATTERNS = (
    (re.compile(r"sk-[A-Za-z0-9_-]+"), "[REDACTED]"),
    (re.compile(r"lsv2_[A-Za-z0-9_-]+"), "[REDACTED]"),
    (re.compile(r"(?i)(Bearer\s+)\S+"), r"\1[REDACTED]"),
)


def _scrub_key_text(text: str, secret: str | None = None) -> str:
    """Remove provider key patterns and the exact adapter key from text."""
    scrubbed = text
    if secret:
        scrubbed = scrubbed.replace(secret, "[REDACTED]")
    for pattern, replacement in _SECRET_PATTERNS:
        scrubbed = pattern.sub(replacement, scrubbed)
    return scrubbed


def _uses_v4_capabilities(model: str) -> bool:
    """Include canonical Flash while retaining legacy V4-family behavior."""
    return model == "deepseek-flash" or "v4" in model

# Maximum retries for transient errors
_MAX_RETRIES = 3


class DeepSeekRouteConfigError(ValueError):
    """The explicitly configured direct API binding is not eligible."""


_ORIGINAL_OPENAI: type[OpenAI] = OpenAI


class _IsolatedOpenAI(OpenAI):
    """OpenAI client that ignores ambient ``OPENAI_*`` environment configuration.

    The SDK reads ``OPENAI_CUSTOM_HEADERS``, ``OPENAI_ORG_ID``, ``OPENAI_PROJECT_ID``,
    and ``OPENAI_WEBHOOK_SECRET`` from the process environment. This direct-client
    boundary must only honor explicitly passed configuration, so reset those fields
    after SDK initialization instead of mutating process-wide environment variables.
    """

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:
        current = globals().get("OpenAI")
        if current is not None and current is not _ORIGINAL_OPENAI:
            # Preserve the existing test seam that patches the module-level SDK.
            return current(*args, **kwargs)
        return super().__new__(cls)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        explicit_default_headers = kwargs.get("default_headers")
        explicit_organization = kwargs.get("organization")
        explicit_project = kwargs.get("project")
        explicit_webhook_secret = kwargs.get("webhook_secret")
        super().__init__(*args, **kwargs)
        self._custom_headers = explicit_default_headers or {}
        self.organization = explicit_organization
        self.project = explicit_project
        self.webhook_secret = explicit_webhook_secret


class DeepSeekNoFallbackChatAdapter(ChatAdapter):
    """Keep DSPy's installed formatter/parser without its second JSON attempt."""

    __call__ = Adapter.__call__

    async def acall(self, *args, **kwargs):
        # The production Legacy route runs the existing synchronous native adapter
        # in a worker thread; do not inherit the unqualified LiteLLM async path.
        raise RuntimeError("Direct DeepSeek requires the synchronous adapter.")


class DeepSeekDSPyAdapter(dspy.LM):
    """DSPy adapter that calls DeepSeek directly via the OpenAI SDK.

    No LiteLLM in the loop — no /beta endpoint surprises, no model
    mapping issues, no reasoning tokens leaking through.
    """

    def __init__(
        self,
        model: str = "deepseek-flash",
        api_key: str | None = None,
        api_base: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        use_v3_signature: bool = False,
        strict_api_route: bool = False,
        **kwargs: Any,
    ):
        if strict_api_route:
            if model != "deepseek-flash":
                raise DeepSeekRouteConfigError("Direct DeepSeek requires the canonical model.")
            if api_base not in ("https://api.deepseek.com", "https://api.deepseek.com/"):
                raise DeepSeekRouteConfigError("Direct DeepSeek requires the canonical endpoint.")
            if not isinstance(api_key, str) or not api_key or api_key.strip() != api_key or any(c.isspace() for c in api_key):
                raise DeepSeekRouteConfigError("Direct DeepSeek requires its dedicated credential.")
        super().__init__(model, **kwargs)
        self._strict_api_route = strict_api_route
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.use_v3_signature = use_v3_signature

        # Validate max_tokens at init time
        if _uses_v4_capabilities(model) and max_tokens > _DEEPSEEK_V4_MAX_OUTPUT:
            raise ValueError(
                f"max_tokens {max_tokens} exceeds DeepSeek V4 limit "
                f"({_DEEPSEEK_V4_MAX_OUTPUT}). Reduce max_tokens or use a different model."
            )

        resolved_api_base = api_base or os.getenv("DEEPSEEK_API_BASE") or "https://api.deepseek.com"
        resolved_api_key = api_key or os.getenv("DEEPSEEK_API_KEY")

        if strict_api_route:
            # Explicit production binding only. No proxy env, redirect, SDK retry,
            # or second provider attempt after a transport/parse failure.
            self.client = _IsolatedOpenAI(
                api_key=api_key,
                base_url="https://api.deepseek.com",
                max_retries=0,
                http_client=DefaultHttpxClient(
                    follow_redirects=False,
                    trust_env=False,
                    timeout=httpx.Timeout(60.0, connect=10.0, write=10.0, pool=5.0),
                ),
            )
        else:
            self.client = _IsolatedOpenAI(
                api_key=resolved_api_key,
                base_url=resolved_api_base,
            )

        # DeepSeek V4 enables thinking mode by default, generating hidden
        # reasoning tokens that are billed but invisible in the response.
        # Disable it unless the caller explicitly opts in via kwargs.
        self._extra_body: dict[str, Any] | None = kwargs.pop("extra_body", None)
        if self._extra_body is None and _uses_v4_capabilities(model):
            self._extra_body = {"thinking": {"type": "disabled"}}

        # Kept private for error scrubbing; never exposed by __repr__.
        self._api_key = resolved_api_key if not strict_api_route else api_key

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(model={self.model!r}, "
            "api_key='[REDACTED]', "
            f"strict_api_route={self._strict_api_route!r}, "
            f"temperature={self.temperature!r}, max_tokens={self.max_tokens!r})"
        )

    # ------------------------------------------------------------------
    # Shared retry logic
    # ------------------------------------------------------------------

    def _validate_max_tokens(self, max_tokens: int) -> None:
        """Validate max_tokens at call time to prevent kwargs bypass."""
        if _uses_v4_capabilities(self.model) and max_tokens > _DEEPSEEK_V4_MAX_OUTPUT:
            raise ValueError(
                f"max_tokens {max_tokens} exceeds DeepSeek V4 limit ({_DEEPSEEK_V4_MAX_OUTPUT})."
            )

    def _request_with_retry(self, **kwargs: Any) -> Any:
        """Execute API call with retry for transient errors.

        Retries on:
        - 429 RateLimitError (exponential backoff + jitter)
        - 5xx APIStatusError (exponential backoff + jitter)
        - APIConnectionError (network issues)
        - APITimeoutError (timeout issues)

        Does NOT retry:
        - 401 AuthenticationError (invalid key)
        - 402 InsufficientBalanceError (no credits)
        - 400 BadRequestError (invalid request)
        """
        if self._strict_api_route:
            try:
                response = self.client.chat.completions.create(**kwargs)
            except openai.APIStatusError as e:
                if e.status_code == 401:
                    raise LLMAuthenticationError() from None
                if e.status_code == 402:
                    raise LLMInsufficientBalanceError() from None
                if e.status_code == 429:
                    raise LLMRateLimitError() from None
                if e.status_code == 503:
                    raise LLMUpstreamUnavailableError() from None
                raise LLMUpstreamFailureError() from None
            except openai.APITimeoutError:
                raise LLMUpstreamTimeoutError() from None
            except openai.APIConnectionError:
                raise LLMUpstreamUnavailableError() from None
            except Exception:
                # Documented boundary: strict direct route translates any remaining
                # SDK/transport failure into a fixed public upstream error.
                raise LLMUpstreamFailureError() from None
            self._log_cache_usage(response)
            return response

        last_error: Exception | None = None

        for attempt in range(_MAX_RETRIES):
            try:
                response = self.client.chat.completions.create(**kwargs)
                self._log_cache_usage(response)
                return response

            except openai.AuthenticationError as e:
                # 401: Invalid API key — no retry
                raise RuntimeError(
                    _scrub_key_text(f"Invalid DeepSeek API key: {e.message}", self._api_key)
                ) from None

            except openai.RateLimitError as e:
                # 429: Rate limited — retry with backoff
                last_error = e
                if attempt < _MAX_RETRIES - 1:
                    wait = (2**attempt) + random.uniform(0, 1)
                    logger.warning(
                        f"Rate limited, retrying in {wait:.1f}s "
                        f"(attempt {attempt + 1}/{_MAX_RETRIES})"
                    )
                    time.sleep(wait)

            except openai.APIStatusError as e:
                # 402: Insufficient balance — no retry
                if e.status_code == 402:
                    raise RuntimeError(
                        "DeepSeek account has insufficient balance. "
                        "Top up at https://platform.deepseek.com/"
                    ) from None
                # 5xx: Server error — retry with backoff
                last_error = e
                is_server_error = e.status_code >= 500
                if is_server_error and attempt < _MAX_RETRIES - 1:
                    wait = (2**attempt) + random.uniform(0, 1)
                    logger.warning(
                        f"Server error {e.status_code}, retrying in {wait:.1f}s "
                        f"(attempt {attempt + 1}/{_MAX_RETRIES})"
                    )
                    time.sleep(wait)
                else:
                    # 4xx (except 402, 429): Client error — no retry
                    break

            except (openai.APIConnectionError, openai.APITimeoutError) as e:
                # Network errors — retry with backoff
                last_error = e
                if attempt < _MAX_RETRIES - 1:
                    wait = (2**attempt) + random.uniform(0, 1)
                    logger.warning(
                        f"Network error: {type(e).__name__}, retrying in {wait:.1f}s "
                        f"(attempt {attempt + 1}/{_MAX_RETRIES})"
                    )
                    time.sleep(wait)

            except openai.OpenAIError as e:
                raise RuntimeError(
                    _scrub_key_text(
                        f"DeepSeek SDK error: {type(e).__name__}: {e}",
                        self._api_key,
                    )
                ) from None

        # Exhausted retries
        raise RuntimeError(
            _scrub_key_text(
                f"DeepSeek request failed after {_MAX_RETRIES} retries: "
                f"{type(last_error).__name__}: {last_error}",
                self._api_key,
            )
        ) from None

    def _log_cache_usage(self, response: Any) -> None:
        """Log cache hit rate for monitoring (debug level)."""
        usage = getattr(response, "usage", None)
        if not usage:
            return
        hit = getattr(usage, "prompt_cache_hit_tokens", None) or 0
        miss = getattr(usage, "prompt_cache_miss_tokens", None) or 0
        if hit + miss > 0:
            rate = hit / (hit + miss)
            logger.debug(f"Cache hit rate: {rate:.1%} ({hit} hit, {miss} miss)")

    def _strict_completion_text(self, response: Any) -> str:
        choices = response.choices
        if len(choices) != 1:
            raise LLMIncompleteResponseError()
        choice = choices[0]
        text = choice.message.content
        if choice.finish_reason != "stop" or not isinstance(text, str) or not text.strip():
            raise LLMIncompleteResponseError()
        return text

    # ------------------------------------------------------------------
    # DSPy v2 interface
    # ------------------------------------------------------------------

    def basic_request(self, prompt: str, **kwargs: Any) -> str:
        """Single-turn request. DSPy v2 calls this."""
        raw_max_tokens = kwargs.pop("max_tokens", self.max_tokens)
        if self._strict_api_route:
            if type(raw_max_tokens) is not int or not 1 <= raw_max_tokens <= 2000 or kwargs.get("n", 1) != 1 or type(kwargs.get("n", 1)) is not int:
                raise ValueError("Direct DeepSeek requires one completion and 1–2000 output tokens.")
        try:
            max_tokens = int(raw_max_tokens)
        except (TypeError, ValueError) as e:
            raise ValueError(f"Invalid max_tokens value: {kwargs.get('max_tokens')}") from e
        self._validate_max_tokens(max_tokens)

        response = self._request_with_retry(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
            temperature=kwargs.pop("temperature", self.temperature),
            max_tokens=max_tokens,
            extra_body=self._extra_body,
            **kwargs,
        )
        if self._strict_api_route:
            return self._strict_completion_text(response)
        return response.choices[0].message.content or ""

    # ------------------------------------------------------------------
    # DSPy v3 interface
    # ------------------------------------------------------------------

    def __call__(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        prompt: str | None = None,
        messages: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> str | list[str]:
        """Main entry point for DSPy.

        v2 mode (use_v3_signature=False): prompt → str
        v3 mode (use_v3_signature=True):  prompt|messages → list[str]
        """
        if not self.use_v3_signature:
            if prompt is None:
                raise ValueError("prompt is required when use_v3_signature=False")
            return self.basic_request(prompt, **kwargs)

        # v3 mode
        if messages is None:
            if prompt is None:
                raise ValueError("require prompt or messages")
            messages = [{"role": "user", "content": prompt}]

        raw_n = kwargs.pop("n", 1)
        raw_max_tokens = kwargs.pop("max_tokens", self.max_tokens)
        if self._strict_api_route and (
            type(raw_n) is not int or raw_n != 1
            or type(raw_max_tokens) is not int or not 1 <= raw_max_tokens <= 2000
        ):
            raise ValueError("Direct DeepSeek requires one completion and 1–2000 output tokens.")
        try:
            requested_n = int(raw_n)
            max_tokens = int(raw_max_tokens)
        except (TypeError, ValueError) as e:
            raise ValueError(f"Invalid numeric parameter: {e}") from e
        self._validate_max_tokens(max_tokens)

        oai_messages = cast(list[ChatCompletionMessageParam], messages)
        response = self._request_with_retry(
            model=self.model,
            messages=oai_messages,
            temperature=kwargs.pop("temperature", self.temperature),
            max_tokens=max_tokens,
            n=requested_n,
            extra_body=self._extra_body,
            **kwargs,
        )

        if self._strict_api_route:
            return [self._strict_completion_text(response)]

        outputs: list[str] = []
        for choice in response.choices:
            outputs.append(choice.message.content or "")

        if not outputs:
            outputs = [""]

        if requested_n > len(outputs):
            outputs.extend([outputs[0]] * (requested_n - len(outputs)))

        return outputs


# --------------------------------------------------------------------------
# Factory helpers
# --------------------------------------------------------------------------


def create_deepseek_adapter(
    model: str = "deepseek-flash",
    api_key: str | None = None,
    api_base: str | None = None,
    **kwargs: Any,
) -> DeepSeekDSPyAdapter:
    """Create a direct DeepSeek adapter (no LiteLLM)."""
    return DeepSeekDSPyAdapter(
        model=model,
        api_key=api_key,
        api_base=api_base,
        **kwargs,
    )
