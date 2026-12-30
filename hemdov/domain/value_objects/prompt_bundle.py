"""Immutable domain value objects for validated prompt bundles.

Pure stdlib plus ``hemdov.domain.*`` only. Error messages never echo untrusted
field values.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from hemdov.domain.errors.llm_exceptions import LLMIncompleteResponseError
from hemdov.domain.errors.prompt_bundle_exceptions import PromptBundleError
from hemdov.domain.services.complexity_analyzer import ComplexityLevel

DEMO_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
BUNDLE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
PROMPT_BUNDLE_SCHEMA_VERSION = "1.0"

_DEMO_KEYS = frozenset(
    {
        "demo_id",
        "complexity",
        "original_idea",
        "context",
        "improved_prompt",
        "role",
        "directive",
        "framework",
        "guardrails",
        "reasoning",
        "confidence",
    }
)
_BUNDLE_KEYS = frozenset(
    {
        "schema_version",
        "bundle_id",
        "instruction_version",
        "source_dataset",
        "created_at",
        "demos",
        "content_sha256",
    }
)
_REQUIRED_DEMO_KEYS = _DEMO_KEYS - {"reasoning", "confidence"}


def _require_trimmed_non_empty(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value == value.strip()
        and "\n" not in value
        and "\r" not in value
    )


@dataclass(frozen=True, slots=True)
class PromptDemo:
    """Validated few-shot demo inside a ``PromptBundle``."""

    demo_id: str
    complexity: ComplexityLevel
    original_idea: str
    context: str
    improved_prompt: str
    role: str
    directive: str
    framework: str
    guardrails: tuple[str, ...]
    reasoning: str | None = None
    confidence: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.demo_id, str) or not DEMO_ID_RE.fullmatch(self.demo_id):
            raise PromptBundleError("PromptDemo demo_id is invalid")
        if not isinstance(self.complexity, ComplexityLevel):
            raise PromptBundleError("PromptDemo complexity is invalid")
        if not isinstance(self.original_idea, str) or not self.original_idea.strip():
            raise PromptBundleError("PromptDemo original_idea must be non-blank")
        if not isinstance(self.context, str):
            raise PromptBundleError("PromptDemo context must be a string")

        # Local import avoids a domain-layer circular import between
        # ``hemdov.domain.services`` and ``hemdov.domain.value_objects``.
        from hemdov.domain.entities.prompt_artifact import PromptArtifact

        try:
            artifact = PromptArtifact(
                improved_prompt=self.improved_prompt,
                role=self.role,
                directive=self.directive,
                framework=self.framework,
                guardrails=self.guardrails,
                reasoning=self.reasoning,
                confidence=self.confidence,
            )
        except (
            ValueError,
            TypeError,
            OverflowError,
            LLMIncompleteResponseError,
        ):
            raise PromptBundleError("PromptDemo artifact fields are invalid") from None

        object.__setattr__(self, "original_idea", self.original_idea.strip())
        object.__setattr__(self, "improved_prompt", artifact.improved_prompt)
        object.__setattr__(self, "role", artifact.role)
        object.__setattr__(self, "directive", artifact.directive)
        object.__setattr__(self, "framework", artifact.framework)
        object.__setattr__(self, "guardrails", artifact.guardrails)
        object.__setattr__(self, "reasoning", artifact.reasoning)
        object.__setattr__(self, "confidence", artifact.confidence)

    def to_canonical_dict(self) -> dict[str, Any]:
        """Exact 11-key canonical representation used for hashing and storage."""
        return {
            "demo_id": self.demo_id,
            "complexity": self.complexity.value,
            "original_idea": self.original_idea,
            "context": self.context,
            "improved_prompt": self.improved_prompt,
            "role": self.role,
            "directive": self.directive,
            "framework": self.framework,
            "guardrails": list(self.guardrails),
            "reasoning": self.reasoning,
            "confidence": self.confidence,
        }

    def to_example_payload(self) -> dict[str, Any]:
        """LLM output example payload, omitting absent optional fields."""
        payload: dict[str, Any] = {
            "improved_prompt": self.improved_prompt,
            "role": self.role,
            "directive": self.directive,
            "framework": self.framework,
            "guardrails": list(self.guardrails),
        }
        if self.reasoning is not None:
            payload["reasoning"] = self.reasoning
        if self.confidence is not None:
            payload["confidence"] = self.confidence
        return payload

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PromptDemo:
        """Strictly parse a demo from a mapping."""
        if not isinstance(data, Mapping):
            raise PromptBundleError("PromptDemo must be a mapping")

        keys = set(data.keys())
        if not _REQUIRED_DEMO_KEYS.issubset(keys):
            raise PromptBundleError("PromptDemo is missing required keys")
        if keys - _DEMO_KEYS:
            raise PromptBundleError("PromptDemo contains unexpected keys")

        raw_complexity = data["complexity"]
        if not isinstance(raw_complexity, str):
            raise PromptBundleError("PromptDemo complexity is invalid")
        try:
            complexity = ComplexityLevel(raw_complexity)
        except ValueError:
            raise PromptBundleError("PromptDemo complexity is invalid") from None

        try:
            return cls(
                demo_id=data["demo_id"],
                complexity=complexity,
                original_idea=data["original_idea"],
                context=data["context"],
                improved_prompt=data["improved_prompt"],
                role=data["role"],
                directive=data["directive"],
                framework=data["framework"],
                guardrails=data["guardrails"],
                reasoning=data.get("reasoning"),
                confidence=data.get("confidence"),
            )
        except PromptBundleError:
            raise
        except (KeyError, TypeError, ValueError):
            raise PromptBundleError("PromptDemo fields are invalid") from None


@dataclass(frozen=True, slots=True)
class PromptBundle:
    """Hash-sealed immutable bundle of validated demos."""

    schema_version: str
    bundle_id: str
    instruction_version: str
    source_dataset: str
    created_at: str
    demos: tuple[PromptDemo, ...]
    content_sha256: str

    @classmethod
    def compute_content_sha256(
        cls,
        *,
        schema_version: str,
        bundle_id: str,
        instruction_version: str,
        source_dataset: str,
        created_at: str,
        demos: tuple[PromptDemo, ...],
    ) -> str:
        """Compute SHA-256 hex over canonical compact UTF-8 JSON content."""
        payload = {
            "schema_version": schema_version,
            "bundle_id": bundle_id,
            "instruction_version": instruction_version,
            "source_dataset": source_dataset,
            "created_at": created_at,
            "demos": [demo.to_canonical_dict() for demo in demos],
        }
        canonical = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def __post_init__(self) -> None:
        if self.schema_version != PROMPT_BUNDLE_SCHEMA_VERSION:
            raise PromptBundleError("PromptBundle schema_version is unsupported")
        if not isinstance(self.bundle_id, str) or not BUNDLE_ID_RE.fullmatch(
            self.bundle_id
        ):
            raise PromptBundleError("PromptBundle bundle_id is invalid")
        if not _require_trimmed_non_empty(self.instruction_version):
            raise PromptBundleError("PromptBundle instruction_version is invalid")
        if not _require_trimmed_non_empty(self.source_dataset):
            raise PromptBundleError("PromptBundle source_dataset is invalid")
        if not _require_trimmed_non_empty(self.created_at):
            raise PromptBundleError("PromptBundle created_at is invalid")
        if not isinstance(self.demos, tuple):
            raise PromptBundleError("PromptBundle demos must be a tuple")
        if not self.demos:
            raise PromptBundleError("PromptBundle must contain at least one demo")
        if not all(isinstance(demo, PromptDemo) for demo in self.demos):
            raise PromptBundleError("PromptBundle demos must be PromptDemo instances")
        if len({demo.demo_id for demo in self.demos}) != len(self.demos):
            raise PromptBundleError("PromptBundle demo_ids must be unique")
        if not isinstance(self.content_sha256, str) or not SHA256_HEX_RE.fullmatch(
            self.content_sha256
        ):
            raise PromptBundleError("PromptBundle content_sha256 is invalid")

        expected = self.compute_content_sha256(
            schema_version=self.schema_version,
            bundle_id=self.bundle_id,
            instruction_version=self.instruction_version,
            source_dataset=self.source_dataset,
            created_at=self.created_at,
            demos=self.demos,
        )
        if not hmac.compare_digest(self.content_sha256, expected):
            raise PromptBundleError("PromptBundle content_sha256 mismatch")

    def select_demos(
        self, complexity: ComplexityLevel, *, max_demos: int = 2
    ) -> tuple[PromptDemo, ...]:
        """Select up to ``max_demos`` demos for the requested complexity."""
        if not isinstance(complexity, ComplexityLevel):
            raise PromptBundleError("complexity must be a ComplexityLevel")
        if type(max_demos) is not int or max_demos < 0:
            raise PromptBundleError("max_demos must be a non-negative integer")
        if max_demos == 0:
            return ()

        selected = [demo for demo in self.demos if demo.complexity is complexity]
        if complexity is ComplexityLevel.COMPLEX and len(selected) < max_demos:
            selected.extend(
                demo
                for demo in self.demos
                if demo.complexity is ComplexityLevel.MODERATE
            )
        return tuple(selected[:max_demos])

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PromptBundle:
        """Strictly parse a bundle from a mapping."""
        if not isinstance(data, Mapping):
            raise PromptBundleError("PromptBundle must be a mapping")
        if set(data.keys()) != _BUNDLE_KEYS:
            raise PromptBundleError("PromptBundle keys do not match schema")

        try:
            raw_demos = data["demos"]
            if not isinstance(raw_demos, (list, tuple)):
                raise PromptBundleError("PromptBundle demos must be a sequence")
            demos = tuple(PromptDemo.from_dict(item) for item in raw_demos)
            return cls(
                schema_version=data["schema_version"],
                bundle_id=data["bundle_id"],
                instruction_version=data["instruction_version"],
                source_dataset=data["source_dataset"],
                created_at=data["created_at"],
                demos=demos,
                content_sha256=data["content_sha256"],
            )
        except PromptBundleError:
            raise
        except (KeyError, TypeError, ValueError):
            raise PromptBundleError("PromptBundle fields are invalid") from None

    def to_dict(self) -> dict[str, Any]:
        """Exact 7-key representation matching ``from_dict``."""
        return {
            "schema_version": self.schema_version,
            "bundle_id": self.bundle_id,
            "instruction_version": self.instruction_version,
            "source_dataset": self.source_dataset,
            "created_at": self.created_at,
            "demos": [demo.to_canonical_dict() for demo in self.demos],
            "content_sha256": self.content_sha256,
        }
