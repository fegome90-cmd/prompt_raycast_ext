"""
Provider pricing table for LLM cost calculation.

This layer owns pricing data to keep the domain layer free from
infrastructure concerns (hexagonal architecture).

Original provider estimates verified 2026-07-25.
DeepSeek Flash aliases use peak estimates verified 2026-12-28, not settled charges.
No time-dependent off-peak discount is applied.
"""

# USD per 1K tokens, conservative peak estimates (DeepSeek API pricing, 2026-12-28).
_DEEPSEEK_FLASH_PEAK_RATES = {"input": 0.0003, "output": 0.0012, "cache_hit": 0.000006}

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

__all__ = ["PRICING_TABLE"]
