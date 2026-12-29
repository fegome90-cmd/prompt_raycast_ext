"""Domain port for the configured LLM provider profile registry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from hemdov.domain.ports.structured_llm_port import StructuredLLMPort
from hemdov.domain.value_objects.model_spec import ProviderProtocol


@dataclass(frozen=True)
class ProfileSummary:
    """Non-secret summary of a configured provider profile."""

    profile_id: str
    provider: str
    model: str
    protocol: ProviderProtocol
    available: bool
    is_default: bool


class LLMRegistryPort(Protocol):
    """Port exposing profile lookup, availability and adapter resolution."""

    @property
    def default_profile_id(self) -> str | None: ...

    def has_profile(self, profile_id: str) -> bool: ...

    def get_default_summary(self) -> ProfileSummary | None: ...

    def get_adapter(self, profile_id: str) -> StructuredLLMPort | None: ...

    def list_profiles(self) -> tuple[ProfileSummary, ...]: ...

    def is_default_available(self) -> bool: ...

    def is_any_available(self) -> bool: ...

    async def aclose(self) -> None: ...
