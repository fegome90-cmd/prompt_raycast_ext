"""Pure response normalization helpers shared by API and application layers."""

from __future__ import annotations

import hashlib
import uuid

TRUNCATION_THRESHOLD_RATIO = 0.7

_VALID_FRAMEWORKS = frozenset(
    {
        "chain-of-thought",
        "tree-of-thoughts",
        "decomposition",
        "role-playing",
        "general",
    }
)


def normalize_framework(framework_raw: str) -> tuple[str, bool]:
    """Normalize a raw framework label to a canonical value.

    Returns ``(framework, used_fallback)`` where ``used_fallback`` is ``True``
    only when heuristic matching fails and the safe default is used.
    """
    normalized = framework_raw.strip().lower()
    if normalized in _VALID_FRAMEWORKS:
        return normalized, False

    if "decomp" in normalized:
        return "decomposition", False
    if "chain" in normalized or "cot" in normalized:
        return "chain-of-thought", False
    if "tree" in normalized or "tot" in normalized:
        return "tree-of-thoughts", False
    if "role" in normalized:
        return "role-playing", False
    if "general" in normalized:
        return "general", False

    return "decomposition", True


def classify_intent(idea: str, context: str) -> str:
    """Classify request intent using ordered keyword heuristics."""
    combined = f"{idea} {context}".lower()

    if any(kw in combined for kw in ("bug", "fix", "debug", "error", "issue", "fail")):
        return "DEBUG"
    if any(kw in combined for kw in ("refactor", "rewrite", "clean", "improve code")):
        return "REFACTOR"
    if any(kw in combined for kw in ("explain", "how does", "describe", "what is")):
        return "EXPLAIN"
    return "GENERATE"


def generate_stable_prompt_id(idea: str, context: str, mode: str) -> str:
    """Generate a stable UUID-derived prompt ID from request content."""
    content = f"{idea}|{context}|{mode}"
    hash_obj = hashlib.sha256(content.encode())
    return str(uuid.UUID(bytes=hash_obj.digest()[:16]))


def truncate_improved_prompt(
    text: str, max_length: int, *, add_suffix: bool
) -> str:
    """Truncate text at a sentence/newline boundary when past the 70% threshold."""
    if len(text) <= max_length:
        return text

    truncated = text[:max_length]
    threshold = int(max_length * TRUNCATION_THRESHOLD_RATIO)

    last_period = truncated.rfind(".")
    if last_period > threshold:
        return truncated[: last_period + 1]

    last_newline = truncated.rfind("\n")
    if last_newline > threshold:
        return truncated[:last_newline]

    return truncated + ("..." if add_suffix else "")
