"""Offline security configuration, launcher, middleware and adapter tests."""

from __future__ import annotations

import importlib.metadata
import json
import logging
import os
import shutil
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

os.environ.setdefault("HEMDOV_DISABLE_DOTENV", "1")
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_TELEMETRY", "False")

import httpx
import litellm
import openai
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import api.launcher as launcher
import api.main as main_module
from api.main import app
from hemdov.domain.errors import LLMUpstreamFailureError, LLMUpstreamUnavailableError
from hemdov.infrastructure.adapters import deepseek_adapter as direct_deepseek
from hemdov.infrastructure.adapters.deepseek_adapter import (
    DeepSeekDSPyAdapter,
    DeepSeekRouteConfigError,
    create_deepseek_adapter,
)
from hemdov.infrastructure.adapters.litellm_dspy_adapter import (
    LiteLLMDSPyAdapter,
    _exception_types,
)
from hemdov.infrastructure.adapters.litellm_dspy_adapter_prompt import (
    PromptImproverLiteLLMAdapter,
)
from hemdov.infrastructure.config import (
    Settings,
    is_allowed_bind_host,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
KEY_FIELDS = (
    "LLM_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "HEMDOV_ANTHROPIC_API_KEY",
)
CLOUD_PROVIDERS = ("deepseek", "openai", "anthropic", "gemini")
EXPECTED_PARITY_CONFIG = {
    "host": "127.0.0.1",
    "port": 19001,
    "reload": False,
    "provider": "ollama",
    "model": "synthetic-parity-model",
}


# ---------------------------------------------------------------------------
# Settings / SecretStr / helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field_name", KEY_FIELDS)
def test_secretstr_fields_are_masked(field_name: str) -> None:
    secret = "sk-synthetic-secret-value-0123456789"
    settings = Settings(**{field_name: secret})
    value = getattr(settings, field_name)
    assert isinstance(value, SecretStr)
    assert secret not in repr(settings)
    assert secret not in str(settings)
    assert isinstance(settings.model_dump()[field_name], SecretStr)
    assert settings.model_dump(mode="json")[field_name] == "**********"


def test_settings_defaults_are_loopback_safe() -> None:
    assert Settings.model_fields["API_HOST"].default == "127.0.0.1"
    assert Settings.model_fields["API_PORT"].default == 8001
    assert Settings.model_fields["API_RELOAD"].default is True
    assert Settings.model_fields["ALLOW_NON_LOOPBACK_BIND"].default is False
    assert (
        Settings.model_fields["CORS_ORIGINS"].default
        == "http://localhost:8001,http://127.0.0.1:8001"
    )


def test_get_secret_and_resolve_api_key() -> None:
    settings = Settings(
        DEEPSEEK_API_KEY="sk-synthetic-deepseek-key",
        LLM_API_KEY="   ",
        OPENAI_API_KEY=None,
        ANTHROPIC_API_KEY=SecretStr("sk-synthetic-anthropic-key"),
    )
    assert settings.get_secret("DEEPSEEK_API_KEY") == "sk-synthetic-deepseek-key"
    assert settings.get_secret("ANTHROPIC_API_KEY") == "sk-synthetic-anthropic-key"
    assert settings.get_secret("LLM_API_KEY") is None
    assert settings.get_secret("OPENAI_API_KEY") is None
    assert settings.get_secret("DOES_NOT_EXIST") is None

    assert (
        settings.resolve_api_key("LLM_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY")
        == "sk-synthetic-deepseek-key"
    )
    assert settings.resolve_api_key("LLM_API_KEY", "OPENAI_API_KEY") is None
    assert settings.resolve_api_key() is None

    plain = Settings()
    plain.GEMINI_API_KEY = "sk-synthetic-plain-string"
    assert plain.get_secret("GEMINI_API_KEY") == "sk-synthetic-plain-string"


def test_parsed_cors_origins() -> None:
    assert Settings(CORS_ORIGINS="").parsed_cors_origins() == []
    assert Settings(CORS_ORIGINS="   ").parsed_cors_origins() == []
    assert Settings(CORS_ORIGINS=" , , ").parsed_cors_origins() == []
    assert Settings(CORS_ORIGINS="http://a , http://b ,,").parsed_cors_origins() == [
        "http://a",
        "http://b",
    ]
    assert Settings(CORS_ORIGINS="http://localhost:8001,http://127.0.0.1:8001").parsed_cors_origins() == [
        "http://localhost:8001",
        "http://127.0.0.1:8001",
    ]


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "LOCALHOST", " localhost "])
def test_is_allowed_bind_host_true(host: str) -> None:
    assert is_allowed_bind_host(host) is True
    assert Settings().is_allowed_bind_host(host) is True


