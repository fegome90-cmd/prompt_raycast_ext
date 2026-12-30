"""Immutable domain entity for structured prompt output from the direct engine."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from hemdov.domain.errors.llm_exceptions import LLMIncompleteResponseError
from hemdov.domain.services.prompt_response_helpers import normalize_framework

_CANONICAL_FRAMEWORKS = frozenset(
    {
        "chain-of-thought",
        "tree-of-thoughts",
        "decomposition",
        "role-playing",
        "general",
    }
)

_ARTIFACT_KEYS = (
    "improved_prompt",
    "role",
    "directive",
    "framework",
    "guardrails",
    "reasoning",
    "confidence",
)


@dataclass(frozen=True)
class PromptArtifact:
    """Validated structured prompt artifact produced by the direct engine."""

    improved_prompt: str
    role: str
    directive: str
    framework: str
    guardrails: tuple[str, ...]
    reasoning: str | None = None
    confidence: float | None = None

    def __post_init__(self) -> None:
        for field_name in ("improved_prompt", "role", "directive"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-blank string")
            object.__setattr__(self, field_name, value.strip())

        if not isinstance(self.framework, str) or self.framework not in _CANONICAL_FRAMEWORKS:
            raise ValueError("framework must be a canonical framework value")

        if not isinstance(self.guardrails, (tuple, list)):
            raise ValueError("guardrails must be a sequence of strings")
        normalized_guardrails: list[str] = []
        for item in self.guardrails:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("guardrails must contain non-blank strings")
            normalized_guardrails.append(item.strip())
        if not normalized_guardrails:
            raise ValueError("guardrails must contain at least one entry")
        object.__setattr__(self, "guardrails", tuple(normalized_guardrails))

        if self.reasoning is not None:
            if not isinstance(self.reasoning, str):
                raise ValueError("reasoning must be a string or None")
            stripped_reasoning = self.reasoning.strip()
            object.__setattr__(self, "reasoning", stripped_reasoning or None)

        if self.confidence is not None:
            if isinstance(self.confidence, bool) or not isinstance(
                self.confidence, (int, float)
            ):
                raise ValueError("confidence must be a number or None")
            if isinstance(self.confidence, int) and not (
                0 <= self.confidence <= 1
            ):
                raise ValueError("confidence must be between 0.0 and 1.0")
            try:
                confidence = float(self.confidence)
            except OverflowError:
                raise ValueError(
                    "confidence must be between 0.0 and 1.0"
                ) from None
            if not math.isfinite(confidence) or not (0.0 <= confidence <= 1.0):
                raise ValueError("confidence must be between 0.0 and 1.0")
            object.__setattr__(self, "confidence", confidence)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> PromptArtifactParseResult:
        """Parse and strictly validate a mapping payload."""
        if not isinstance(data, Mapping):
            raise LLMIncompleteResponseError()

        parsed: dict[str, Any] = {k: data[k] for k in _ARTIFACT_KEYS if k in data}

        improved_prompt = _extract_non_empty_string(parsed, "improved_prompt")
        role = _extract_non_empty_string(parsed, "role")
        directive = _extract_non_empty_string(parsed, "directive")

        framework_value = parsed.get("framework")
        if not isinstance(framework_value, str) or not framework_value.strip():
            raise LLMIncompleteResponseError()
        framework_raw = framework_value.strip()
        canonical_framework, framework_fallback_used = normalize_framework(framework_raw)

        guardrails = _extract_guardrails(parsed.get("guardrails"))
        reasoning = _extract_reasoning(parsed)
        confidence = _extract_confidence(parsed)

        artifact = cls(
            improved_prompt=improved_prompt,
            role=role,
            directive=directive,
            framework=canonical_framework,
            guardrails=guardrails,
            reasoning=reasoning,
            confidence=confidence,
        )
        return PromptArtifactParseResult(
            artifact=artifact,
            framework_raw=framework_raw,
            framework_fallback_used=framework_fallback_used,
        )

    @classmethod
    def from_json_text(cls, raw_text: str) -> PromptArtifactParseResult:
        """Parse and strictly validate a single JSON object response."""
        if not isinstance(raw_text, str):
            raise LLMIncompleteResponseError()

        try:
            parsed: Any = json.loads(raw_text.strip())
        except (json.JSONDecodeError, ValueError, RecursionError):
            raise LLMIncompleteResponseError() from None

        if not isinstance(parsed, dict):
            raise LLMIncompleteResponseError()

        return cls.from_mapping(parsed)

    def with_improved_prompt(self, text: str) -> PromptArtifact:
        """Return a copy with a stripped, non-blank ``improved_prompt``."""
        if not isinstance(text, str):
            raise ValueError("improved_prompt must be a string")
        stripped = text.strip()
        if not stripped:
            raise ValueError("improved_prompt cannot be blank")
        return replace(self, improved_prompt=stripped)


@dataclass(frozen=True)
class PromptArtifactParseResult:
    """Result of parsing raw LLM text into a validated ``PromptArtifact``."""

    artifact: PromptArtifact
    framework_raw: str
    framework_fallback_used: bool


def dspy_prediction_to_artifact(prediction: Any) -> PromptArtifactParseResult:
    """Normalize a DSPy prediction-like object or mapping into an artifact."""
    if prediction is None:
        raise LLMIncompleteResponseError()
    if isinstance(prediction, Mapping):
        return PromptArtifact.from_mapping(prediction)

    plain: dict[str, Any] = {}
    for key in _ARTIFACT_KEYS:
        if hasattr(prediction, key):
            plain[key] = getattr(prediction, key)
    return PromptArtifact.from_mapping(plain)


def _extract_non_empty_string(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise LLMIncompleteResponseError()
    stripped = value.strip()
    if not stripped:
        raise LLMIncompleteResponseError()
    return stripped


def _extract_guardrails(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        lines = (line.strip() for line in value.split("\n"))
        guardrails = tuple(line for line in lines if line)
    elif isinstance(value, list):
        items: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise LLMIncompleteResponseError()
            stripped = item.strip()
            if stripped:
                items.append(stripped)
        guardrails = tuple(items)
    else:
        raise LLMIncompleteResponseError()

    if not guardrails:
        raise LLMIncompleteResponseError()
    return guardrails


def _extract_reasoning(payload: dict[str, Any]) -> str | None:
    if "reasoning" not in payload or payload["reasoning"] is None:
        return None
    value = payload["reasoning"]
    if not isinstance(value, str):
        raise LLMIncompleteResponseError()
    stripped = value.strip()
    return stripped or None


def _extract_confidence(payload: dict[str, Any]) -> float | None:
    if "confidence" not in payload or payload["confidence"] is None:
        return None

    value = payload["confidence"]
    if isinstance(value, bool):
        raise LLMIncompleteResponseError()

    if isinstance(value, str):
        try:
            confidence = float(value.strip())
        except ValueError:
            raise LLMIncompleteResponseError() from None
    elif isinstance(value, (int, float)):
        if isinstance(value, int) and not (0 <= value <= 1):
            raise LLMIncompleteResponseError()
        try:
            confidence = float(value)
        except OverflowError:
            raise LLMIncompleteResponseError() from None
    else:
        raise LLMIncompleteResponseError()

    if not math.isfinite(confidence) or not (0.0 <= confidence <= 1.0):
        raise LLMIncompleteResponseError()
    return confidence
