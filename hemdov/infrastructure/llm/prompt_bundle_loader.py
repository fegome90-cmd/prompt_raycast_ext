"""Hardened prompt bundle loader for the direct LLM engine.

The loader performs fail-closed filesystem access (regular files only, no
symlink traversal, bounded size, optional raw-file SHA-256 pinning) before
parsing JSON with duplicate-key rejection and delegating strict schema
validation to the domain ``PromptBundle`` value object. Error messages never
echo file contents or untrusted values.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hemdov.domain.errors import PromptBundleError
from hemdov.domain.value_objects import PromptBundle, SHA256_HEX_RE
from hemdov.infrastructure.config import Settings

MAX_BUNDLE_BYTES = 2 * 1024 * 1024
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, rejecting any duplicate key at any nesting level."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PromptBundleError("Duplicate JSON key in prompt bundle")
        result[key] = value
    return result


@dataclass(frozen=True, slots=True)
class LoadedPromptBundle:
    """Validated bundle paired with the raw file SHA-256 digest."""

    bundle: PromptBundle
    file_sha256: str


def load_prompt_bundle(
    settings: Settings,
    *,
    expected_instruction_version: str | None = None,
) -> LoadedPromptBundle | None:
    """Load and validate a prompt bundle from configured settings.

    Returns ``None`` when ``PROMPT_BUNDLE_PATH`` is unset/blank and no SHA pin
    is configured. Raises sanitized ``PromptBundleError`` on any configuration,
    filesystem, JSON or schema violation.
    """
    raw_path = (settings.PROMPT_BUNDLE_PATH or "").strip()
    raw_sha = (settings.PROMPT_BUNDLE_SHA256 or "").strip().lower()

    if not raw_path:
        if raw_sha:
            raise PromptBundleError(
                "PROMPT_BUNDLE_SHA256 cannot be set without PROMPT_BUNDLE_PATH"
            )
        return None

    if raw_sha and not SHA256_HEX_RE.fullmatch(raw_sha):
        raise PromptBundleError(
            "PROMPT_BUNDLE_SHA256 must be a 64-character hex SHA-256 digest"
        )

    candidate = Path(raw_path)
    target = candidate if candidate.is_absolute() else _REPO_ROOT / raw_path

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(str(target), flags)
    except OSError:
        raise PromptBundleError(
            "Prompt bundle file is missing or unreadable"
        ) from None

    try:
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise PromptBundleError(
                    "PROMPT_BUNDLE_PATH must be a regular file"
                )
            if st.st_size > MAX_BUNDLE_BYTES:
                raise PromptBundleError("Prompt bundle exceeds maximum size")
            with os.fdopen(fd, "rb") as fh:
                fd = -1
                raw_bytes = fh.read(MAX_BUNDLE_BYTES + 1)
        except OSError:
            raise PromptBundleError(
                "Prompt bundle file is missing or unreadable"
            ) from None
    finally:
        if fd >= 0:
            os.close(fd)

    if len(raw_bytes) > MAX_BUNDLE_BYTES:
        raise PromptBundleError("Prompt bundle exceeds maximum size")

    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    if raw_sha and not hmac.compare_digest(file_sha256, raw_sha):
        raise PromptBundleError("PROMPT_BUNDLE_SHA256 mismatch")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise PromptBundleError("Prompt bundle is not valid UTF-8") from None

    try:
        parsed = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except PromptBundleError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError):
        raise PromptBundleError("Prompt bundle is not valid JSON") from None

    bundle = PromptBundle.from_dict(parsed)

    if (
        expected_instruction_version is not None
        and bundle.instruction_version != expected_instruction_version
    ):
        raise PromptBundleError("PromptBundle instruction_version mismatch")

    return LoadedPromptBundle(bundle=bundle, file_sha256=file_sha256)
