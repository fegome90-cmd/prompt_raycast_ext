"""
LiteLLM DSPy Adapter (PromptImprover)

Parallel adapter to avoid impacting the HemDov production adapter.
Compatible with DSPy v3 call signatures.
"""

import os
from typing import Any

import dspy
import litellm
from pydantic import SecretStr

from hemdov.infrastructure.adapters.litellm_dspy_adapter import (
    _exception_types,
    _scrub_secret_text,
    _unwrap_key,
)


class PromptImproverLiteLLMAdapter(dspy.LM):
    """LiteLLM adapter compatible with DSPy v3 prompt/messages calls."""

    def __init__(
        self,
        model: str,
        api_base: str | None = None,
        api_key: str | SecretStr | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs,
    ) -> None:
        super().__init__(model, api_base=api_base, **kwargs)
        self.model = model
        self.api_base = api_base
        self.api_key = _unwrap_key(api_key) or os.getenv("LITELLM_API_KEY")
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.litellm = litellm
        # Never store plaintext api_key inside kwargs dict.
        self.kwargs = {
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if api_base:
            self.kwargs["api_base"] = api_base

    def __repr__(self) -> str:
        masked_key = "[REDACTED]" if self.api_key else None
        return (
            f"{type(self).__name__}(model={self.model!r}, api_base={self.api_base!r}, "
            f"api_key={masked_key!r}, temperature={self.temperature!r}, "
            f"max_tokens={self.max_tokens!r})"
        )

    def _build_params(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        params = {**self.kwargs, **kwargs}
        if self.api_key and not params.get("api_key"):
            params["api_key"] = self.api_key
        return params

    def _sanitized_error(self, exc: BaseException) -> str:
        message = _scrub_secret_text(str(exc), self.api_key)
        return f"LiteLLM request failed: {type(exc).__name__}: {message}"

    def __call__(
        self,
        prompt: str | None = None,
        messages: list[dict[str, Any]] | None = None,
        **kwargs,
    ) -> list[str]:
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


def create_ollama_adapter(
    model: str = "hf.co/mradermacher/Novaeus-Promptist-7B-Instruct-i1-GGUF:Q5_K_M",
    base_url: str = "http://localhost:11434",
    **kwargs,
) -> PromptImproverLiteLLMAdapter:
    """Create Ollama adapter for local models."""
    return PromptImproverLiteLLMAdapter(
        model=f"ollama/{model}",
        api_base=base_url,
        **kwargs,
    )


def create_gemini_adapter(
    model: str = "gemini-pro", api_key: str | SecretStr | None = None, **kwargs
) -> PromptImproverLiteLLMAdapter:
    """Create Gemini adapter."""
    return PromptImproverLiteLLMAdapter(
        model=f"gemini/{model}",
        api_key=_unwrap_key(api_key) or os.getenv("GEMINI_API_KEY"),
        **kwargs,
    )


def create_deepseek_adapter(
    model: str = "deepseek-chat", api_key: str | SecretStr | None = None, **kwargs
) -> PromptImproverLiteLLMAdapter:
    """Create DeepSeek adapter."""
    return PromptImproverLiteLLMAdapter(
        model=f"deepseek/{model}",
        api_key=_unwrap_key(api_key) or os.getenv("DEEPSEEK_API_KEY"),
        **kwargs,
    )


def create_openai_adapter(
    model: str = "gpt-4o", api_key: str | SecretStr | None = None, **kwargs
) -> PromptImproverLiteLLMAdapter:
    """Create OpenAI adapter."""
    return PromptImproverLiteLLMAdapter(
        model=f"openai/{model}",
        api_key=_unwrap_key(api_key) or os.getenv("OPENAI_API_KEY"),
        **kwargs,
    )


def create_anthropic_adapter(
    model: str = "claude-3-5-sonnet-20241022",
    api_key: str | SecretStr | None = None,
    base_url: str | None = None,
    **kwargs,
) -> PromptImproverLiteLLMAdapter:
    """Create Anthropic adapter.

    Supports Claude models via Anthropic API or Vertex AI.

    API key precedence (matches main.py):
    1. api_key parameter (explicit)
    2. ANTHROPIC_API_KEY (standard)
    3. HEMDOV_ANTHROPIC_API_KEY (project-specific fallback)

    Args:
        model: Claude model name (e.g., "claude-3-5-sonnet-20241022")
        api_key: Anthropic API key (optional, uses env vars if not provided)
        base_url: Optional custom base URL for proxies/BYOK
        **kwargs: Additional parameters (temperature, max_tokens, etc.)

    Returns:
        PromptImproverLiteLLMAdapter configured for Anthropic
    """
    resolved_api_key = (
        _unwrap_key(api_key)
        or os.getenv("ANTHROPIC_API_KEY")
        or os.getenv("HEMDOV_ANTHROPIC_API_KEY")
    )

    adapter_kwargs = {
        "model": f"anthropic/{model}",
        "api_key": resolved_api_key,
        **kwargs,
    }

    if base_url:
        adapter_kwargs["api_base"] = base_url

    return PromptImproverLiteLLMAdapter(**adapter_kwargs)