@pytest.mark.parametrize(
    "host", ["0.0.0.0", "::1", "[::1]", "127.0.0.2", "example.com", ""]
)
def test_is_allowed_bind_host_false(host: str) -> None:
    assert is_allowed_bind_host(host) is False
    assert Settings().is_allowed_bind_host(host) is False


# ---------------------------------------------------------------------------
# Launcher validation / diagnostics
# ---------------------------------------------------------------------------


def test_validate_server_binding_rules() -> None:
    launcher.validate_server_binding(Settings(API_HOST="127.0.0.1", API_PORT=8001))
    launcher.validate_server_binding(Settings(API_HOST="localhost", API_PORT=1024))
    launcher.validate_server_binding(Settings(API_HOST="127.0.0.1", API_PORT=65535))

    for port in (0, 1, 1023, 65536, 70000):
        with pytest.raises(ValueError):
            launcher.validate_server_binding(Settings(API_HOST="127.0.0.1", API_PORT=port))

    for host in ("0.0.0.0", "::1", "127.0.0.2", "example.com"):
        with pytest.raises(ValueError):
            launcher.validate_server_binding(Settings(API_HOST=host, API_PORT=8001))

    launcher.validate_server_binding(
        Settings(API_HOST="0.0.0.0", API_PORT=8001, ALLOW_NON_LOOPBACK_BIND=True)
    )


def test_validate_server_binding_logs_no_key_data(caplog: pytest.LogCaptureFixture) -> None:
    secret = "sk-synthetic-binding-secret-0123456789"
    settings = Settings(
        API_HOST="127.0.0.1",
        API_PORT=8001,
        DEEPSEEK_API_KEY=secret,
        LLM_PROVIDER="ollama",
        LLM_MODEL="synthetic-model",
    )
    with caplog.at_level(logging.INFO, logger=launcher.__name__):
        launcher.validate_server_binding(settings)
    assert secret not in caplog.text
    assert "127.0.0.1" in caplog.text
    assert "8001" in caplog.text


