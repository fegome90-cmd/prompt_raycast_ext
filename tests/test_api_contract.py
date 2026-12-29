"""Contract tests for the FastAPI/Starlette/httpx2 HTTP surface.

All tests are offline and never read a ``.env`` file.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault("HEMDOV_DISABLE_DOTENV", "1")
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_TELEMETRY", "False")

import httpx
import httpx2
import pytest
import starlette.testclient as starlette_testclient
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from api.main import app
from api.rate_limiter import limiter
from hemdov.infrastructure.config import settings

EXPECTED_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com; "
    "style-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com;"
)
ALLOWED_CORS_ORIGINS = ("http://localhost:8001", "http://127.0.0.1:8001")
DISALLOWED_CORS_ORIGIN = "http://evil.example"


@pytest.fixture(autouse=True)
def reset_rate_limiter() -> Iterator[None]:
    """Reset shared slowapi state around each test."""
    limiter.reset()
    yield
    limiter.reset()


def _assert_generated_request_id(value: str) -> None:
    assert len(value) == 8
    assert all(character in "0123456789abcdef" for character in value)


def _assert_validation_400(response: Any) -> str:
    assert response.status_code == 400
    assert response.status_code != 422
    payload: dict[str, Any] = response.json()
    assert list(payload) == ["detail"]
    detail: Any = payload["detail"]
    assert isinstance(detail, str)
    assert detail.startswith("Validation error in '")
    return detail


def _mock_selector() -> Mock:
    strategy = Mock()
    strategy.name = "simple"
    strategy.improve = Mock(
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
    selector = Mock()
    selector.select.return_value = strategy
    selector.get_complexity.return_value = Mock(value="simple")
    selector.get_degradation_flags.return_value = {}
    return selector


# ---------------------------------------------------------------------------
# TrustedHostMiddleware
# ---------------------------------------------------------------------------


def test_trusted_host_middleware_allows_loopback_and_testclient_hosts() -> None:
    client = TestClient(app)
    for host in ("127.0.0.1", "localhost", "testserver"):
        response = client.get("/", headers={"host": host})
        assert response.status_code == 200, host

    for host in ("evil.example", "[::1]:8001"):
        response = client.get("/", headers={"host": host})
        assert response.status_code == 400, host


# ---------------------------------------------------------------------------
# Authoritative CORS behavioral matrix
# ---------------------------------------------------------------------------


def test_cors_behavioral_matrix() -> None:
    client = TestClient(app)

    for origin in ALLOWED_CORS_ORIGINS:
        response = client.get("/", headers={"origin": origin})
        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") == origin
        assert "access-control-allow-credentials" not in response.headers

    disallowed_get = client.get("/", headers={"origin": DISALLOWED_CORS_ORIGIN})
    assert disallowed_get.status_code == 200
    assert "access-control-allow-origin" not in disallowed_get.headers
    assert "access-control-allow-credentials" not in disallowed_get.headers

    allowed_preflight = client.options(
        "/",
        headers={
            "origin": ALLOWED_CORS_ORIGINS[0],
            "access-control-request-method": "GET",
            "access-control-request-headers": "X-Request-ID, Content-Type",
        },
    )
    assert allowed_preflight.status_code == 200
    assert allowed_preflight.headers.get("access-control-allow-origin") == ALLOWED_CORS_ORIGINS[0]
    assert "GET" in allowed_preflight.headers.get("access-control-allow-methods", "")
    assert "access-control-allow-headers" in allowed_preflight.headers
    assert "access-control-allow-credentials" not in allowed_preflight.headers

    disallowed_preflight = client.options(
        "/",
        headers={
            "origin": DISALLOWED_CORS_ORIGIN,
            "access-control-request-method": "GET",
            "access-control-request-headers": "X-Request-ID",
        },
    )
    assert disallowed_preflight.status_code == 400
    assert "access-control-allow-origin" not in disallowed_preflight.headers
    assert "access-control-allow-credentials" not in disallowed_preflight.headers


# ---------------------------------------------------------------------------
# RequestIDMiddleware across HTTP status classes
# ---------------------------------------------------------------------------


def test_request_id_middleware_propagates_and_generates_on_200_and_400() -> None:
    client = TestClient(app)

    ok_response = client.get("/", headers={"X-Request-ID": "trace-200"})
    assert ok_response.status_code == 200
    assert ok_response.headers["X-Request-ID"] == "trace-200"

    validation_response = client.get(
        "/api/v1/history/?limit=0",
        headers={"X-Request-ID": "trace-400"},
    )
    assert validation_response.status_code == 400
    assert validation_response.headers["X-Request-ID"] == "trace-400"

    rejected_host_response = client.get(
        "/",
        headers={"host": "evil.example", "X-Request-ID": "trace-host"},
    )
    assert rejected_host_response.status_code == 400
    assert rejected_host_response.headers["X-Request-ID"] == "trace-host"

    absent_response = client.get("/api/v1/history/?limit=0")
    assert absent_response.status_code == 400
    _assert_generated_request_id(absent_response.headers["X-Request-ID"])

    invalid_response = client.get(
        "/api/v1/history/?limit=0",
        headers={"X-Request-ID": "invalid id!"},
    )
    assert invalid_response.status_code == 400
    _assert_generated_request_id(invalid_response.headers["X-Request-ID"])


def test_request_id_middleware_propagates_and_generates_on_429() -> None:
    client = TestClient(app)
    repo: Any = AsyncMock()
    repo.find_recent = AsyncMock(return_value=[])

    with patch("api.prompt_history_api._get_repo", new=AsyncMock(return_value=repo)):
        for _ in range(60):
            assert client.get("/api/v1/history/").status_code == 200

        rate_limited = client.get(
            "/api/v1/history/",
            headers={"X-Request-ID": "trace-429"},
        )
        assert rate_limited.status_code == 429
        assert rate_limited.headers["X-Request-ID"] == "trace-429"

        absent = client.get("/api/v1/history/")
        assert absent.status_code == 429
        _assert_generated_request_id(absent.headers["X-Request-ID"])

        invalid = client.get(
            "/api/v1/history/",
            headers={"X-Request-ID": "bad id!"},
        )
        assert invalid.status_code == 429
        _assert_generated_request_id(invalid.headers["X-Request-ID"])


# ---------------------------------------------------------------------------
# CSPMiddleware
# ---------------------------------------------------------------------------


def test_csp_on_static_viewer_and_absent_on_health() -> None:
    client = TestClient(app)

    viewer = client.get("/static/viewer.html")
    assert viewer.status_code == 200
    assert "<title>Prompt History Viewer</title>" in viewer.text
    assert viewer.headers.get("content-security-policy") == EXPECTED_CSP

    health = client.get("/health")
    assert health.status_code == 200
    assert "content-security-policy" not in health.headers


# ---------------------------------------------------------------------------
# strict_content_type and custom 400 validation contract
# ---------------------------------------------------------------------------


def test_wrong_content_type_is_custom_400_not_422() -> None:
    client = TestClient(app)
    response = client.post(
        "/api/v1/improve-prompt",
        content='{"idea": "Valid idea", "context": "extra"}',
        headers={"Content-Type": "text/plain"},
    )
    detail = _assert_validation_400(response)
    assert detail.startswith("Validation error in 'body'")
    assert "valid dictionary or object" in detail


def test_missing_content_type_is_custom_400_with_zero_execution_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin FastAPI strict_content_type=True: missing Content-Type is rejected as custom 400."""
    monkeypatch.setattr(settings, "EXECUTION_ENGINE", "dspy", raising=False)
    monkeypatch.setattr(app.state, "execution_engine", "dspy")
    monkeypatch.setattr(app.state, "legacy_available", True)

    client = TestClient(app)
    selector = _mock_selector()
    get_selector = AsyncMock(return_value=selector)
    with (
        patch(
            "api.prompt_improver_api.get_strategy_selector",
            new=get_selector,
        ),
        patch(
            "api.prompt_improver_api.get_repository",
            new=AsyncMock(return_value=None),
        ),
    ):
        payload = b'{"idea": "Valid idea", "context": "extra"}'
        request = client.build_request(
            "POST",
            "/api/v1/improve-prompt",
            content=payload,
        )
        request.headers.pop("content-type", None)
        assert "content-type" not in request.headers

        missing_ct = client.send(request)
        assert get_selector.await_count == 0
        assert selector.select.call_count == 0

        with_ct = client.post(
            "/api/v1/improve-prompt",
            content=payload,
            headers={"Content-Type": "application/json"},
        )

    detail = _assert_validation_400(missing_ct)
    assert detail.startswith("Validation error in 'body'")
    assert with_ct.status_code == 200
    assert with_ct.json()["improved_prompt"] == "test improved prompt"
    assert get_selector.await_count == 1
    assert selector.select.call_count == 1


