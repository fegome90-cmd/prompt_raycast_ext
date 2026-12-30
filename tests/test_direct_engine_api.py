"""Integration tests for the Phase 2 direct engine API composition root."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

import api.launcher as launcher
import api.main as main_module
import api.prompt_improver_api as prompt_api_module
from api.circuit_breaker import CircuitBreaker
from api.main import app
from api.rate_limiter import limiter
from hemdov.application import INSTRUCTION_VERSION, ImprovePromptUseCase
from hemdov.domain.errors import (
    PersistenceOperationError,
    ProfileConfigError,
    PromptBundleError,
)
from hemdov.domain.ports.circuit_breaker_port import CircuitState
from hemdov.domain.repositories.prompt_repository import PromptRepository
from hemdov.domain.value_objects import (
    PROMPT_BUNDLE_SCHEMA_VERSION,
    PromptBundle,
    PromptDemo,
)
from hemdov.infrastructure.config import Settings
from hemdov.infrastructure.llm import (
    KeyedCircuitBreaker,
    ProviderRegistry,
    load_profiles,
)
from hemdov.infrastructure.persistence.metrics_repository import SQLiteMetricsRepository
from hemdov.interfaces import Container

_real_get_repository = prompt_api_module.get_repository

_MISSING = object()
_MISSING_API_KEY_ENV = "HEMDOV_DIRECT_MISSING_API_KEY"
_VALID_API_KEY_ENV = "HEMDOV_DIRECT_TEST_API_KEY"

_SETTINGS_ATTRS_TO_RESTORE = (
    "EXECUTION_ENGINE",
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_PROFILES_PATH",
    "LLM_DEFAULT_PROFILE",
    "PROMPT_BUNDLE_PATH",
    "PROMPT_BUNDLE_SHA256",
    "PROMPT_BUNDLE_MAX_DEMOS",
    "PERSISTENCE_TIMEOUT_SECONDS",
    "INFERENCE_BREAKER_MAX_FAILURES",
    "INFERENCE_BREAKER_COOLDOWN_SECONDS",
    "SQLITE_ENABLED",
)

_APP_STATE_ATTRS_TO_RESTORE = (
    "legacy_available",
    "execution_engine",
    "provider_registry",
    "inference_circuit_breaker",
    "persistence_circuit_breaker",
    "improve_prompt_use_case",
    "direct_transport_factory",
    "prompt_bundle",
)

_BUNDLE_CONTENT_SENTINEL = "BUNDLE_CONTENT_SENTINEL_VALUE"


@pytest.fixture
def direct_api_env(monkeypatch):
    """Isolate API globals, app.state, rate limiter and persistence."""
    limiter.reset()
    monkeypatch.delenv(_MISSING_API_KEY_ENV, raising=False)
    monkeypatch.delenv(_VALID_API_KEY_ENV, raising=False)

    original_lm = main_module.lm
    original_settings = {
        attr: getattr(main_module.settings, attr)
        for attr in _SETTINGS_ATTRS_TO_RESTORE
    }
    original_state = {
        attr: getattr(app.state, attr, _MISSING)
        for attr in _APP_STATE_ATTRS_TO_RESTORE
    }

    fake_repo = AsyncMock()
    fake_repo.save = AsyncMock(return_value=None)

    async def _isolated_direct_repo_getter(settings):
        if not settings.SQLITE_ENABLED:
            return None
        return fake_repo

    async def _isolated_legacy_repo_getter(settings):
        if not settings.SQLITE_ENABLED:
            return None
        if not await prompt_api_module._circuit_breaker.should_attempt():
            return None
        return fake_repo

    direct_patch = patch(
        "api.main.resolve_direct_prompt_repository",
        new=_isolated_direct_repo_getter,
    )
    legacy_patch = patch(
        "api.prompt_improver_api.get_repository",
        new=_isolated_legacy_repo_getter,
    )
    metrics_init_patch = patch(
        "api.main.SQLiteMetricsRepository.initialize",
        new_callable=AsyncMock,
    )
    direct_patch.start()
    legacy_patch.start()
    metrics_init_patch.start()
    try:
        yield fake_repo
    finally:
        direct_patch.stop()
        legacy_patch.stop()
        metrics_init_patch.stop()
        limiter.reset()
        main_module.lm = original_lm
        for attr, value in original_settings.items():
            setattr(main_module.settings, attr, value)
        for attr, value in original_state.items():
            if value is _MISSING:
                if hasattr(app.state, attr):
                    delattr(app.state, attr)
            else:
                setattr(app.state, attr, value)


def _write_profiles_file(tmp_path, profiles: list[dict], default_profile: str) -> str:
    path = tmp_path / "profiles.json"
    path.write_text(
        json.dumps({"default_profile": default_profile, "profiles": profiles}),
        encoding="utf-8",
    )
    return str(path)


def _make_bundle(
    *,
    bundle_id: str = "bundle.v1",
    instruction_version: str = INSTRUCTION_VERSION,
) -> PromptBundle:
    demo = PromptDemo.from_dict(
        {
            "demo_id": "demo-1",
            "complexity": "simple",
            "original_idea": "demo original idea",
            "context": "",
            "improved_prompt": (
                f"Act as an architect. {_BUNDLE_CONTENT_SENTINEL}"
            ),
            "role": "Architect",
            "directive": "Design a cache",
            "framework": "decomposition",
            "guardrails": ["Be concise", "Stay factual", "Ask for context"],
            "reasoning": "demo reasoning",
            "confidence": 0.8,
        }
    )
    demos = (demo,)
    content_sha256 = PromptBundle.compute_content_sha256(
        schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
        bundle_id=bundle_id,
        instruction_version=instruction_version,
        source_dataset="eval/datasets/bundle_seed_demos.json",
        created_at="2026-12-30T00:00:00Z",
        demos=demos,
    )
    return PromptBundle(
        schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
        bundle_id=bundle_id,
        instruction_version=instruction_version,
        source_dataset="eval/datasets/bundle_seed_demos.json",
        created_at="2026-12-30T00:00:00Z",
        demos=demos,
        content_sha256=content_sha256,
    )


def _write_bundle_file(
    tmp_path,
    *,
    bundle: PromptBundle | None = None,
    name: str = "bundle.json",
) -> tuple[str, str, PromptBundle]:
    bundle = bundle or _make_bundle()
    path = tmp_path / name
    path.write_text(
        json.dumps(bundle.to_dict(), ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    file_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    return str(path), file_sha256, bundle


def _unavailable_openai_profile(profile_id: str, model: str) -> dict:
    return {
        "id": profile_id,
        "provider": "openai",
        "protocol": "openai_compatible",
        "model": model,
        "base_url": "https://gateway.example.invalid/v1",
        "api_key_env": _MISSING_API_KEY_ENV,
    }


def _artifact_json() -> str:
    return json.dumps(
        {
            "improved_prompt": (
                "You are a senior code reviewer. Review the provided changes "
                "and report concrete risks."
            ),
            "role": "Senior code reviewer",
            "directive": "Review the provided changes",
            "framework": "chain-of-thought",
            "guardrails": [
                "Be concise",
                "Do not invent facts",
                "Ask for missing context",
            ],
            "reasoning": "Clarified the role and constraints.",
            "confidence": 0.85,
        }
    )


def _ollama_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "done": True,
            "done_reason": "stop",
            "message": {"content": _artifact_json()},
            "prompt_eval_count": 12,
            "eval_count": 34,
        },
    )


def _openai_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": _artifact_json()},
                }
            ],
            "usage": {"prompt_tokens": 12, "completion_tokens": 34},
        },
    )


def _make_mock_selector() -> Mock:
    strategy = Mock()
    strategy.name = "simple"
    strategy.improve = Mock(
        return_value=Mock(
            improved_prompt="Synthetic improved prompt",
            role="Software Architect",
            directive="Design and implement",
            framework="chain-of-thought",
            guardrails="guard1\nguard2",
            reasoning=None,
            confidence=None,
        )
    )
    selector = Mock()
    selector.select.return_value = strategy
    selector.get_complexity.return_value = Mock(value="simple")
    selector.get_degradation_flags.return_value = {}
    return selector


def _configure_direct_ollama_settings() -> None:
    main_module.settings.EXECUTION_ENGINE = "direct"
    main_module.settings.LLM_PROFILES_PATH = None
    main_module.settings.LLM_DEFAULT_PROFILE = None
    main_module.settings.LLM_PROVIDER = "ollama"
    main_module.settings.LLM_MODEL = "synthetic-local-model"
    main_module.settings.PERSISTENCE_TIMEOUT_SECONDS = 2.0
    main_module.settings.INFERENCE_BREAKER_MAX_FAILURES = 5
    main_module.settings.INFERENCE_BREAKER_COOLDOWN_SECONDS = 60.0
    main_module.settings.SQLITE_ENABLED = True


class _FakeClock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


async def _install_direct_runtime(
    *,
    handler,
    inference_breaker: KeyedCircuitBreaker | None = None,
    persistence_breaker: KeyedCircuitBreaker | None = None,
    persistence_timeout_seconds: float | None = None,
) -> tuple[ProviderRegistry, KeyedCircuitBreaker, KeyedCircuitBreaker, ImprovePromptUseCase]:
    app.state.direct_transport_factory = lambda profile: httpx.MockTransport(handler)
    loaded = load_profiles(main_module.settings)
    registry = ProviderRegistry(
        loaded,
        transport_factory=app.state.direct_transport_factory,
    )
    if inference_breaker is None:
        inference_breaker = KeyedCircuitBreaker(
            max_failures=main_module.settings.INFERENCE_BREAKER_MAX_FAILURES,
            cooldown_seconds=main_module.settings.INFERENCE_BREAKER_COOLDOWN_SECONDS,
        )
    if persistence_breaker is None:
        persistence_breaker = KeyedCircuitBreaker(
            max_failures=5,
            cooldown_seconds=300.0,
        )
    use_case = ImprovePromptUseCase(
        registry=registry,
        inference_breaker=inference_breaker,
        persistence_breaker=persistence_breaker,
        prompt_repository_getter=lambda: main_module.resolve_direct_prompt_repository(
            main_module.settings
        ),
        metrics_calculator=prompt_api_module._metrics_calculator,
        total_timeout_seconds=119.0,
        inference_timeout_seconds=115.0,
        persistence_timeout_seconds=(
            persistence_timeout_seconds
            if persistence_timeout_seconds is not None
            else main_module.settings.PERSISTENCE_TIMEOUT_SECONDS
        ),
        sqlite_enabled=main_module.settings.SQLITE_ENABLED,
    )
    app.state.execution_engine = "direct"
    app.state.provider_registry = registry
    app.state.inference_circuit_breaker = inference_breaker
    app.state.persistence_circuit_breaker = persistence_breaker
    app.state.improve_prompt_use_case = use_case
    app.state.legacy_available = registry.is_default_available()
    return registry, inference_breaker, persistence_breaker, use_case


class TestDirectLifespan:
    async def test_lifespan_direct_skips_dspy_and_registers_metrics(
        self, direct_api_env
    ):
        _configure_direct_ollama_settings()
        fresh_container = Container()
        cleanup_ran = {"value": False}

        async def _cleanup_hook():
            cleanup_ran["value"] = True

        fresh_container.add_cleanup_hook(_cleanup_hook)
        mock_shutdown = AsyncMock(wraps=fresh_container.shutdown)

        with (
            patch.object(type(main_module.dspy.settings), "configure") as mock_configure,
            patch(
                "api.main.SQLiteMetricsRepository.initialize",
                new_callable=AsyncMock,
            ) as mock_metrics_initialize,
            patch.object(
                ProviderRegistry,
                "aclose",
                new_callable=AsyncMock,
            ) as mock_registry_aclose,
            patch("api.main.container", fresh_container),
            patch.object(fresh_container, "shutdown", new=mock_shutdown),
        ):
            async with main_module.lifespan(app):
                assert main_module.lm is None
                assert app.state.execution_engine == "direct"
                assert app.state.provider_registry is not None
                assert isinstance(
                    app.state.improve_prompt_use_case, ImprovePromptUseCase
                )
                assert isinstance(
                    app.state.inference_circuit_breaker, KeyedCircuitBreaker
                )
                assert isinstance(
                    app.state.persistence_circuit_breaker, KeyedCircuitBreaker
                )
                assert app.state.legacy_available is True
                metrics_repo = fresh_container.get(SQLiteMetricsRepository)
                assert isinstance(metrics_repo, SQLiteMetricsRepository)

        mock_configure.assert_not_called()
        mock_metrics_initialize.assert_awaited_once()
        mock_registry_aclose.assert_awaited_once()
        mock_shutdown.assert_awaited_once()
        assert cleanup_ran["value"] is True

    async def test_lifespan_shutdown_runs_container_cleanup_when_registry_close_raises(
        self, direct_api_env
    ):
        _configure_direct_ollama_settings()
        fresh_container = Container()
        cleanup_ran = {"value": False}

        async def _cleanup_hook():
            cleanup_ran["value"] = True

        fresh_container.add_cleanup_hook(_cleanup_hook)
        mock_shutdown = AsyncMock(wraps=fresh_container.shutdown)

        with (
            patch.object(type(main_module.dspy.settings), "configure"),
            patch(
                "api.main.SQLiteMetricsRepository.initialize",
                new_callable=AsyncMock,
            ),
            patch.object(
                ProviderRegistry,
                "aclose",
                new_callable=AsyncMock,
                side_effect=RuntimeError("aclose boom"),
            ) as mock_registry_aclose,
            patch("api.main.container", fresh_container),
            patch.object(fresh_container, "shutdown", new=mock_shutdown),
        ):
            with pytest.raises(RuntimeError, match="aclose boom"):
                async with main_module.lifespan(app):
                    pass

        mock_registry_aclose.assert_awaited_once()
        mock_shutdown.assert_awaited_once()
        assert cleanup_ran["value"] is True

    async def test_lifespan_direct_loads_prompt_bundle_and_logs_without_contents(
        self, direct_api_env, tmp_path, caplog
    ):
        _configure_direct_ollama_settings()
        bundle_path, bundle_sha, bundle = _write_bundle_file(tmp_path)
        main_module.settings.PROMPT_BUNDLE_PATH = bundle_path
        main_module.settings.PROMPT_BUNDLE_SHA256 = bundle_sha
        main_module.settings.PROMPT_BUNDLE_MAX_DEMOS = 1
        seen_requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append(request)
            return _ollama_response()

        app.state.direct_transport_factory = lambda profile: httpx.MockTransport(
            handler
        )

        with caplog.at_level(logging.INFO):
            async with main_module.lifespan(app):
                assert app.state.prompt_bundle == bundle
                assert isinstance(app.state.prompt_bundle, PromptBundle)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client:
                    response = await client.post(
                        "/api/v1/improve-prompt",
                        json={"idea": "Test prompt idea", "mode": "legacy"},
                    )
                    health_response = await client.get("/health")
                    capabilities_response = await client.get("/api/v1/capabilities")

        assert response.status_code == 200
        payload = response.json()
        assert payload["strategy_meta"]["bundle_id"] == "bundle.v1"
        assert payload["degradation_flags"] == {
            "metrics_failed": False,
            "knn_disabled": True,
            "complex_strategy_disabled": True,
            "persistence_failed": False,
        }
        assert len(seen_requests) == 1
        request_body = seen_requests[0].content.decode("utf-8")
        assert "Reference Examples" in request_body
        assert _BUNDLE_CONTENT_SENTINEL in request_body

        assert health_response.status_code == 200
        assert health_response.json() == {
            "status": "healthy",
            "provider": "ollama",
            "model": "synthetic-local-model",
            "dspy_configured": True,
            "legacy_available": True,
            "nlac_available": True,
            "provider_auth_status": "not_verified",
        }
        assert capabilities_response.status_code == 200
        assert capabilities_response.json() == {
            "engine": "direct",
            "default_profile": "default",
            "default_profile_available": True,
            "any_profile_available": True,
            "modes": {
                "legacy": {"available": True},
                "nlac": {"available": True},
            },
            "profiles": [
                {
                    "id": "default",
                    "provider": "ollama",
                    "model": "synthetic-local-model",
                    "protocol": "ollama",
                    "available": True,
                    "is_default": True,
                    "circuit_state": "closed",
                }
            ],
            "provider_auth_status": "not_verified",
        }

        assert "PromptBundle loaded:" in caplog.text
        assert f"bundle_id={bundle.bundle_id}" in caplog.text
        assert "demos=1" in caplog.text
        assert f"content_sha256={bundle.content_sha256}" in caplog.text
        assert f"file_sha256={bundle_sha}" in caplog.text
        assert _BUNDLE_CONTENT_SENTINEL not in caplog.text

    @pytest.mark.parametrize(
        "mode", ["missing", "tampered", "wrong_version"]
    )
    async def test_lifespan_direct_fails_closed_on_invalid_bundle(
        self, direct_api_env, tmp_path, mode
    ):
        _configure_direct_ollama_settings()
        if mode == "missing":
            main_module.settings.PROMPT_BUNDLE_PATH = str(
                tmp_path / "missing-bundle.json"
            )
            main_module.settings.PROMPT_BUNDLE_SHA256 = None
        elif mode == "tampered":
            bundle_path, _, _ = _write_bundle_file(tmp_path)
            main_module.settings.PROMPT_BUNDLE_PATH = bundle_path
            main_module.settings.PROMPT_BUNDLE_SHA256 = "0" * 64
        else:
            wrong_bundle = _make_bundle(instruction_version="other-version")
            bundle_path, bundle_sha, _ = _write_bundle_file(
                tmp_path, bundle=wrong_bundle, name="wrong-version.json"
            )
            main_module.settings.PROMPT_BUNDLE_PATH = bundle_path
            main_module.settings.PROMPT_BUNDLE_SHA256 = bundle_sha

        with pytest.raises(PromptBundleError):
            async with main_module.lifespan(app):
                pass

    async def test_lifespan_dspy_sets_prompt_bundle_none_and_disables_cache(
        self, direct_api_env
    ):
        main_module.settings.EXECUTION_ENGINE = "dspy"
        main_module.settings.LLM_PROVIDER = "ollama"
        main_module.settings.LLM_MODEL = "synthetic-local-model"
        app.state.prompt_bundle = "stale-bundle"

        with (
            patch.object(main_module.dspy, "configure_cache") as mock_configure_cache,
            patch.object(type(main_module.dspy.settings), "configure"),
            patch("api.main.create_ollama_adapter", return_value=object()),
            patch(
                "api.main.SQLiteMetricsRepository.initialize",
                new_callable=AsyncMock,
            ),
            patch("api.main.container.register"),
            patch("api.main.container.shutdown", new_callable=AsyncMock),
        ):
            async with main_module.lifespan(app):
                assert app.state.prompt_bundle is None

        mock_configure_cache.assert_called_once_with(
            enable_disk_cache=False, enable_memory_cache=False
        )


class TestLauncherEngineStartup:
    def test_validate_engine_startup_direct_rejects_invalid_profiles_path(
        self, tmp_path
    ):
        cfg = Settings(
            EXECUTION_ENGINE="direct",
            LLM_PROFILES_PATH=str(tmp_path / "missing-profiles.json"),
            _env_file=None,
        )
        with pytest.raises(ProfileConfigError):
            launcher.validate_engine_startup(cfg)

    def test_validate_engine_startup_dspy_is_noop(self, tmp_path):
        cfg = Settings(
            EXECUTION_ENGINE="dspy",
            LLM_PROFILES_PATH=str(tmp_path / "missing-profiles.json"),
            _env_file=None,
        )
        assert launcher.validate_engine_startup(cfg) is None

    def test_validate_engine_startup_direct_accepts_valid_profiles_file(
        self, tmp_path
    ):
        path = _write_profiles_file(
            tmp_path,
            [_unavailable_openai_profile("default-profile", "synthetic-model")],
            "default-profile",
        )
        cfg = Settings(
            EXECUTION_ENGINE="direct",
            LLM_PROFILES_PATH=path,
            _env_file=None,
        )
        assert launcher.validate_engine_startup(cfg) is None

    def test_validate_engine_startup_direct_rejects_missing_bundle(
        self, tmp_path
    ):
        cfg = Settings(
            EXECUTION_ENGINE="direct",
            PROMPT_BUNDLE_PATH=str(tmp_path / "missing-bundle.json"),
            _env_file=None,
        )
        with pytest.raises(PromptBundleError):
            launcher.validate_engine_startup(cfg)

    def test_validate_engine_startup_direct_rejects_tampered_bundle(
        self, tmp_path
    ):
        bundle_path, _, _ = _write_bundle_file(tmp_path)
        cfg = Settings(
            EXECUTION_ENGINE="direct",
            PROMPT_BUNDLE_PATH=bundle_path,
            PROMPT_BUNDLE_SHA256="0" * 64,
            _env_file=None,
        )
        with pytest.raises(
            PromptBundleError, match="PROMPT_BUNDLE_SHA256 mismatch"
        ):
            launcher.validate_engine_startup(cfg)

    def test_validate_engine_startup_direct_rejects_wrong_version_bundle(
        self, tmp_path
    ):
        wrong_bundle = _make_bundle(instruction_version="other-version")
        bundle_path, bundle_sha, _ = _write_bundle_file(
            tmp_path, bundle=wrong_bundle, name="wrong-version.json"
        )
        cfg = Settings(
            EXECUTION_ENGINE="direct",
            PROMPT_BUNDLE_PATH=bundle_path,
            PROMPT_BUNDLE_SHA256=bundle_sha,
            _env_file=None,
        )
        with pytest.raises(
            PromptBundleError, match="PromptBundle instruction_version mismatch"
        ):
            launcher.validate_engine_startup(cfg)

    def test_validate_engine_startup_direct_accepts_valid_bundle(
        self, tmp_path
    ):
        bundle_path, bundle_sha, _ = _write_bundle_file(tmp_path)
        cfg = Settings(
            EXECUTION_ENGINE="direct",
            PROMPT_BUNDLE_PATH=bundle_path,
            PROMPT_BUNDLE_SHA256=bundle_sha,
            _env_file=None,
        )
        assert launcher.validate_engine_startup(cfg) is None


class TestDirectCapabilitiesAndReadiness:
    async def test_multi_profile_capabilities_health_and_routing(
        self, direct_api_env, tmp_path, monkeypatch
    ):
        valid_secret = "sk-" + "synthetic-direct-api-key"
        monkeypatch.setenv(_VALID_API_KEY_ENV, valid_secret)
        profiles = [
            _unavailable_openai_profile(
                "missing-default", "synthetic-default-model"
            ),
            {
                "id": "secondary-ready",
                "provider": "openai",
                "protocol": "openai_compatible",
                "model": "synthetic-secondary-model",
                "base_url": "http://127.0.0.1:8000/v1",
                "api_key_env": _VALID_API_KEY_ENV,
            },
        ]
        path = _write_profiles_file(tmp_path, profiles, "missing-default")
        main_module.settings.EXECUTION_ENGINE = "direct"
        main_module.settings.LLM_PROFILES_PATH = path
        main_module.settings.LLM_DEFAULT_PROFILE = None
        main_module.settings.SQLITE_ENABLED = True

        seen_requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append(request)
            if request.url.path.endswith("/chat/completions"):
                return _openai_response()
            return _ollama_response()

        app.state.direct_transport_factory = lambda profile: httpx.MockTransport(handler)

        async with main_module.lifespan(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                capabilities_response = await client.get("/api/v1/capabilities")
                health_response = await client.get("/health")
                explicit_response = await client.post(
                    "/api/v1/improve-prompt",
                    json={
                        "idea": "Test prompt idea",
                        "mode": "legacy",
                        "profile": "secondary-ready",
                    },
                )
                omitted_response = await client.post(
                    "/api/v1/improve-prompt",
                    json={"idea": "Test prompt idea", "mode": "legacy"},
                )

        assert capabilities_response.status_code == 200
        capabilities = capabilities_response.json()
        assert capabilities == {
            "engine": "direct",
            "default_profile": "missing-default",
            "default_profile_available": False,
            "any_profile_available": True,
            "modes": {
                "legacy": {"available": False},
                "nlac": {"available": True},
            },
            "profiles": [
                {
                    "id": "missing-default",
                    "provider": "openai",
                    "model": "synthetic-default-model",
                    "protocol": "openai_compatible",
                    "available": False,
                    "is_default": True,
                    "circuit_state": "closed",
                },
                {
                    "id": "secondary-ready",
                    "provider": "openai",
                    "model": "synthetic-secondary-model",
                    "protocol": "openai_compatible",
                    "available": True,
                    "is_default": False,
                    "circuit_state": "closed",
                },
            ],
            "provider_auth_status": "not_verified",
        }
        serialized = json.dumps(capabilities)
        for forbidden in (
            "api_key",
            "base_url",
            "proxy_url",
            _VALID_API_KEY_ENV,
            valid_secret,
        ):
            assert forbidden not in serialized

        assert health_response.status_code == 200
        health = health_response.json()
        assert health == {
            "status": "healthy",
            "provider": "openai",
            "model": "synthetic-default-model",
            "dspy_configured": False,
            "legacy_available": False,
            "nlac_available": True,
            "provider_auth_status": "not_verified",
        }
        assert (
            capabilities["default_profile_available"]
            == capabilities["modes"]["legacy"]["available"]
            == health["legacy_available"]
        )

        assert explicit_response.status_code == 200
        explicit_payload = explicit_response.json()
        assert explicit_payload["strategy_meta"]["engine"] == "direct"
        assert explicit_payload["strategy_meta"]["profile"] == "secondary-ready"
        assert explicit_payload["degradation_flags"]["persistence_failed"] is False
        assert direct_api_env.save.await_count == 1
        assert len(seen_requests) == 1
        assert seen_requests[0].headers.get("authorization") == (
            f"Bearer {valid_secret}"
        )

        assert omitted_response.status_code == 503
        assert omitted_response.json() == {
            "detail": (
                "Legacy model configuration unavailable. "
                "Local NLaC remains available."
            )
        }

    async def test_direct_unknown_profile_returns_400_when_all_profiles_unavailable(
        self, direct_api_env, tmp_path
    ):
        profiles = [
            _unavailable_openai_profile("unavailable-a", "synthetic-model-a"),
            _unavailable_openai_profile("unavailable-b", "synthetic-model-b"),
        ]
        path = _write_profiles_file(tmp_path, profiles, "unavailable-a")
        main_module.settings.EXECUTION_ENGINE = "direct"
        main_module.settings.LLM_PROFILES_PATH = path
        main_module.settings.LLM_DEFAULT_PROFILE = None
        main_module.settings.SQLITE_ENABLED = True

        async with main_module.lifespan(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                unknown_response = await client.post(
                    "/api/v1/improve-prompt",
                    json={
                        "idea": "Test prompt idea",
                        "mode": "legacy",
                        "profile": "unknown-profile",
                    },
                )
                known_unavailable_response = await client.post(
                    "/api/v1/improve-prompt",
                    json={
                        "idea": "Test prompt idea",
                        "mode": "legacy",
                        "profile": "unavailable-b",
                    },
                )
                omitted_response = await client.post(
                    "/api/v1/improve-prompt",
                    json={"idea": "Test prompt idea", "mode": "legacy"},
                )

        assert unknown_response.status_code == 400
        assert unknown_response.json() == {
            "detail": "Validation error in 'body.profile': unknown profile",
            "error_code": "unknown_profile",
        }
        assert known_unavailable_response.status_code == 503
        assert known_unavailable_response.json() == {
            "detail": (
                "Legacy model configuration unavailable. "
                "Local NLaC remains available."
            )
        }
        assert omitted_response.status_code == 503
        assert omitted_response.json() == {
            "detail": (
                "Legacy model configuration unavailable. "
                "Local NLaC remains available."
            )
        }

    async def test_direct_registry_none_returns_503_and_empty_capabilities(
        self, direct_api_env
    ):
        main_module.settings.EXECUTION_ENGINE = "direct"
        app.state.execution_engine = "direct"
        app.state.provider_registry = None
        app.state.improve_prompt_use_case = None
        app.state.inference_circuit_breaker = None
        app.state.legacy_available = False

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            for payload in (
                {"idea": "Test prompt idea", "mode": "legacy"},
                {
                    "idea": "Test prompt idea",
                    "mode": "legacy",
                    "profile": "default",
                },
            ):
                response = await client.post(
                    "/api/v1/improve-prompt", json=payload
                )
                assert response.status_code == 503
                assert response.json() == {
                    "detail": (
                        "Legacy model configuration unavailable. "
                        "Local NLaC remains available."
                    )
                }

            capabilities_response = await client.get("/api/v1/capabilities")

        assert capabilities_response.status_code == 200
        assert capabilities_response.json() == {
            "engine": "direct",
            "default_profile": None,
            "default_profile_available": False,
            "any_profile_available": False,
            "modes": {
                "legacy": {"available": False},
                "nlac": {"available": True},
            },
            "profiles": [],
            "provider_auth_status": "not_verified",
        }


class TestDirectModePrecedenceAndNlac:
    async def test_nlac_profile_rejected_and_nlac_succeeds_when_profiles_unavailable_and_breaker_open(
        self, direct_api_env, tmp_path
    ):
        path = _write_profiles_file(
            tmp_path,
            [_unavailable_openai_profile("unavailable-a", "synthetic-model-a")],
            "unavailable-a",
        )
        main_module.settings.EXECUTION_ENGINE = "direct"
        main_module.settings.LLM_PROFILES_PATH = path
        main_module.settings.LLM_DEFAULT_PROFILE = None
        main_module.settings.INFERENCE_BREAKER_MAX_FAILURES = 1
        main_module.settings.INFERENCE_BREAKER_COOLDOWN_SECONDS = 60.0
        main_module.settings.SQLITE_ENABLED = True

        async with main_module.lifespan(app):
            breaker = app.state.inference_circuit_breaker
            admission = await breaker.try_acquire("unavailable-a")
            await breaker.record_failure(
                "unavailable-a", generation=admission.generation
            )
            assert await breaker.get_state("unavailable-a") == CircuitState.OPEN

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                with patch.object(
                    prompt_api_module,
                    "get_strategy_selector",
                    new_callable=AsyncMock,
                ) as mock_get_selector:
                    mock_get_selector.return_value = _make_mock_selector()

                    profile_response = await client.post(
                        "/api/v1/improve-prompt",
                        json={
                            "idea": "Test prompt idea",
                            "mode": "nlac",
                            "profile": "any",
                        },
                    )
                    nlac_response = await client.post(
                        "/api/v1/improve-prompt",
                        json={"idea": "Test prompt idea", "mode": "nlac"},
                    )

                for _ in range(50):
                    if direct_api_env.save.await_count >= 1:
                        break
                    await asyncio.sleep(0.01)

        assert profile_response.status_code == 400
        assert profile_response.json() == {
            "detail": (
                "Validation error in 'body.profile': "
                "profile is not allowed with mode 'nlac'"
            ),
            "error_code": "profile_not_allowed",
        }
        assert nlac_response.status_code == 200
        mock_get_selector.assert_awaited_once()
        assert mock_get_selector.await_args.kwargs["use_nlac"] is True
        assert direct_api_env.save.await_count == 1


class TestInferenceCircuitBreakerApi:
    async def test_inference_breaker_open_returns_503_with_retry_after(
        self, direct_api_env
    ):
        _configure_direct_ollama_settings()
        main_module.settings.INFERENCE_BREAKER_MAX_FAILURES = 1
        main_module.settings.INFERENCE_BREAKER_COOLDOWN_SECONDS = 60.0
        handler_calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            handler_calls.append(request)
            return httpx.Response(503, json={"error": "unavailable"})

        app.state.direct_transport_factory = lambda profile: httpx.MockTransport(handler)

        async with main_module.lifespan(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                first_response = await client.post(
                    "/api/v1/improve-prompt",
                    json={"idea": "Test prompt idea", "mode": "legacy"},
                )
                open_response = await client.post(
                    "/api/v1/improve-prompt",
                    json={"idea": "Test prompt idea", "mode": "legacy"},
                )
                health_response = await client.get("/health")
                capabilities_response = await client.get("/api/v1/capabilities")

        assert first_response.status_code == 503
        assert first_response.json() == {
            "detail": "LLM provider is temporarily unavailable. Please try again.",
            "error_code": "llm_unavailable",
        }
        assert open_response.status_code == 503
        assert open_response.json() == {
            "detail": "LLM provider is temporarily unavailable. Please try again.",
            "error_code": "llm_unavailable",
        }
        retry_after = open_response.headers.get("retry-after")
        assert retry_after is not None
        assert int(retry_after) >= 1
        assert len(handler_calls) == 1
        assert health_response.status_code == 200
        assert health_response.json()["status"] == "healthy"
        capabilities = capabilities_response.json()
        assert capabilities["profiles"][0]["circuit_state"] == "open"

    async def test_inference_breaker_half_open_probe_contention(
        self, direct_api_env
    ):
        _configure_direct_ollama_settings()
        clock = _FakeClock(0.0)
        inference_breaker = KeyedCircuitBreaker(
            max_failures=1,
            cooldown_seconds=60.0,
            clock=clock,
        )
        handler_calls: list[httpx.Request] = []
        probe_entered = asyncio.Event()
        release_probe = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            handler_calls.append(request)
            if len(handler_calls) == 1:
                return httpx.Response(503, json={"error": "unavailable"})
            probe_entered.set()
            await release_probe.wait()
            return _ollama_response()

        await _install_direct_runtime(
            handler=handler,
            inference_breaker=inference_breaker,
        )

        probe_task = None
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                first_response = await client.post(
                    "/api/v1/improve-prompt",
                    json={"idea": "Test prompt idea", "mode": "legacy"},
                )
                assert first_response.status_code == 503
                assert await inference_breaker.get_state("default") == CircuitState.OPEN

                clock.now = 61.0
                probe_task = asyncio.create_task(
                    client.post(
                        "/api/v1/improve-prompt",
                        json={"idea": "Test prompt idea", "mode": "legacy"},
                    )
                )
                await asyncio.wait_for(probe_entered.wait(), timeout=2.0)

                contending_response = await client.post(
                    "/api/v1/improve-prompt",
                    json={"idea": "Test prompt idea", "mode": "legacy"},
                )
                health_response = await client.get("/health")
                capabilities_response = await client.get("/api/v1/capabilities")

                assert contending_response.status_code == 503
                assert contending_response.json() == {
                    "detail": (
                        "LLM provider is temporarily unavailable. "
                        "Please try again."
                    ),
                    "error_code": "llm_unavailable",
                }
                retry_after = contending_response.headers.get("retry-after")
                assert retry_after is not None
                assert int(retry_after) >= 1
                assert len(handler_calls) == 2
                assert health_response.json()["status"] == "healthy"
                assert (
                    capabilities_response.json()["profiles"][0]["circuit_state"]
                    == "half_open"
                )

                release_probe.set()
                probe_response = await asyncio.wait_for(probe_task, timeout=2.0)
                probe_task = None

            assert probe_response.status_code == 200
            assert (
                probe_response.json()["degradation_flags"]["persistence_failed"]
                is False
            )
            assert await inference_breaker.get_state("default") == CircuitState.CLOSED
        finally:
            release_probe.set()
            if probe_task is not None:
                await probe_task


class TestDirectPersistenceApi:
    async def test_direct_persistence_ignores_open_legacy_circuit_breaker(
        self, direct_api_env
    ):
        _configure_direct_ollama_settings()
        legacy_breaker = CircuitBreaker(max_failures=1, timeout_seconds=300)
        await legacy_breaker.record_failure()
        assert await legacy_breaker.should_attempt() is False
        app.state.direct_transport_factory = lambda profile: httpx.MockTransport(
            lambda request: _ollama_response()
        )
        isolated_container = Container()
        isolated_container.register(PromptRepository, direct_api_env)

        with (
            patch.object(prompt_api_module, "_circuit_breaker", legacy_breaker),
            patch.object(prompt_api_module, "container", isolated_container),
            patch.object(
                prompt_api_module,
                "get_repository",
                _real_get_repository,
            ),
            patch.object(
                main_module,
                "resolve_direct_prompt_repository",
                prompt_api_module.resolve_direct_prompt_repository,
            ),
        ):
            assert (
                await prompt_api_module.get_repository(main_module.settings)
                is None
            )
            async with main_module.lifespan(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client:
                    response = await client.post(
                        "/api/v1/improve-prompt",
                        json={"idea": "Test prompt idea", "mode": "legacy"},
                    )

        assert response.status_code == 200
        assert response.json()["degradation_flags"]["persistence_failed"] is False
        assert direct_api_env.save.await_count == 1
        assert await legacy_breaker.should_attempt() is False

    @pytest.mark.parametrize("failure_mode", ["timeout", "operation_error"])
    async def test_direct_persistence_failures_degrade_without_tripping_inference_breaker(
        self, direct_api_env, failure_mode
    ):
        _configure_direct_ollama_settings()
        if failure_mode == "timeout":
            main_module.settings.PERSISTENCE_TIMEOUT_SECONDS = 0.05

            async def failing_save(history):
                await asyncio.sleep(1.0)

        else:
            main_module.settings.PERSISTENCE_TIMEOUT_SECONDS = 2.0

            async def failing_save(history):
                raise PersistenceOperationError("SQLite save failed: OperationalError")

        direct_api_env.save = failing_save
        app.state.direct_transport_factory = lambda profile: httpx.MockTransport(
            lambda request: _ollama_response()
        )

        async with main_module.lifespan(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                response = await client.post(
                    "/api/v1/improve-prompt",
                    json={"idea": "Test prompt idea", "mode": "legacy"},
                )
                capabilities_response = await client.get("/api/v1/capabilities")
                breaker_state = await app.state.inference_circuit_breaker.get_state(
                    "default"
                )

        assert response.status_code == 200
        assert response.json()["degradation_flags"]["persistence_failed"] is True
        assert capabilities_response.json()["profiles"][0]["circuit_state"] == "closed"
        assert breaker_state == CircuitState.CLOSED


class TestDspyModeCapabilities:
    def test_dspy_capabilities_with_ollama_default_and_unknown_profile_400(
        self, direct_api_env
    ):
        main_module.settings.EXECUTION_ENGINE = "dspy"
        main_module.settings.LLM_PROVIDER = "ollama"
        main_module.settings.LLM_MODEL = "synthetic-ollama-model"
        app.state.execution_engine = "dspy"
        app.state.legacy_available = False
        app.state.provider_registry = None
        app.state.inference_circuit_breaker = None

        client = TestClient(app)
        capabilities_response = client.get("/api/v1/capabilities")
        health_response = client.get("/health")
        with patch.object(
            prompt_api_module,
            "get_strategy_selector",
            new_callable=AsyncMock,
        ) as mock_get_selector:
            unknown_response = client.post(
                "/api/v1/improve-prompt",
                json={
                    "idea": "Test prompt idea",
                    "mode": "legacy",
                    "profile": "unknown",
                },
            )

        assert capabilities_response.status_code == 200
        capabilities = capabilities_response.json()
        assert capabilities == {
            "engine": "dspy",
            "default_profile": "default",
            "default_profile_available": False,
            "any_profile_available": False,
            "modes": {
                "legacy": {"available": False},
                "nlac": {"available": True},
            },
            "profiles": [
                {
                    "id": "default",
                    "provider": "ollama",
                    "model": "synthetic-ollama-model",
                    "protocol": "dspy_legacy",
                    "available": False,
                    "is_default": True,
                    "circuit_state": "closed",
                }
            ],
            "provider_auth_status": "not_verified",
        }
        assert health_response.json()["legacy_available"] is False
        assert (
            capabilities["default_profile_available"]
            == capabilities["modes"]["legacy"]["available"]
            == health_response.json()["legacy_available"]
        )

        assert unknown_response.status_code == 400
        assert unknown_response.json() == {
            "detail": "Validation error in 'body.profile': unknown profile",
            "error_code": "unknown_profile",
        }
        mock_get_selector.assert_not_awaited()

    def test_blank_profile_rejected_by_validation(self, direct_api_env):
        main_module.settings.EXECUTION_ENGINE = "dspy"
        app.state.execution_engine = "dspy"
        client = TestClient(app)

        response = client.post(
            "/api/v1/improve-prompt",
            json={
                "idea": "Test prompt idea",
                "mode": "legacy",
                "profile": "   ",
            },
        )

        assert response.status_code == 400
        payload = response.json()
        assert payload["detail"].startswith(
            "Validation error in 'body.profile':"
        )
        assert "profile cannot be empty or whitespace-only" in payload["detail"]
