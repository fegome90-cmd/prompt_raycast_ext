"""
Domain Enums - Shared enum types for the HemDov domain layer.

Centralizes enum definitions to avoid circular imports between domain modules.
"""

from __future__ import annotations

from enum import Enum


class FrameworkType(Enum):
    """Allowed framework types for prompt improvement.

    GENERAL means no specific specialized reasoning framework was selected.
    It must not be used as a silent normalization fallback for unknown values.
    """

    CHAIN_OF_THOUGHT = "chain-of-thought"
    TREE_OF_THOUGHTS = "tree-of-thoughts"
    DECOMPOSITION = "decomposition"
    ROLE_PLAYING = "role-playing"
    GENERAL = "general"

    @classmethod
    def _missing_(cls, value: str) -> FrameworkType:
        """Fuzzy normalization for LLM framework output.

        Handles common variations like:
        - "Chain-of-Thought (CoT)" → CHAIN_OF_THOUGHT
        - "tree-of-thoughts-3" → TREE_OF_THOUGHTS
        - "roleplaying" → ROLE_PLAYING
        - "General" → GENERAL
        """
        normalized = str(value).strip().lower()

        for _, member in cls._member_map_.items():
            if member.value in normalized:
                return member

        keywords = {
            "chain": cls.CHAIN_OF_THOUGHT,
            "cot": cls.CHAIN_OF_THOUGHT,
            "tree": cls.TREE_OF_THOUGHTS,
            "tot": cls.TREE_OF_THOUGHTS,
            "decomp": cls.DECOMPOSITION,
            "role": cls.ROLE_PLAYING,
            "general": cls.GENERAL,
        }
        for keyword, target in keywords.items():
            if keyword in normalized:
                return target

        return cls.CHAIN_OF_THOUGHT
