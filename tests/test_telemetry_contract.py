"""Offline OpenTelemetry API and lifespan/exception contract tests.

All tests are offline and never read a ``.env`` file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault("HEMDOV_DISABLE_DOTENV", "1")
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_TELEMETRY", "False")

import pytest
from fastapi import FastAPI
from fastapi.telemetry._asgi import ExceptionTelemetryMiddleware
from fastapi.testclient import TestClient

import api.main as main_module
from api.main import app
from api.rate_limiter import limiter
from hemdov.infrastructure.config import settings
from hemdov.interfaces import container

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_STATE_ATTRS = (
    "legacy_available",
    "execution_engine",
    "provider_registry",
    "inference_circuit_breaker",
    "persistence_circuit_breaker",
    "improve_prompt_use_case",
    "nlac_available",
    "provider_auth_status",
)

_ZERO_EXPORT_SCRIPT = r"""
import json
import socket
import sys

attempts = []

def _blocked_connect(self, address):
    attempts.append(["socket.connect", str(address)])
    raise RuntimeError(f"outbound network blocked: {address}")

def _blocked_connect_ex(self, address):
    attempts.append(["socket.connect_ex", str(address)])
    raise RuntimeError(f"outbound network blocked: {address}")

def _blocked_create_connection(address, *args, **kwargs):
    attempts.append(["socket.create_connection", str(address)])
    raise RuntimeError(f"outbound network blocked: {address}")

socket.socket.connect = _blocked_connect
socket.socket.connect_ex = _blocked_connect_ex
socket.create_connection = _blocked_create_connection

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.main import app

client = TestClient(app)
health = client.get("/health")
invalid = client.get("/api/v1/history/?limit=0")

isolated = FastAPI()

@isolated.get("/boom")
async def boom():
    raise RuntimeError("unhandled failure")

with TestClient(isolated, raise_server_exceptions=False) as isolated_client:
    failure = isolated_client.get("/boom")

sdk_modules = sorted(
    name
    for name in sys.modules
    if name == "opentelemetry.sdk"
    or name.startswith("opentelemetry.sdk.")
    or name == "opentelemetry.exporter"
    or name.startswith("opentelemetry.exporter.")
)

assert health.status_code == 200, health.status_code
assert invalid.status_code == 400, invalid.status_code
assert failure.status_code == 500, failure.status_code
assert attempts == [], attempts
assert sdk_modules == [], sdk_modules

print(
    json.dumps(
        {
            "health_status": health.status_code,
            "invalid_status": invalid.status_code,
            "failure_status": failure.status_code,
            "attempts": attempts,
            "sdk_modules": sdk_modules,
        }
    )
)
"""


@pytest.fixture(autouse=True)
def isolate_runtime(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Isolate rate limiter, app state, settings engine and module LM state."""
    limiter.reset()
    for attr in _STATE_ATTRS:
        monkeypatch.setattr(app.state, attr, getattr(app.state, attr))
    monkeypatch.setattr(main_module, "lm", main_module.lm)
    monkeypatch.setattr(settings, "EXECUTION_ENGINE", settings.EXECUTION_ENGINE)
    yield
    limiter.reset()


def _walk_middleware_stack(stack: object) -> Iterator[object]:
    seen: set[int] = set()
    current: object = stack
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = getattr(current, "app", None)


def _lock_package_names() -> set[str]:
    lock_text = (PROJECT_ROOT / "uv.lock").read_text(encoding="utf-8")
    names: set[str] = set()
    for line in lock_text.splitlines():
        if line.startswith('name = "') and line.endswith('"'):
            names.add(line.split('"', 2)[1])
    return names


def test_opentelemetry_api_version_and_zero_sdk_or_exporters() -> None:
    assert version("opentelemetry-api") == "1.46.2"

    package_names = _lock_package_names()
    assert "opentelemetry-api" in package_names
    offending = sorted(
        name
        for name in package_names
        if name == "opentelemetry-sdk" or name.startswith("opentelemetry-exporter-")
    )
    assert offending == []


def test_exception_telemetry_middleware_is_installed() -> None:
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert app.middleware_stack is not None
    assert any(
        isinstance(middleware, ExceptionTelemetryMiddleware)
        for middleware in _walk_middleware_stack(app.middleware_stack)
    )


