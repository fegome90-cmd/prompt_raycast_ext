"""Domain exceptions for prompt bundle validation.

Pure standard-library module: no IO, no async orchestration, no third-party
imports. Messages raised by callers must stay sanitized and never echo
untrusted input values.
"""

from __future__ import annotations


class PromptBundleError(ValueError):
    """Raised when a prompt bundle or demo fails validation."""
