"""
LiteLLM DSPy Adapter

Reusable adapter for multiple LLM providers (Ollama, Gemini, DeepSeek, etc.)
Based on HemDov patterns - 100% reusable across projects.

Supports:
- DSPy v2: basic_request(prompt) -> str, __call__(prompt) -> str
- DSPy v3: __call__(prompt, messages, **kwargs) -> list[str] with n support
"""

import os
import re
from typing import Any

import dspy
from pydantic import SecretStr

_SECRET_PATTERNS = (
    (re.compile(r"sk-[A-Za-z0-9_-]+"), "[REDACTED]"),
    (re.compile(r"lsv2_[A-Za-z0-9_-]+"), "[REDACTED]"),
    (re.compile(r"(?i)(Bearer\s+)\S+"), r"\1[REDACTED]"),
)


def _unwrap_key(value: Any) -> str | None:
    """Unwrap a secret value (SecretStr/str/None) into plaintext str | None."""
    if value is None:
        return None
    if isinstance(value, SecretStr):
        value = value.get_secret_value()
    if isinstance(value, str):
        return value or None
    if value:
        return str(value)
    return None


def _scrub_secret_text(text: str, secret: str | None = None) -> str:
    """Remove provider key patterns and the exact adapter key from text."""
    scrubbed = text
    if secret:
        scrubbed = scrubbed.replace(secret, "[REDACTED]")
    for pattern, replacement in _SECRET_PATTERNS:
        scrubbed = pattern.sub(replacement, scrubbed)
    return scrubbed


def _optional_litellm_exception(name: str) -> tuple[type[Exception], ...]:
    """Return a LiteLLM exception class when present and safe to catch."""
    import litellm

    exc_type = getattr(litellm.exceptions, name, None)
    if isinstance(exc_type, type) and issubclass(exc_type, Exception):
        return (exc_type,)
    return ()


def _exception_types() -> tuple[type[Exception], ...]:
    """Multi-version LiteLLM exception surface plus OpenAI and transport errors.

    LiteLLM moved guardrail and response-routing exceptions between releases;
    optional lookups keep the adapter catching the full direct-exception surface
    across supported LiteLLM versions without catching ``BaseException``.
    """
    import litellm
    import openai

    return (
        openai.OpenAIError,
        litellm.exceptions.BudgetExceededError,
        litellm.exceptions.GuardrailRaisedException,
        litellm.exceptions.BlockedPiiEntityError,
        *_optional_litellm_exception("GuardrailInterventionNormalStringError"),
        *_optional_litellm_exception("ModifyResponseException"),
        *_optional_litellm_exception("SensitiveDataRouteException"),
        ConnectionError,
        TimeoutError,
        ValueError,
        RuntimeError,
    )