async def test_project_lifespan_direct_entry_and_clean_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "EXECUTION_ENGINE", "direct", raising=False)

    loaded_profiles: Any = Mock()
    registry: Any = Mock()
    registry.is_default_available = Mock(return_value=True)
    registry.aclose = AsyncMock()
    use_case: Any = Mock()
    metrics_repo: Any = Mock()
    metrics_repo.initialize = AsyncMock()

    with (
        patch("api.main.load_profiles", return_value=loaded_profiles) as mock_load_profiles,
        patch("api.main.ProviderRegistry", return_value=registry) as mock_registry_cls,
        patch("api.main.ImprovePromptUseCase", return_value=use_case) as mock_use_case_cls,
        patch(
            "api.main.SQLiteMetricsRepository",
            return_value=metrics_repo,
        ) as mock_metrics_cls,
        patch.object(container, "register") as mock_register,
        patch.object(
            container,
            "shutdown",
            new_callable=AsyncMock,
        ) as mock_shutdown,
    ):
        async with main_module.lifespan(app):
            assert main_module.lm is None
            assert app.state.execution_engine == "direct"
            assert app.state.legacy_available is True
            assert app.state.provider_registry is registry
            assert app.state.improve_prompt_use_case is use_case

    mock_load_profiles.assert_called_once()
    mock_registry_cls.assert_called_once()
    mock_use_case_cls.assert_called_once()
    mock_metrics_cls.assert_called_once_with("data/metrics.db")
    assert metrics_repo.initialize.await_count == 1
    assert mock_register.call_count == 1
    assert registry.aclose.await_count == 1
    assert mock_shutdown.await_count == 1


def test_isolated_fastapi_lifespan_startup_shutdown() -> None:
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[dict[str, str]]:
        events.append("startup")
        yield {"status": "ready"}
        events.append("shutdown")

    isolated = FastAPI(lifespan=lifespan)

    @isolated.get("/")
    async def root() -> dict[str, str]:
        return {"ok": "yes"}

    assert events == []
    with TestClient(isolated) as client:
        assert events == ["startup"]
        response = client.get("/")
        assert response.status_code == 200
        assert response.json() == {"ok": "yes"}
    assert events == ["startup", "shutdown"]


def test_handled_validation_error_returns_400() -> None:
    client = TestClient(app)
    response = client.get("/api/v1/history/?limit=0")
    assert response.status_code == 400


def test_handled_legacy_unavailable_returns_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "EXECUTION_ENGINE", "dspy", raising=False)
    monkeypatch.setattr(app.state, "execution_engine", "dspy")
    monkeypatch.setattr(app.state, "legacy_available", False)

    client = TestClient(app)
    response = client.post(
        "/api/v1/improve-prompt",
        json={"idea": "Test prompt idea", "mode": "legacy"},
    )
    assert response.status_code == 503
    assert response.json() == {
        "detail": "Legacy model configuration unavailable. Local NLaC remains available."
    }


def test_isolated_unhandled_exception_returns_500_with_telemetry_middleware() -> None:
    isolated = FastAPI()

    @isolated.get("/boom")
    async def boom() -> dict[str, str]:
        raise RuntimeError("unhandled failure")

    with TestClient(isolated, raise_server_exceptions=False) as client:
        response = client.get("/boom")
        assert response.status_code == 500
        assert response.text == "Internal Server Error"

    assert isolated.middleware_stack is not None
    assert any(
        isinstance(middleware, ExceptionTelemetryMiddleware)
        for middleware in _walk_middleware_stack(isolated.middleware_stack)
    )


def _clean_subprocess_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "HEMDOV_DISABLE_DOTENV": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "LITELLM_TELEMETRY": "False",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def test_isolated_subprocess_has_zero_network_export_attempts() -> None:
    env = _clean_subprocess_env()
    assert not any(
        key.startswith("OTEL_") or key.startswith("FASTAPI_OTEL_") for key in env
    )

    result = subprocess.run(
        [sys.executable, "-c", _ZERO_EXPORT_SCRIPT],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"

    payload: dict[str, Any] = json.loads(result.stdout)
    assert payload == {
        "health_status": 200,
        "invalid_status": 400,
        "failure_status": 500,
        "attempts": [],
        "sdk_modules": [],
    }
