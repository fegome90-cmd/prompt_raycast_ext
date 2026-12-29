"""Immutable domain value objects for LLM model configuration."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

PROFILE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MIN_TEMPERATURE = 0.0
MAX_TEMPERATURE = 2.0
MIN_MAX_TOKENS = 1
MAX_MAX_TOKENS = 384000


class ProviderProtocol(str, Enum):
    """Wire protocol spoken by a configured LLM provider profile."""

    OPENAI_COMPATIBLE = "openai_compatible"
    OLLAMA = "ollama"


@dataclass(frozen=True)
class ModelSpec:
    """Non-secret, validated model and generation parameters."""

    profile_id: str
    provider: str
    model: str
    protocol: ProviderProtocol
    temperature: float = 0.0
    max_tokens: int = 2000
    supports_json_mode: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.profile_id, str) or not PROFILE_ID_PATTERN.fullmatch(
            self.profile_id
        ):
            raise ValueError("profile_id must match ^[a-z0-9][a-z0-9_-]{0,63}$")

        if not isinstance(self.provider, str) or not self.provider.strip():
            raise ValueError("provider must be a non-empty string")
        object.__setattr__(self, "provider", self.provider.strip().lower())

        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be a non-empty string")
        object.__setattr__(self, "model", self.model.strip())

        if not isinstance(self.protocol, ProviderProtocol):
            raise ValueError("protocol must be a ProviderProtocol")

        if isinstance(self.temperature, bool) or not isinstance(
            self.temperature, (int, float)
        ):
            raise ValueError("temperature must be a number")
        temperature = float(self.temperature)
        if not (MIN_TEMPERATURE <= temperature <= MAX_TEMPERATURE):
            raise ValueError("temperature must be between 0.0 and 2.0")
        object.__setattr__(self, "temperature", temperature)

        if type(self.max_tokens) is not int:
            raise ValueError("max_tokens must be an integer")
        if not (MIN_MAX_TOKENS <= self.max_tokens <= MAX_MAX_TOKENS):
            raise ValueError("max_tokens must be between 1 and 384000")

        if not isinstance(self.supports_json_mode, bool):
            raise ValueError("supports_json_mode must be a boolean")