class LiteLLMDSPyAdapter(dspy.LM):
    """
    DSPy adapter for LiteLLM - unified interface to multiple LLM providers.

    Supports:
    - Ollama (local models)
    - Gemini (Google)
    - DeepSeek (API)
    - OpenAI (API)
    - And any other LiteLLM-supported provider

    Use use_v3_signature=True for DSPy v3 compatibility (messages param, list[str] return).
    """

    def __init__(
        self,
        model: str,
        api_base: str | None = None,
        api_key: str | SecretStr | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        use_v3_signature: bool = False,
        **kwargs,
    ):
        super().__init__(model, api_base=api_base, **kwargs)
        self.model = model
        self.api_base = api_base
        self.api_key = _unwrap_key(api_key) or os.getenv("LITELLM_API_KEY")
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.use_v3_signature = use_v3_signature

        # Configure LiteLLM
        import litellm

        self.litellm = litellm

        # Set default parameters (never store plaintext api_key here)
        self.default_params = {
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        if api_base:
            self.default_params["api_base"] = api_base

        # Extract extra_body from kwargs for provider-specific controls
        # (e.g., DeepSeek thinking mode), independently of api_key presence.
        extra_body = kwargs.pop("extra_body", None)
        if extra_body is not None:
            self.default_params["extra_body"] = extra_body

    def __repr__(self) -> str:
        masked_key = "[REDACTED]" if self.api_key else None
        return (
            f"{type(self).__name__}(model={self.model!r}, api_base={self.api_base!r}, "
            f"api_key={masked_key!r}, temperature={self.temperature!r}, "
            f"max_tokens={self.max_tokens!r}, use_v3_signature={self.use_v3_signature!r})"
        )

    def _build_params(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        params = {**self.default_params, **kwargs}
        if self.api_key and not params.get("api_key"):
            params["api_key"] = self.api_key
        return params

    def _sanitized_error(self, exc: BaseException) -> str:
        message = _scrub_secret_text(str(exc), self.api_key)
        return f"LiteLLM request failed: {type(exc).__name__}: {message}"

    def basic_request(self, prompt: str, **kwargs) -> str:
        """Make a basic request to the LLM. Compatible with DSPy v2."""
        try:
            # Merge with default params and inject api_key at call time only
            params = self._build_params(kwargs)

            # Call LiteLLM
            response = self.litellm.completion(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                **params,
            )

            return response.choices[0].message.content

        except _exception_types() as exc:
            raise RuntimeError(self._sanitized_error(exc)) from None

    def __call__(
        self,
        prompt: str | None = None,
        messages: list[dict[str, Any]] | None = None,
        **kwargs,
    ) -> str | list[str]:
        """
        Main entry point for DSPy.

        When use_v3_signature=False (default):
            - Accepts prompt: str
            - Delegates to basic_request()
            - Returns str

        When use_v3_signature=True:
            - Accepts prompt: str | None or messages: list[dict] | None
            - Supports n parameter for multiple completions
            - Returns list[str]
        """
        if not self.use_v3_signature:
            # DSPy v2 behavior: prompt is required, return single string
            if prompt is None:
                raise ValueError("prompt is required when use_v3_signature=False")
            return self.basic_request(prompt, **kwargs)

        # DSPy v3 behavior: support prompt or messages, return list[str]
        if messages is None:
            if prompt is None:
                raise ValueError("LiteLLM adapter requires prompt or messages")
            messages = [{"role": "user", "content": prompt}]

        params = self._build_params(kwargs)
        requested_n = int(params.pop("n", 1))

        try:
            response = self.litellm.completion(
                model=self.model,
                messages=messages,
                **params,
            )
        except _exception_types() as exc:
            raise RuntimeError(self._sanitized_error(exc)) from None

        outputs: list[str] = []
        for choice in response.choices:
            if hasattr(choice, "message"):
                outputs.append(choice.message.content)
            else:
                outputs.append(choice["text"])

        if not outputs:
            outputs = [""]

        if requested_n > len(outputs):
            outputs.extend([outputs[0]] * (requested_n - len(outputs)))

        return outputs


# Factory functions for common providers
def create_ollama_adapter(
    model: str = "hf.co/mradermacher/Novaeus-Promptist-7B-Instruct-i1-GGUF:Q5_K_M",
    base_url: str = "http://localhost:11434",
    **kwargs,
) -> LiteLLMDSPyAdapter:
    """Create Ollama adapter for local models."""
    return LiteLLMDSPyAdapter(model=f"ollama/{model}", api_base=base_url, **kwargs)


def create_gemini_adapter(
    model: str = "gemini-pro", api_key: str | None = None, **kwargs
) -> LiteLLMDSPyAdapter:
    """Create Gemini adapter."""
    return LiteLLMDSPyAdapter(
        model=f"gemini/{model}",
        api_key=api_key or os.getenv("GEMINI_API_KEY"),
        **kwargs,
    )


def create_deepseek_adapter(
    model: str = "deepseek-chat",
    api_key: str | None = None,
    api_base: str | None = None,
    **kwargs,
) -> LiteLLMDSPyAdapter:
    """Create DeepSeek adapter.

    Args:
        model: Model name (e.g. deepseek-v4-flash, deepseek-chat)
        api_key: DeepSeek API key (falls back to DEEPSEEK_API_KEY env)
        api_base: API base URL (falls back to DEEPSEEK_API_BASE env,
                  then to https://api.deepseek.com)
        **kwargs: Additional params passed to LiteLLMDSPyAdapter
    """
    resolved_api_base = api_base or os.getenv("DEEPSEEK_API_BASE") or "https://api.deepseek.com"

    # DeepSeek V4 enables thinking mode by default, generating hidden
    # reasoning tokens that are billed but not visible in the response.
    # Disable it unless the caller explicitly opts in.
    extra_body = kwargs.pop("extra_body", None)
    if extra_body is None and "v4" in model:
        extra_body = {"thinking": {"type": "disabled"}}

    return LiteLLMDSPyAdapter(
        model=f"deepseek/{model}",
        api_key=api_key or os.getenv("DEEPSEEK_API_KEY"),
        api_base=resolved_api_base,
        extra_body=extra_body,
        **kwargs,
    )


def create_openai_adapter(
    model: str = "gpt-4o", api_key: str | None = None, **kwargs
) -> LiteLLMDSPyAdapter:
    """Create OpenAI adapter."""
    return LiteLLMDSPyAdapter(
        model=f"openai/{model}",
        api_key=api_key or os.getenv("OPENAI_API_KEY"),
        **kwargs,
    )


def create_anthropic_adapter(
    model: str = "claude-3-haiku-20240307",
    api_key: str | None = None,
    base_url: str = "https://api.anthropic.com",
    **kwargs,
) -> LiteLLMDSPyAdapter:
    """Create Anthropic adapter."""
    return LiteLLMDSPyAdapter(
        model=f"anthropic/{model}",
        api_key=api_key or os.getenv("ANTHROPIC_API_KEY") or os.getenv("HEMDOV_ANTHROPIC_API_KEY"),
        api_base=base_url,
        **kwargs,
    )
