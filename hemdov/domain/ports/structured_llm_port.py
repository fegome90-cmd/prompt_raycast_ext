"""Domain port for structured LLM generation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from hemdov.domain.value_objects.model_spec import ModelSpec


@dataclass(frozen=True)
class LLMCallMetadata:
    """Metadata describing a single structured LLM call."""

    provider: str
    model: str
    profile_id: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    http_requests: int = 1


@dataclass(frozen=True)
class StructuredLLMResponse:
    """Raw structured response plus call metadata."""

    raw_text: str
    metadata: LLMCallMetadata


class StructuredLLMPort(Protocol):
    """Port implemented by LLM provider adapters."""

    @property
    def model_spec(self) -> ModelSpec: ...

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int | None = None,
    ) -> StructuredLLMResponse: ...

    async def aclose(self) -> None: ...