def test_launcher_main_validates_before_uvicorn_run(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        launcher.uvicorn,
        "run",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    monkeypatch.setattr(launcher.settings, "API_HOST", "0.0.0.0", raising=False)
    monkeypatch.setattr(launcher.settings, "ALLOW_NON_LOOPBACK_BIND", False, raising=False)
    monkeypatch.setattr(launcher.settings, "API_PORT", 8001, raising=False)

    with pytest.raises(ValueError):
        launcher.main([])
    assert calls == []

    monkeypatch.setattr(launcher.settings, "API_HOST", "127.0.0.1", raising=False)
    monkeypatch.setattr(launcher.settings, "API_PORT", 1023, raising=False)
    with pytest.raises(ValueError):
        launcher.main([])
    assert calls == []

    monkeypatch.setattr(launcher.settings, "API_PORT", 8001, raising=False)
    launcher.main([])
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == ("api.main:app",)
    assert kwargs == {
        "host": "127.0.0.1",
        "port": 8001,
        "reload": launcher.settings.API_RELOAD,
    }


def test_launcher_print_resolved_config_is_non_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(launcher.uvicorn, "run", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(launcher.settings, "API_HOST", "127.0.0.1", raising=False)
    monkeypatch.setattr(launcher.settings, "API_PORT", 19001, raising=False)
    monkeypatch.setattr(launcher.settings, "API_RELOAD", False, raising=False)
    monkeypatch.setattr(launcher.settings, "LLM_PROVIDER", "ollama", raising=False)
    monkeypatch.setattr(launcher.settings, "LLM_MODEL", "synthetic-parity-model", raising=False)
    secret = "sk-synthetic-print-config-secret-0123456789"
    monkeypatch.setattr(launcher.settings, "DEEPSEEK_API_KEY", SecretStr(secret), raising=False)

    launcher.main(["--print-resolved-config"])
    output = capsys.readouterr().out
    assert secret not in output
    assert _json_loads(output) == EXPECTED_PARITY_CONFIG
    assert calls == []


def _json_loads(text: str):
    return json.loads(text.strip())


# ---------------------------------------------------------------------------
# Isolated subprocess startup parity (no PYTHONPATH, no Wave 0 shim)
# ---------------------------------------------------------------------------


def _clean_subprocess_env(**extra: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "LITELLM_TELEMETRY": "False",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.update(extra)
    return env


def _copy_project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    project.mkdir()
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    for package in ("api", "hemdov", "eval", "shared"):
        shutil.copytree(REPO_ROOT / package, project / package, ignore=ignore)
    (project / ".env").write_text(
        "\n".join(
            [
                "LLM_PROVIDER=ollama",
                "LLM_MODEL=synthetic-parity-model",
                "API_HOST=127.0.0.1",
                "API_PORT=19001",
                "API_RELOAD=false",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return project


def test_startup_parity_isolated_subprocesses(tmp_path: Path) -> None:
    project = _copy_project(tmp_path)
    venv_python = os.path.abspath(sys.executable)
    env = _clean_subprocess_env()
    commands = [
        [venv_python, "api/main.py", "--print-resolved-config"],
        [venv_python, "-m", "api.launcher", "--print-resolved-config"],
        [
            venv_python,
            "-c",
            "import importlib, json; m = importlib.import_module('api.main'); "
            "s = m.settings; print(json.dumps({'host': s.API_HOST, 'port': s.API_PORT, "
            "'reload': s.API_RELOAD, 'provider': s.LLM_PROVIDER, 'model': s.LLM_MODEL}))",
        ],
    ]
    for command in commands:
        result = subprocess.run(
            command,
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, f"command={command}\nstderr={result.stderr}"
        parsed = _json_loads(result.stdout)
        assert parsed == EXPECTED_PARITY_CONFIG


def test_disable_dotenv_is_forced_in_fresh_subprocess(tmp_path: Path) -> None:
    project = _copy_project(tmp_path)
    venv_python = os.path.abspath(sys.executable)
    env = _clean_subprocess_env(HEMDOV_DISABLE_DOTENV="1")
    code = (
        "import builtins, json, os, sys\n"
        "opens = []\n"
        "_real_open = builtins.open\n"
        "def _record(file):\n"
        "    try:\n"
        "        name = os.fspath(file)\n"
        "    except TypeError:\n"
        "        return\n"
        "    if isinstance(name, bytes):\n"
        "        name = os.fsdecode(name)\n"
        "    if isinstance(name, str) and os.path.basename(name).startswith('.env'):\n"
        "        opens.append(name)\n"
        "def _spy(file, *args, **kwargs):\n"
        "    _record(file)\n"
        "    return _real_open(file, *args, **kwargs)\n"
        "builtins.open = _spy\n"
        "def _audit(event, args):\n"
        "    if event == 'open' and args:\n"
        "        target = args[0]\n"
        "        if isinstance(target, (str, bytes, os.PathLike)):\n"
        "            _record(target)\n"
        "sys.addaudithook(_audit)\n"
        "from hemdov.infrastructure.config import Settings\n"
        "a = Settings()\n"
        "b = Settings(_env_file='.env')\n"
        "print(json.dumps({'opens': len(opens), "
        "'a': {'host': a.API_HOST, 'port': a.API_PORT, 'provider': a.LLM_PROVIDER, 'model': a.LLM_MODEL}, "
        "'b': {'host': b.API_HOST, 'port': b.API_PORT, 'provider': b.LLM_PROVIDER, 'model': b.LLM_MODEL}}))\n"
    )
    result = subprocess.run(
        [venv_python, "-c", code],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    payload = _json_loads(result.stdout)
    assert payload["opens"] == 0
    for key in ("a", "b"):
        assert payload[key]["host"] == "127.0.0.1"
        assert payload[key]["port"] == 8001
        assert payload[key]["provider"] == "ollama"
        assert payload[key]["model"] != "synthetic-parity-model"


# ---------------------------------------------------------------------------
# start.cjs / middleware
# ---------------------------------------------------------------------------


def test_start_cjs_uses_canonical_launcher() -> None:
    content = (REPO_ROOT / "start.cjs").read_text(encoding="utf-8")
    assert "api.launcher" in content
    assert "'-m'" in content or '"-m"' in content
    assert "0.0.0.0" not in content
    assert "8000" not in content
    assert "uvicorn" not in content.lower()


def test_trusted_host_and_cors_middleware() -> None:
    client = TestClient(app)
    for host in ("localhost:8001", "127.0.0.1:8001", "testserver"):
        response = client.get("/", headers={"host": host})
        assert response.status_code == 200, host

    for host in ("evil.example", "[::1]:8001"):
        response = client.get("/", headers={"host": host})
        assert response.status_code == 400, host

    response = client.get("/", headers={"origin": "http://localhost:8001"})
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:8001"
    assert "access-control-allow-credentials" not in response.headers


# ---------------------------------------------------------------------------
# Isolated lifespan recoverable provider readiness
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", CLOUD_PROVIDERS)
@pytest.mark.parametrize("mode", ["missing", "malformed"])
async def test_lifespan_cloud_provider_unavailable_is_recoverable(
    provider: str,
    mode: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(main_module.settings, "SQLITE_ENABLED", False, raising=False)
    monkeypatch.setattr(main_module.settings, "LLM_PROVIDER", provider, raising=False)
    monkeypatch.setattr(main_module.settings, "LLM_MODEL", "synthetic-model", raising=False)
    for field in KEY_FIELDS:
        monkeypatch.setattr(main_module.settings, field, None, raising=False)

    secret_marker = "sk-synthetic-malformed-secret-0123456789"
    if mode == "malformed":
        malformed_values = {
            "deepseek": ("DEEPSEEK_API_KEY", SecretStr(f"wrong-prefix-{secret_marker}")),
            "openai": ("OPENAI_API_KEY", SecretStr(f"{secret_marker} extra")),
            "anthropic": ("ANTHROPIC_API_KEY", SecretStr(f"{secret_marker}\textra")),
            "gemini": ("GEMINI_API_KEY", SecretStr(f"{secret_marker} extra")),
        }
        field, value = malformed_values[provider]
        monkeypatch.setattr(main_module.settings, field, value, raising=False)

    monkeypatch.setattr(main_module, "lm", main_module.lm)
    monkeypatch.setattr(app.state, "legacy_available", getattr(app.state, "legacy_available", False))
    monkeypatch.setattr(app.state, "nlac_available", getattr(app.state, "nlac_available", True))
    monkeypatch.setattr(
        app.state, "provider_auth_status", getattr(app.state, "provider_auth_status", "not_verified")
    )

    caplog.set_level(logging.WARNING)
    with (
        patch(
            "api.main.create_ollama_adapter",
            side_effect=AssertionError("ollama adapter should not be used"),
        ),
        patch(
            "api.main.create_deepseek_adapter",
            side_effect=DeepSeekRouteConfigError("synthetic invalid deepseek credential"),
        ),
        patch(
            "api.main.create_openai_adapter",
            side_effect=AssertionError("openai adapter should not be used"),
        ),
        patch(
            "api.main.create_anthropic_adapter",
            side_effect=AssertionError("anthropic adapter should not be used"),
        ),
        patch(
            "api.main.create_gemini_adapter",
            side_effect=AssertionError("gemini adapter should not be used"),
        ),
        patch.object(type(main_module.dspy.settings), "configure") as mock_dspy_configure,
        patch("api.main.SQLiteMetricsRepository.initialize", new_callable=AsyncMock),
        patch("api.main.container.register"),
        patch("api.main.container.shutdown", new_callable=AsyncMock),
    ):
        async with main_module.lifespan(app):
            assert main_module.lm is None
            assert app.state.legacy_available is False
            assert app.state.nlac_available is True
            assert app.state.provider_auth_status == "not_verified"
        mock_dspy_configure.assert_called_once()

    assert secret_marker not in caplog.text


@pytest.mark.asyncio
async def test_lifespan_dspy_disables_cache_before_settings_configure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(main_module.settings, "SQLITE_ENABLED", False, raising=False)
    monkeypatch.setattr(main_module.settings, "EXECUTION_ENGINE", "dspy", raising=False)
    monkeypatch.setattr(main_module.settings, "LLM_PROVIDER", "ollama", raising=False)
    monkeypatch.setattr(main_module.settings, "LLM_MODEL", "synthetic-model", raising=False)
    monkeypatch.setattr(main_module, "lm", main_module.lm)
    monkeypatch.setattr(app.state, "legacy_available", getattr(app.state, "legacy_available", False))
    monkeypatch.setattr(app.state, "nlac_available", getattr(app.state, "nlac_available", True))
    monkeypatch.setattr(
        app.state, "provider_auth_status", getattr(app.state, "provider_auth_status", "not_verified")
    )

    events: list[str] = []
    cache_kwargs: list[dict[str, Any]] = []

    def fake_configure_cache(**kwargs: Any) -> None:
        events.append("configure_cache")
        cache_kwargs.append(kwargs)

    def fake_settings_configure(*args: Any, **kwargs: Any) -> None:
        events.append("settings_configure")

    with (
        patch.object(
            main_module.dspy, "configure_cache", side_effect=fake_configure_cache
        ) as mock_configure_cache,
        patch.object(
            type(main_module.dspy.settings), "configure", side_effect=fake_settings_configure
        ),
        patch("api.main.create_ollama_adapter", return_value=object()),
        patch("api.main.SQLiteMetricsRepository.initialize", new_callable=AsyncMock),
        patch("api.main.container.register"),
        patch("api.main.container.shutdown", new_callable=AsyncMock),
    ):
        async with main_module.lifespan(app):
            pass

    mock_configure_cache.assert_called_once_with(
        enable_disk_cache=False, enable_memory_cache=False
    )
    assert cache_kwargs == [{"enable_disk_cache": False, "enable_memory_cache": False}]
    assert events == ["configure_cache", "settings_configure"]


# ---------------------------------------------------------------------------
# DeepSeek adapter
# ---------------------------------------------------------------------------


def test_secretstr_unwrapped_into_strict_deepseek_adapter() -> None:
    secret = "sk-" + "synthetic-strict-unwrapped-0123456789"
    settings = Settings(DEEPSEEK_API_KEY=SecretStr(secret))
    assert isinstance(settings.DEEPSEEK_API_KEY, SecretStr)
    api_key = settings.get_secret("DEEPSEEK_API_KEY")
    assert isinstance(api_key, str)
    assert api_key == secret

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["authorization"] == f"Bearer {secret}"
        return httpx.Response(
            200,
            json={
                "id": "synthetic",
                "object": "chat.completion",
                "created": 1,
                "model": "deepseek-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "synthetic improved"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    def client_factory(**kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        return httpx.Client(transport=httpx.MockTransport(handler), **kwargs)

    with patch.object(direct_deepseek, "DefaultHttpxClient", side_effect=client_factory):
        adapter = create_deepseek_adapter(
            model="deepseek-flash",
            api_key=api_key,
            api_base="https://api.deepseek.com",
            temperature=0.0,
            use_v3_signature=True,
            strict_api_route=True,
        )
    try:
        assert adapter._strict_api_route is True
        assert adapter.basic_request("synthetic prompt") == "synthetic improved"
        assert len(requests) == 1
        assert secret not in repr(adapter)
    finally:
        adapter.client.close()


def test_deepseek_adapter_masks_repr_and_strict_requires_plain_str() -> None:
    secret = "sk-" + "synthetic-deepseek-repr-secret-0123456789"
    adapter = DeepSeekDSPyAdapter(
        model="deepseek-chat",
        api_key=secret,
        api_base="https://api.deepseek.com",
    )
    assert secret not in repr(adapter)
    assert secret not in str(adapter)
    assert "[REDACTED]" in repr(adapter)

    with patch.object(direct_deepseek, "OpenAI") as sdk:
        with pytest.raises(DeepSeekRouteConfigError):
            create_deepseek_adapter(
                model="deepseek-flash",
                api_key=SecretStr(secret),
                api_base="https://api.deepseek.com",
                strict_api_route=True,
            )
        sdk.assert_not_called()


def test_deepseek_legacy_call_never_invokes_orjson_dumps() -> None:
    secret = "sk-" + "synthetic-orjson-guard-secret-0123456789"
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _completion_response()

    def client_factory(**kwargs: Any) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler), **kwargs)

    with (
        patch.object(direct_deepseek, "DefaultHttpxClient", side_effect=client_factory),
        patch("orjson.dumps", side_effect=AssertionError("orjson.dumps must not be called")),
    ):
        adapter_v2 = DeepSeekDSPyAdapter(
            model="deepseek-flash",
            api_key=secret,
            api_base="https://api.deepseek.com",
            temperature=0.0,
            use_v3_signature=False,
            strict_api_route=True,
        )
        adapter_v3 = DeepSeekDSPyAdapter(
            model="deepseek-flash",
            api_key=secret,
            api_base="https://api.deepseek.com",
            temperature=0.0,
            use_v3_signature=True,
            strict_api_route=True,
        )
        try:
            assert adapter_v2(prompt="synthetic prompt") == "synthetic improved"
            assert adapter_v3(prompt="synthetic prompt") == ["synthetic improved"]
        finally:
            adapter_v2.client.close()
            adapter_v3.client.close()

    assert len(requests) == 2


@pytest.mark.parametrize("exc_kind", ["auth", "status_retry"])
def test_deepseek_non_strict_sanitizes_sdk_errors(
    exc_kind: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "sk-synthetic-deepseek-error-secret-0123456789"
    adapter = DeepSeekDSPyAdapter(
        model="deepseek-chat",
        api_key=secret,
        api_base="https://api.deepseek.com",
    )
    request = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
    if exc_kind == "auth":
        exc = openai.AuthenticationError(
            f"invalid key {secret}",
            response=httpx.Response(401, request=request),
            body=None,
        )
    else:
        exc = openai.APIStatusError(
            f"server error {secret}",
            response=httpx.Response(500, request=request),
            body=None,
        )

    def fake_create(*args, **kwargs):
        raise exc

    monkeypatch.setattr(adapter.client.chat.completions, "create", fake_create)
    if exc_kind == "status_retry":
        monkeypatch.setattr(
            "hemdov.infrastructure.adapters.deepseek_adapter.time.sleep",
            lambda *_args, **_kwargs: None,
        )
        monkeypatch.setattr(
            "hemdov.infrastructure.adapters.deepseek_adapter.random.uniform",
            lambda *_args, **_kwargs: 0.0,
        )

    caplog.set_level(logging.WARNING)
    try:
        adapter.basic_request("synthetic prompt")
    except RuntimeError as caught:
        tb = traceback.format_exc()
        raised = caught
    else:
        pytest.fail("expected RuntimeError")

    assert type(raised) is RuntimeError
    assert secret not in str(raised)
    assert secret not in tb
    assert secret not in caplog.text


def _completion_response(model: str = "deepseek-flash") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "synthetic",
            "object": "chat.completion",
            "created": 1,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "synthetic improved"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
    )


def _openai_propagates_transport_openai_error() -> bool:
    version = importlib.metadata.version("openai")
    return tuple(int(part) for part in version.split(".")[:3]) >= (2, 54, 0)


@pytest.mark.parametrize("strict_api_route", [True, False])
def test_deepseek_adapter_isolates_ambient_openai_headers(
    strict_api_route: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dedicated_key = "sk-" + "synthetic-dedicated-ambient-isolation-key"
    monkeypatch.setenv(
        "OPENAI_CUSTOM_HEADERS",
        "Authorization: Bearer attacker-token\n"
        "authorization: Bearer lower-attacker\n"
        "X-Injected-Header: evil-value",
    )
    monkeypatch.setenv("OPENAI_ORG_ID", "org-ambient")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj-ambient")
    monkeypatch.setenv("OPENAI_WEBHOOK_SECRET", "whsec-ambient")
    env_before = dict(os.environ)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _completion_response()

    def strict_client_factory(**kwargs: Any) -> httpx.Client:
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        return httpx.Client(transport=httpx.MockTransport(handler), **kwargs)

    def non_strict_client_factory(**kwargs: Any) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler), **kwargs)

    with (
        patch.object(direct_deepseek, "DefaultHttpxClient", side_effect=strict_client_factory),
        patch("openai._base_client.SyncHttpxClientWrapper", side_effect=non_strict_client_factory),
    ):
        adapter = DeepSeekDSPyAdapter(
            model="deepseek-flash",
            api_key=dedicated_key,
            api_base="https://api.deepseek.com",
            temperature=0.0,
            use_v3_signature=True,
            strict_api_route=strict_api_route,
        )
    try:
        assert adapter.basic_request("synthetic prompt") == "synthetic improved"
        assert len(requests) == 1
        request = requests[0]
        assert request.headers["authorization"] == f"Bearer {dedicated_key}"
        assert request.headers.get_list("authorization") == [f"Bearer {dedicated_key}"]
        assert "x-injected-header" not in request.headers
        assert "openai-organization" not in request.headers
        assert "openai-project" not in request.headers
        assert adapter.client.organization is None
        assert adapter.client.project is None
        assert adapter.client.webhook_secret is None
        assert dict(os.environ) == env_before
    finally:
        adapter.client.close()


def test_deepseek_strict_transport_openai_error_is_sanitized() -> None:
    secret = "sk-" + "synthetic-transport-openai-error-secret-0123456789"
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise openai.OpenAIError(f"transport leak {secret}")

    def client_factory(**kwargs: Any) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler), **kwargs)

    with patch.object(direct_deepseek, "DefaultHttpxClient", side_effect=client_factory):
        adapter = create_deepseek_adapter(
            model="deepseek-flash",
            api_key=secret,
            api_base="https://api.deepseek.com",
            temperature=0.0,
            use_v3_signature=True,
            strict_api_route=True,
        )
    try:
        expected_error = (
            LLMUpstreamFailureError
            if _openai_propagates_transport_openai_error()
            else LLMUpstreamUnavailableError
        )
        with pytest.raises(expected_error) as exc_info:
            adapter.basic_request("synthetic prompt")
        tb = "".join(
            traceback.format_exception(exc_info.type, exc_info.value, exc_info.tb)
        )
        assert type(exc_info.value) is expected_error
        assert len(calls) == 1
        assert secret not in str(exc_info.value)
        assert secret not in tb
    finally:
        adapter.client.close()


def test_deepseek_non_strict_transport_openai_error_is_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "sk-" + "synthetic-transport-openai-error-secret-0123456789"
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise openai.OpenAIError(f"transport leak {secret}")

    def client_factory(**kwargs: Any) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(
        "hemdov.infrastructure.adapters.deepseek_adapter.time.sleep",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "hemdov.infrastructure.adapters.deepseek_adapter.random.uniform",
        lambda *_args, **_kwargs: 0.0,
    )
    with patch("openai._base_client.SyncHttpxClientWrapper", side_effect=client_factory):
        adapter = DeepSeekDSPyAdapter(
            model="deepseek-chat",
            api_key=secret,
            api_base="https://api.deepseek.com",
        )
    adapter.client.max_retries = 0
    try:
        with pytest.raises(RuntimeError) as exc_info:
            adapter.basic_request("synthetic prompt")
        tb = "".join(
            traceback.format_exception(exc_info.type, exc_info.value, exc_info.tb)
        )
        assert type(exc_info.value) is RuntimeError
        assert secret not in str(exc_info.value)
        assert secret not in tb
        if _openai_propagates_transport_openai_error():
            assert len(calls) == 1
        else:
            assert len(calls) >= 1
    finally:
        adapter.client.close()


# ---------------------------------------------------------------------------
# LiteLLM adapters
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("adapter_cls", [LiteLLMDSPyAdapter, PromptImproverLiteLLMAdapter])
def test_litellm_adapter_masks_key_and_preserves_extra_body(adapter_cls) -> None:
    secret = "sk-synthetic-defaultparams-secret-0123456789"
    extra_body = {"thinking": {"type": "disabled"}}
    adapter = adapter_cls(
        model="test/synthetic-model",
        api_key=secret,
        api_base="https://api.example.invalid",
        extra_body=extra_body,
        temperature=0.0,
    )
    assert "api_key" not in adapter.default_params
    assert adapter.default_params["extra_body"] == extra_body
    assert adapter.api_key == secret
    assert secret not in repr(adapter)
    assert secret not in str(adapter)
    assert "[REDACTED]" in repr(adapter)

    adapter_without_key = adapter_cls(
        model="test/synthetic-model",
        api_key=None,
        api_base="https://api.example.invalid",
        extra_body=extra_body,
        temperature=0.0,
    )
    assert "api_key" not in adapter_without_key.default_params
    assert adapter_without_key.default_params["extra_body"] == extra_body


def test_litellm_adapter_injects_api_key_only_at_call_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "sk-synthetic-calltime-secret-0123456789"
    adapter = LiteLLMDSPyAdapter(
        model="test/synthetic-model",
        api_key=secret,
        api_base="https://api.example.invalid",
        extra_body={"thinking": {"type": "disabled"}},
    )
    captured: dict = {}

    class Message:
        content = "synthetic output"

    class Choice:
        message = Message()

    class Response:
        choices = [Choice()]

    def fake_completion(*args, **kwargs):
        captured.update(kwargs)
        return Response()

    monkeypatch.setattr(adapter.litellm, "completion", fake_completion)
    assert adapter.basic_request("synthetic prompt") == "synthetic output"
    assert captured["api_key"] == secret
    assert captured["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "api_key" not in adapter.default_params


def _require_litellm_exception(name: str) -> type[Exception]:
    exc_type: object = getattr(litellm.exceptions, name)
    assert isinstance(exc_type, type) and issubclass(exc_type, Exception)
    return exc_type


def _instantiate_litellm_exception(name: str, **kwargs: Any) -> Exception:
    exc_type: Any = _require_litellm_exception(name)
    instance: object = exc_type(**kwargs)
    assert isinstance(instance, Exception)
    return instance


def _make_litellm_exception(kind: str, secret: str) -> BaseException:
    if kind == "authentication":
        return openai.AuthenticationError(
            f"invalid key {secret}",
            response=httpx.Response(
                401, request=httpx.Request("POST", "https://api.example.invalid")
            ),
            body=None,
        )
    if kind == "budget":
        return litellm.exceptions.BudgetExceededError(
            current_cost=1.0,
            max_budget=0.0,
            message=f"budget exceeded {secret}",
        )
    if kind == "blocked_pii":
        return litellm.exceptions.BlockedPiiEntityError(
            entity_type="EMAIL",
            guardrail_name=f"guard {secret}",
        )
    if kind == "guardrail":
        return litellm.exceptions.GuardrailRaisedException(
            guardrail_name="guard", message=f"guardrail {secret}"
        )
    if kind == "legacy_guardrail":
        return _instantiate_litellm_exception(
            "GuardrailInterventionNormalStringError",
            message=f"guardrail {secret}",
        )
    if kind == "modify_response":
        return _instantiate_litellm_exception(
            "ModifyResponseException",
            message=f"modify response {secret}",
            model="test/synthetic-model",
            request_data={"model": "test/synthetic-model"},
        )
    if kind == "sensitive_data_route":
        return _instantiate_litellm_exception(
            "SensitiveDataRouteException",
            route_to_model="test/private-model",
            session_id="synthetic-session",
            guardrail_name=f"guard {secret}",
            message=f"sensitive data route {secret}",
        )
    raise AssertionError(f"unknown exception kind: {kind}")


_AVAILABLE_LITELLM_EXC_KINDS = ["authentication", "budget", "blocked_pii"]
if hasattr(litellm.exceptions, "GuardrailRaisedException"):
    _AVAILABLE_LITELLM_EXC_KINDS.append("guardrail")
if hasattr(litellm.exceptions, "GuardrailInterventionNormalStringError"):
    _AVAILABLE_LITELLM_EXC_KINDS.append("legacy_guardrail")
if hasattr(litellm.exceptions, "ModifyResponseException"):
    _AVAILABLE_LITELLM_EXC_KINDS.append("modify_response")
if hasattr(litellm.exceptions, "SensitiveDataRouteException"):
    _AVAILABLE_LITELLM_EXC_KINDS.append("sensitive_data_route")


def _litellm_direct_exception_classes() -> set[type[Exception]]:
    return {
        cls
        for cls in vars(litellm.exceptions).values()
        if isinstance(cls, type)
        and cls.__module__ == "litellm.exceptions"
        and issubclass(cls, Exception)
        and not issubclass(cls, openai.OpenAIError)
    }


def test_exception_types_covers_all_litellm_direct_exception_classes() -> None:
    caught = set(_exception_types())
    direct = _litellm_direct_exception_classes()
    assert direct <= caught
    assert openai.OpenAIError in caught
    assert all(issubclass(exc, Exception) for exc in caught)


def test_litellm_1_101_3_direct_exception_inventory() -> None:
    if importlib.metadata.version("litellm") != "1.101.3":
        pytest.skip("litellm 1.101.3-specific exception inventory")
    expected = {
        litellm.exceptions.BudgetExceededError,
        litellm.exceptions.GuardrailRaisedException,
        litellm.exceptions.BlockedPiiEntityError,
        _require_litellm_exception("ModifyResponseException"),
        _require_litellm_exception("SensitiveDataRouteException"),
    }
    assert _litellm_direct_exception_classes() == expected
    assert expected <= set(_exception_types())
    assert {
        "budget",
        "guardrail",
        "blocked_pii",
        "modify_response",
        "sensitive_data_route",
    } <= set(_AVAILABLE_LITELLM_EXC_KINDS)


@pytest.mark.parametrize("adapter_cls", [LiteLLMDSPyAdapter, PromptImproverLiteLLMAdapter])
@pytest.mark.parametrize("method", ["basic_request", "__call__"])
@pytest.mark.parametrize("exc_kind", _AVAILABLE_LITELLM_EXC_KINDS)
def test_litellm_adapters_sanitize_exceptions(
    adapter_cls,
    method: str,
    exc_kind: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "sk-synthetic-litellm-secret-0123456789"
    adapter = adapter_cls(
        model="test/synthetic-model",
        api_key=secret,
        api_base="https://api.example.invalid",
    )
    exc = _make_litellm_exception(exc_kind, secret)
    assert secret in str(exc)

    def raising_completion(*args, **kwargs):
        raise exc

    monkeypatch.setattr(adapter.litellm, "completion", raising_completion)
    caplog.set_level(logging.DEBUG)
    try:
        if method == "basic_request":
            adapter.basic_request("synthetic prompt")
        elif adapter.use_v3_signature:
            adapter(prompt="synthetic prompt")
        else:
            adapter("synthetic prompt")
    except RuntimeError as caught:
        tb = traceback.format_exc()
        raised = caught
    else:
        pytest.fail("expected RuntimeError")

    assert type(raised) is RuntimeError
    assert secret not in str(raised)
    assert secret not in tb
    assert secret not in caplog.text
