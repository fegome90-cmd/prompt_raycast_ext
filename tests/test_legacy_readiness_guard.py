"""Tests for the fail-closed legacy readiness guard and /health contract."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi.testclient import TestClient

import api.main as main_module
import api.prompt_improver_api as api_module
from api.main import app
from api.rate_limiter import limiter
from hemdov.infrastructure.adapters.deepseek_adapter import DeepSeekRouteConfigError
from hemdov.infrastructure.config import settings


def _make_mock_selector():
    mock_strategy = Mock()
    mock_strategy.name = "simple"
    mock_strategy.improve = Mock(
        return_value=Mock(
            improved_prompt="test improved prompt",
            role="Software Architect",
            directive="Design and implement",
            framework="chain-of-thought",
            guardrails="guard1\nguard2",
            reasoning=None,
            confidence=None,
        )
    )
    mock_selector = Mock()
    mock_selector.select.return_value = mock_strategy
    mock_selector.get_complexity.return_value = Mock(value="simple")
    mock_selector.get_degradation_flags.return_value = {}
    return mock_selector


@pytest.fixture
def isolate_api():
    """Isolate rate-limiter state, legacy readiness state, and persistence."""
    limiter.reset()
    had_legacy_available = hasattr(app.state, "legacy_available")
    previous_legacy_available = getattr(app.state, "legacy_available", False)

    fake_repo = AsyncMock()
    fake_repo.save = AsyncMock(return_value=None)

    async def _isolated_get_repository(settings):
        if not settings.SQLITE_ENABLED:
            return None
        if not await api_module._circuit_breaker.should_attempt():
            return None
        return fake_repo

    try:
        with patch(
            "api.prompt_improver_api.get_repository",
            side_effect=_isolated_get_repository,
        ):
            yield
    finally:
        limiter.reset()
        if had_legacy_available:
            app.state.legacy_available = previous_legacy_available
        elif hasattr(app.state, "legacy_available"):
            delattr(app.state, "legacy_available")


@pytest.fixture
def client(isolate_api):
    """Create isolated test client for FastAPI app."""
    return TestClient(app)


def test_legacy_mode_denied_when_legacy_unavailable(client):
    app.state.legacy_available = False

    with patch("api.prompt_improver_api.get_strategy_selector") as mock_get_selector:
        response = client.post(
            "/api/v1/improve-prompt",
            json={"idea": "Test prompt idea", "mode": "legacy"},
        )

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Legacy model configuration unavailable. Local NLaC remains available."
    )
    mock_get_selector.assert_not_called()


def test_missing_legacy_state_fails_closed_and_health_reports_unavailable(client):
    if hasattr(app.state, "legacy_available"):
        delattr(app.state, "legacy_available")

    response = client.post(
        "/api/v1/improve-prompt",
        json={"idea": "Test prompt idea"},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Legacy model configuration unavailable. Local NLaC remains available."
    )

    health = client.get("/health")

    assert health.status_code == 200
    assert health.json() == {
        "status": "healthy",
        "provider": settings.LLM_PROVIDER,
        "model": settings.LLM_MODEL,
        "dspy_configured": False,
        "legacy_available": False,
        "nlac_available": True,
        "provider_auth_status": "not_verified",
    }


def test_nlac_mode_allowed_when_legacy_unavailable(client):
    app.state.legacy_available = False

    with patch(
        "api.prompt_improver_api.get_strategy_selector",
        new_callable=AsyncMock,
    ) as mock_get_selector:
        mock_get_selector.return_value = _make_mock_selector()

        response = client.post(
            "/api/v1/improve-prompt",
            json={"idea": "Test prompt idea", "mode": "nlac"},
        )

    assert response.status_code == 200
    mock_get_selector.assert_awaited_once()
    assert mock_get_selector.await_args.kwargs["use_nlac"] is True


def test_health_simulate_degraded_matches_legacy_state(client, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    app.state.legacy_available = False

    response = client.get("/health?simulate=degraded")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "degraded"
    assert data["dspy_configured"] == app.state.legacy_available
    assert data["legacy_available"] == app.state.legacy_available


def test_rate_limit_exceeded_returns_429_json(client):
    app.state.legacy_available = True
    limiter.reset()

    with patch(
        "api.prompt_improver_api.get_strategy_selector",
        new_callable=AsyncMock,
    ) as mock_get_selector:
        mock_get_selector.return_value = _make_mock_selector()

        try:
            for _ in range(20):
                response = client.post(
                    "/api/v1/improve-prompt",
                    json={"idea": "Test prompt idea", "mode": "legacy"},
                )
                assert response.status_code == 200

            response = client.post(
                "/api/v1/improve-prompt",
                json={"idea": "Test prompt idea", "mode": "legacy"},
            )

            assert response.status_code == 429
            assert response.json() == {
                "detail": "Rate limit exceeded. Please try again later.",
                "error_code": "rate_limit_exceeded",
            }
        finally:
            limiter.reset()


async def test_lifespan_deepseek_config_error_keeps_legacy_fail_closed(isolate_api):
    original_lm = main_module.lm
    original_provider = main_module.settings.LLM_PROVIDER
    had_legacy_available = hasattr(app.state, "legacy_available")
    previous_legacy_available = getattr(app.state, "legacy_available", False)
    main_module.settings.LLM_PROVIDER = "DeepSeek"

    try:
        with (
            patch(
                "api.main.create_deepseek_adapter",
                side_effect=DeepSeekRouteConfigError("invalid route"),
            ) as mock_create_deepseek_adapter,
            patch.object(type(main_module.dspy.settings), "configure") as mock_dspy_configure,
            patch(
                "api.main.SQLiteMetricsRepository.initialize",
                new_callable=AsyncMock,
            ) as mock_metrics_initialize,
            patch("api.main.container.register") as mock_container_register,
            patch(
                "api.main.container.shutdown",
                new_callable=AsyncMock,
            ) as mock_container_shutdown,
        ):
            async with main_module.lifespan(app):
                assert main_module.lm is None
                assert app.state.legacy_available is False

            mock_create_deepseek_adapter.assert_called_once()
            assert main_module.lm is None
            assert app.state.legacy_available is False
            mock_dspy_configure.assert_called_once()
            mock_metrics_initialize.assert_awaited_once()
            mock_container_register.assert_called_once()
            mock_container_shutdown.assert_awaited_once()
    finally:
        main_module.lm = original_lm
        main_module.settings.LLM_PROVIDER = original_provider
        if had_legacy_available:
            app.state.legacy_available = previous_legacy_available
        elif hasattr(app.state, "legacy_available"):
            delattr(app.state, "legacy_available")
