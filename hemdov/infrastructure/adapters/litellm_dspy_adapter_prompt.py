"""
LiteLLM DSPy Adapter (PromptImprover)

Backward-compatible wrapper that delegates to the unified LiteLLMDSPyAdapter
with DSPy v3 signature enabled.

Previously a parallel adapter to avoid impacting the HemDov production adapter.
Now delegates to the unified adapter with use_v3_signature=True.
"""

import os

from hemdov.infrastructure.adapters.litellm_dspy_adapter import (
    LiteLLMDSPyAdapter,
)


class PromptImproverLiteLLMAdapter(LiteLLMDSPyAdapter):
    """LiteLLM adapter with DSPy v3 prompt/messages calls enabled.

    Thin subclass of LiteLLMDSPyAdapter with use_v3_signature=True.
    Compatible with DSPy v3 call signatures.
    """

    def __init__(
        self,
        model: str,
        api_base: str | None = None,
        api_key: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs,
    ) -> None:
        super().__init__(
            model=model,
            api_base=api_base,
            api_key=api_key or os.getenv("LITELLM_API_KEY"),
            temperature=temperature,
            max_tokens=max_tokens,
            use_v3_signature=True,
            **kwargs,
        )


# Factory functions for common providers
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
    model: str = "gemini-pro", api_key: str | None = None, **kwargs
) -> PromptImproverLiteLLMAdapter:
    """Create Gemini adapter."""
    return PromptImproverLiteLLMAdapter(
        model=f"gemini/{model}",
        api_key=api_key or os.getenv("GEMINI_API_KEY"),
        **kwargs,
    )


def create_deepseek_adapter(
    model: str = "deepseek-chat", api_key: str | None = None, api_base: str | None = None, **kwargs
) -> PromptImproverLiteLLMAdapter:
    """Create DeepSeek adapter.

    Args:
        model: Model name (e.g. deepseek-v4-flash, deepseek-chat)
        api_key: DeepSeek API key (falls back to DEEPSEEK_API_KEY env)
        api_base: API base URL (falls back to DEEPSEEK_API_BASE env,
                  then to https://api.deepseek.com)
        **kwargs: Additional params passed to PromptImproverLiteLLMAdapter
    """
    resolved_api_base = api_base or os.getenv("DEEPSEEK_API_BASE") or "https://api.deepseek.com"

    # DeepSeek V4 enables thinking mode by default, generating hidden
    # reasoning tokens that are billed but not visible in the response.
    # Disable it unless the caller explicitly opts in.
    extra_body = kwargs.pop("extra_body", None)
    if extra_body is None and "v4" in model:
        extra_body = {"thinking": {"type": "disabled"}}

    return PromptImproverLiteLLMAdapter(
        model=f"deepseek/{model}",
        api_key=api_key or os.getenv("DEEPSEEK_API_KEY"),
        api_base=resolved_api_base,
        extra_body=extra_body,
        **kwargs,
    )


def create_openai_adapter(
    model: str = "gpt-4o", api_key: str | None = None, **kwargs
) -> PromptImproverLiteLLMAdapter:
    """Create OpenAI adapter."""
    return PromptImproverLiteLLMAdapter(
        model=f"openai/{model}",
        api_key=api_key or os.getenv("OPENAI_API_KEY"),
        **kwargs,
    )


def create_anthropic_adapter(
    model: str = "claude-3-5-sonnet-20241022",
    api_key: str | None = None,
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
        api_key or os.getenv("ANTHROPIC_API_KEY") or os.getenv("HEMDOV_ANTHROPIC_API_KEY")
    )

    adapter_kwargs = {
        "model": f"anthropic/{model}",
        "api_key": resolved_api_key,
        **kwargs,
    }

    if base_url:
        adapter_kwargs["api_base"] = base_url

    return PromptImproverLiteLLMAdapter(**adapter_kwargs)
