"""Domain port for prompt quality metrics calculation."""

from __future__ import annotations

from typing import Any, Protocol


class PromptMetricsCalculatorPort(Protocol):
    """Port implemented by the prompt metrics calculator."""

    def calculate_from_history(
        self,
        original_idea: str,
        context: str,
        improved_prompt: str,
        role: str,
        directive: str,
        framework: str,
        guardrails: list[str],
        backend: str,
        model: str,
        provider: str,
        latency_ms: int | None = None,
        confidence: float | None = None,
    ) -> Any: ...
