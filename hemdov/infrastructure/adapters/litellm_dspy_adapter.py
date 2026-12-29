"""
LiteLLM DSPy Adapter

Reusable adapter for multiple LLM providers (Ollama, Gemini, DeepSeek, etc.)
Based on HemDov patterns - 100% reusable across projects.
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


def _exception_types() -> tuple[type[BaseException], ...]:
    """Complete LiteLLM 1.80.11 exception surface (24 OpenAI + 4 LiteLLM)."""
    import litellm
    import openai

    return (
        openai.OpenAIError,
        litellm.exceptions.BudgetExceededError,
        litellm.exceptions.GuardrailRaisedException,
        litellm.exceptions.BlockedPiiEntityError,
        litellm.exceptions.GuardrailInterventionNormalStringError,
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
    """

    def __init__(
        self,
        model: str,
        api_base: str | None = None,
        api_key: str | SecretStr | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs,
    ):
        super().__init__(model, api_base=api_base, **kwargs)
        self.model = model
        self.api_base = api_base
        self.api_key = _unwrap_key(api_key) or os.getenv("LITELLM_API_KEY")
        self.temperature = temperature
        self.max_tokens = max_tokens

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

    def __repr__(self) -> str:
        masked_key = "[REDACTED]" if self.api_key else None
        return (
            f"{type(self).__name__}(model={self.model!r}, api_base={self.api_base!r}, "
            f"api_key={masked_key!r}, temperature={self.temperature!r}, "
            f"max_tokens={self.max_tokens!r})"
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
        """Make a basic request to the LLM."""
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

    def __call__(self, prompt: str, **kwargs) -> str:
        """Main entry point for DSPy."""
        return self.basic_request(prompt, **kwargs)


# Factory functions for common providers
def create_ollama_adapter(
    model: str = "hf.co/mradermacher/Novaeus-Promptist-7B-Instruct-i1-GGUF:Q5_K_M",
    base_url: str = "http://localhost:11434",
    **kwargs,
) -> LiteLLMDSPyAdapter:
    """Create Ollama adapter for local models."""
    return LiteLLMDSPyAdapter(model=f"ollama/{model}", api_base=base_url, **kwargs)


def create_gemini_adapter(
    model: str = "gemini-pro", api_key: str | SecretStr | None = None, **kwargs
) -> LiteLLMDSPyAdapter:
    """Create Gemini adapter."""
    return LiteLLMDSPyAdapter(
        model=f"gemini/{model}",
        api_key=_unwrap_key(api_key) or os.getenv("GEMINI_API_KEY"),
        **kwargs,
    )


def create_deepseek_adapter(
    model: str = "deepseek-chat", api_key: str | SecretStr | None = None, **kwargs
) -> LiteLLMDSPyAdapter:
    """Create DeepSeek adapter."""
    return LiteLLMDSPyAdapter(
        model=f"deepseek/{model}",
        api_key=_unwrap_key(api_key) or os.getenv("DEEPSEEK_API_KEY"),
        **kwargs,
    )


def create_openai_adapter(
    model: str = "gpt-4o", api_key: str | SecretStr | None = None, **kwargs
) -> LiteLLMDSPyAdapter:
    """Create OpenAI adapter."""
    return LiteLLMDSPyAdapter(
        model=f"openai/{model}",
        api_key=_unwrap_key(api_key) or os.getenv("OPENAI_API_KEY"),
        **kwargs,
    )


def create_anthropic_adapter(
    model: str = "claude-3-haiku-20240307",
    api_key: str | SecretStr | None = None,
    base_url: str = "https://api.anthropic.com",
    **kwargs,
) -> LiteLLMDSPyAdapter:
    """Create Anthropic adapter."""
    return LiteLLMDSPyAdapter(
        model=f"anthropic/{model}",
        api_key=(
            _unwrap_key(api_key)
            or os.getenv("ANTHROPIC_API_KEY")
            or os.getenv("HEMDOV_ANTHROPIC_API_KEY")
        ),
        api_base=base_url,
        **kwargs,
    )
