"""
Canonical server launcher for the DSPy Prompt Improver backend.

Single source of truth for host/port binding validation and configuration
resolution. Works both as ``python -m api.launcher`` and as the delegated
entry point of ``api/main.py``.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

# Ensure repository root is importable before importing project modules.
_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import uvicorn

from hemdov.application.prompt_instructions import INSTRUCTION_VERSION
from hemdov.infrastructure.config import Settings, is_allowed_bind_host, settings
from hemdov.infrastructure.llm.profile_loader import load_profiles
from hemdov.infrastructure.llm.prompt_bundle_loader import load_prompt_bundle

logger = logging.getLogger(__name__)


def validate_server_binding(settings: Settings) -> None:
    """Fail closed on unsafe host/port bindings before any socket is opened."""
    if not (1024 <= settings.API_PORT <= 65535):
        raise ValueError(
            f"Invalid API_PORT: {settings.API_PORT}. Must be between 1024-65535."
        )
    if not is_allowed_bind_host(settings.API_HOST) and not settings.ALLOW_NON_LOOPBACK_BIND:
        raise ValueError(
            f"Refusing to bind API_HOST={settings.API_HOST!r} on a non-loopback "
            "address. Set ALLOW_NON_LOOPBACK_BIND=true to opt in explicitly."
        )
    logger.info(
        "Server binding host=%s port=%s provider=%s model=%s",
        settings.API_HOST,
        settings.API_PORT,
        settings.LLM_PROVIDER,
        settings.LLM_MODEL,
    )


def validate_engine_startup(settings: Settings) -> None:
    """Fail closed on invalid engine startup configuration before binding."""
    if settings.EXECUTION_ENGINE == "direct":
        load_profiles(settings)
        load_prompt_bundle(
            settings, expected_instruction_version=INSTRUCTION_VERSION
        )


def main(argv: list[str] | None = None) -> None:
    """Run the backend server or print the resolved non-secret configuration."""
    args = list(sys.argv[1:] if argv is None else argv)
    if "--print-resolved-config" in args:
        print(
            json.dumps(
                {
                    "host": settings.API_HOST,
                    "port": settings.API_PORT,
                    "reload": settings.API_RELOAD,
                    "provider": settings.LLM_PROVIDER,
                    "model": settings.LLM_MODEL,
                }
            )
        )
        return

    validate_server_binding(settings)
    validate_engine_startup(settings)
    uvicorn.run(
        "api.main:app",
        host=settings.API_HOST,
        port=settings.API_PORT,
        reload=settings.API_RELOAD,
    )


if __name__ == "__main__":
    main()