def test_malformed_json_is_custom_400_not_422() -> None:
    client = TestClient(app)
    response = client.post(
        "/api/v1/improve-prompt",
        content='{"idea": "Valid idea"',
        headers={"Content-Type": "application/json"},
    )
    detail = _assert_validation_400(response)
    assert detail.startswith("Validation error in 'body.")
    assert "JSON decode error" in detail


def test_explicit_null_context_is_custom_400_not_422() -> None:
    client = TestClient(app)
    response = client.post(
        "/api/v1/improve-prompt",
        json={"idea": "Valid idea", "context": None},
    )
    detail = _assert_validation_400(response)
    assert detail.startswith("Validation error in 'body.context'")
    assert "valid string" in detail


def test_omitted_default_control_contrasts_with_explicit_null(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "EXECUTION_ENGINE", "dspy", raising=False)
    monkeypatch.setattr(app.state, "execution_engine", "dspy")
    monkeypatch.setattr(app.state, "legacy_available", True)

    client = TestClient(app)
    selector = _mock_selector()
    with (
        patch(
            "api.prompt_improver_api.get_strategy_selector",
            new=AsyncMock(return_value=selector),
        ),
        patch(
            "api.prompt_improver_api.get_repository",
            new=AsyncMock(return_value=None),
        ),
    ):
        omitted_default = client.post(
            "/api/v1/improve-prompt",
            json={"idea": "Test prompt idea"},
        )
        explicit_null = client.post(
            "/api/v1/improve-prompt",
            json={"idea": "Test prompt idea", "context": None},
        )

    assert omitted_default.status_code == 200
    assert omitted_default.json()["improved_prompt"] == "test improved prompt"
    detail = _assert_validation_400(explicit_null)
    assert detail.startswith("Validation error in 'body.context'")


