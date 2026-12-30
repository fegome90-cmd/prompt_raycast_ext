"""
Provider pricing table for LLM cost calculation.

This layer owns pricing data to keep the domain layer free from
infrastructure concerns (hexagonal architecture).

All values in ``PRICING_TABLE`` are **USD per 1,000 tokens** for each
rate entry: ``{"input": float, "output": float}`` plus an optional
``"cache_hit": float`` rate.

Original provider estimates verified 2026-07-25.
DeepSeek Flash aliases use peak estimates verified 2026-12-28, not settled charges.
No time-dependent off-peak discount is applied.
"""

# USD per 1K tokens, conservative peak estimates (DeepSeek API pricing, 2026-12-28).
_DEEPSEEK_FLASH_PEAK_RATES = {"input": 0.0003, "output": 0.0012, "cache_hit": 0.000006}

# Each provider maps model IDs to USD-per-1,000-token rate dicts.
PRICING_TABLE: dict[str, dict[str, dict[str, float]]] = {
    "anthropic": {
        "claude-haiku-4-5-20251001": {"input": 0.00008, "output": 0.00024},  # per 1K tokens
        "claude-sonnet-4-5-20250929": {"input": 0.003, "output": 0.015},
        "claude-opus-4-20250514": {"input": 0.015, "output": 0.075},
    },
    "deepseek": {
        "deepseek-chat": {"input": 0.00014, "output": 0.00028},
        "deepseek-reasoner": {"input": 0.00055, "output": 0.00219},
        "deepseek-flash": dict(_DEEPSEEK_FLASH_PEAK_RATES),
        "deepseek-v4-flash": dict(_DEEPSEEK_FLASH_PEAK_RATES),
        "deepseek-v4-flash-vision-exp": dict(_DEEPSEEK_FLASH_PEAK_RATES),
        "deepseek-v4-pro": {
            "input": 0.000435,
            "output": 0.00087,
            "cache_hit": 0.000003625,
        },
    },
    "openai": {
        "gpt-4o-mini": {"input": 0.00015, "output": 0.00060},
        "gpt-4o": {"input": 0.0025, "output": 0.01},
    },
    "gemini": {
        "gemini-2.0-flash-exp": {"input": 0.00001, "output": 0.00001},  # Approx
        "gemini-2.5-pro": {"input": 0.00125, "output": 0.005},
    },
    "ollama": {
        "default": {"input": 0.0, "output": 0.0},  # Free
    },
}

def resolve_rates(provider: str, model: str) -> dict[str, float] | None:
    """Return a fresh USD-per-1,000-token rate dict for an exact pair.

    Provider names are matched case-insensitively with surrounding whitespace
    stripped; model IDs are trimmed but matched exactly (so LiteLLM-prefixed
    IDs such as ``"deepseek/deepseek-flash"`` fail closed with ``None``).
    Only Ollama accepts an arbitrary non-empty model ID, falling back to its
    ``"default"`` row. Unknown providers or models return ``None``.
    """
    provider_key = provider.strip().lower()
    model_key = model.strip()
    provider_rates = PRICING_TABLE.get(provider_key)
    if provider_rates is None:
        return None
    if model_key in provider_rates:
        return dict(provider_rates[model_key])
    if (
        provider_key == "ollama"
        and model_key
        and "default" in provider_rates
    ):
        return dict(provider_rates["default"])
    return None


__all__ = ["PRICING_TABLE", "resolve_rates"]
