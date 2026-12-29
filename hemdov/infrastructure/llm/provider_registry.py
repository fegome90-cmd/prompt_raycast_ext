"""Provider registry implementing ``LLMRegistryPort``."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx

from hemdov.domain.ports.llm_registry_port import ProfileSummary
from hemdov.domain.ports.structured_llm_port import StructuredLLMPort
from hemdov.domain.value_objects.model_spec import ProviderProtocol
from hemdov.infrastructure.llm.ollama_adapter import OllamaAdapter
from hemdov.infrastructure.llm.openai_compatible_adapter import OpenAICompatibleAdapter
from hemdov.infrastructure.llm.profile_loader import (
    LoadedProfiles,
    ProviderProfileConfig,
)

TransportFactory = Callable[
    [ProviderProfileConfig], httpx.AsyncBaseTransport | None
]


class ProviderRegistry:
    """Resolve profiles to summaries and lazily selected adapters."""

    def __init__(
        self,
        loaded: LoadedProfiles,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        self._default_profile_id = loaded.default_profile_id
        self._profiles: dict[str, ProviderProfileConfig] = {}
        self._summaries: list[ProfileSummary] = []
        self._adapters: dict[str, StructuredLLMPort] = {}

        for profile in loaded.profiles:
            profile_id = profile.spec.profile_id
            self._profiles[profile_id] = profile
            is_default = profile_id == self._default_profile_id
            self._summaries.append(
                ProfileSummary(
                    profile_id=profile_id,
                    provider=profile.spec.provider,
                    model=profile.spec.model,
                    protocol=profile.spec.protocol,
                    available=profile.available,
                    is_default=is_default,
                )
            )
            if not profile.available:
                continue
            transport = (
                transport_factory(profile)
                if transport_factory is not None
                else None
            )
            self._adapters[profile_id] = self._build_adapter(profile, transport)

    @staticmethod
    def _build_adapter(
        profile: ProviderProfileConfig,
        transport: httpx.AsyncBaseTransport | None,
    ) -> StructuredLLMPort:
        if profile.spec.protocol is ProviderProtocol.OLLAMA:
            return OllamaAdapter(profile, transport=transport)
        if profile.spec.protocol is ProviderProtocol.OPENAI_COMPATIBLE:
            return OpenAICompatibleAdapter(profile, transport=transport)
        raise ValueError(f"Unsupported protocol: {profile.spec.protocol}")

    @property
    def default_profile_id(self) -> str | None:
        return self._default_profile_id

    def has_profile(self, profile_id: str) -> bool:
        return profile_id in self._profiles

    def get_default_summary(self) -> ProfileSummary | None:
        if self._default_profile_id is None:
            return None
        for summary in self._summaries:
            if summary.profile_id == self._default_profile_id:
                return summary
        return None

    def get_adapter(self, profile_id: str) -> StructuredLLMPort | None:
        if profile_id not in self._profiles:
            raise KeyError(profile_id)
        return self._adapters.get(profile_id)

    def list_profiles(self) -> tuple[ProfileSummary, ...]:
        return tuple(self._summaries)

    def is_default_available(self) -> bool:
        summary = self.get_default_summary()
        return bool(summary is not None and summary.available)

    def is_any_available(self) -> bool:
        return any(summary.available for summary in self._summaries)

    async def aclose(self) -> None:
        if self._adapters:
            await asyncio.gather(
                *(adapter.aclose() for adapter in self._adapters.values())
            )