# ---------------------------------------------------------------------------
# M1: httpx2 TestClient compatibility
# ---------------------------------------------------------------------------


def test_testclient_cookie_persistence_via_client_cookies() -> None:
    cookie_app = FastAPI()

    @cookie_app.get("/set-cookie")
    async def set_cookie() -> Response:
        response = Response("ok")
        response.set_cookie("sessionid", "cookie-value")
        return response

    @cookie_app.get("/read-cookie")
    async def read_cookie(request: Request) -> dict[str, str | None]:
        return {"sessionid": request.cookies.get("sessionid")}

    with TestClient(cookie_app) as client:
        set_response = client.get("/set-cookie")
        assert set_response.status_code == 200
        assert client.cookies.get("sessionid") == "cookie-value"

        read_response = client.get("/read-cookie")
        assert read_response.status_code == 200
        assert read_response.json() == {"sessionid": "cookie-value"}


def test_testclient_explicit_host_and_header_overrides() -> None:
    header_app = FastAPI()

    @header_app.get("/headers")
    async def headers(request: Request) -> dict[str, str | None]:
        return {
            "host": request.headers.get("host"),
            "x-contract": request.headers.get("x-contract"),
        }

    with TestClient(header_app) as client:
        response = client.get(
            "/headers",
            headers={"Host": "localhost:8001", "X-Contract": "override"},
        )
        assert response.status_code == 200
        assert response.json() == {
            "host": "localhost:8001",
            "x-contract": "override",
        }


def test_testclient_context_manager_runs_lifespan() -> None:
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[dict[str, str]]:
        events.append("startup")
        yield {"status": "ready"}
        events.append("shutdown")

    lifespan_app = FastAPI(lifespan=lifespan)

    @lifespan_app.get("/")
    async def root() -> dict[str, str]:
        return {"ok": "yes"}

    assert events == []
    with TestClient(lifespan_app) as client:
        assert events == ["startup"]
        response = client.get("/")
        assert response.status_code == 200
        assert response.json() == {"ok": "yes"}
    assert events == ["startup", "shutdown"]


def test_testclient_exception_propagation_modes() -> None:
    error_app = FastAPI()

    @error_app.get("/boom")
    async def boom() -> dict[str, str]:
        raise RuntimeError("boom")

    with (
        TestClient(error_app, raise_server_exceptions=True) as client,
        pytest.raises(RuntimeError, match="boom"),
    ):
        client.get("/boom")

    with TestClient(error_app, raise_server_exceptions=False) as client:
        response = client.get("/boom")
        assert response.status_code == 500
        assert response.text == "Internal Server Error"


def test_httpx_0281_and_httpx2_2140_runtime_coexistence() -> None:
    assert version("httpx") == "0.28.1"
    assert version("httpx2") == "2.14.0"
    assert httpx.__version__ == "0.28.1"
    assert httpx2.__version__ == "2.14.0"
    assert httpx.Client.__module__ != httpx2.Client.__module__
    assert vars(starlette_testclient).get("httpx") is httpx2

    with httpx.Client() as legacy_client:
        assert legacy_client is not None
    with httpx2.Client() as next_client:
        assert next_client is not None
