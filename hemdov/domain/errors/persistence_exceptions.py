"""Domain exceptions for persistence adapter failures.

Pure standard-library module: no IO, no async orchestration, no third-party
imports.
"""

from __future__ import annotations


class PersistenceOperationError(RuntimeError):
    """Raised by repository adapters when a driver-level persistence call fails."""
