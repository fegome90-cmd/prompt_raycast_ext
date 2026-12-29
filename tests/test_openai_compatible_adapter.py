"""Unit tests for the OpenAI-compatible raw httpx adapter."""

from __future__ import annotations

import json
import socket
import traceback
from typing import Any

import httpx
import pytest

from hemdov.domain.errors import (
    LLMAuthenticationError,
    LLMIncompleteResponseError,
    LLMInsufficientBalanceError,
    LLMRateLimitError,
    LLMUpstreamFailureError,
    LLMUpstreamTimeoutError,
    LLMUpstreamUnavailableError,
)
from hemdov.domain.value_objects.model_spec import ModelSpec, ProviderProtocol
from hemdov.infrastructure.llm.openai_compatible_adapter import (
    OpenAICompatibleAdapter,
)
from hemdov.infrastructure.llm.profile_loader import ProviderProfileConfig

SECRET = "sk-" + "synthetic-adapter-secret-value"
CONTENT = '{"improved_prompt": "synthetic improved prompt"}'


def _make_profile(
    *,
    profile_id: str = "deepseek-flash",
    provider: str = "deepseek",
    model: str = "deepseek-flash",
    base_url: str = "https://api.deepseek.com",
    api_key: str | None = SECRET,
    api_key_env: str | None = "DEEPSEEK_API_KEY",
    temperature: float = 0.0,
    max_tokens: int = 2000,
    supports_json_mode: bool = True,
    extra_body: dict[str, Any] | None = None,
    proxy_url: str | None = None,
) -> ProviderProfileConfig:
    from pydantic import SecretStr

    spec = ModelSpec(
        profile_id=profile_id,
        provider=provider,
        model=model,
        protocol=ProviderProtocol.OPENAI_COMPATIBLE,
        temperature=temperature,
        max_tokens=max_tokens,
        supports_json_mode=supports_json_mode,
    )
    return ProviderProfileConfig(
        spec=spec,
        base_url=base_url,
        api_key_env=api_key_env,
        api_key=SecretStr(api_key) if api_key is not None else None,
        available=True,
        extra_body=dict(extra_body or {}),
        proxy_url=proxy_url,
    )


def _success_response(
    *,
    content: str = CONTENT,
    prompt_tokens: Any = 42,
    completion_tokens: Any = 24,
    finish_reason: Any = "stop",
) -> httpx.Response:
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
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": 66,
            },
        },
    )


@pytest.mark.asyncio
async def test_deepseek_single_post_payload_headers_and_metadata() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "POST"
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        assert request.headers["content-type"] == "application/json"
        body = json.loads(request.content)
        assert body["model"] == "deepseek-flash"
        assert body["messages"] == [
            {"role": "system", "content": "synthetic system"},
            {"role": "user", "content": "synthetic user"},
        ]
        assert body["temperature"] == 0.0
        assert body["max_tokens"] == 2000
        assert type(body["max_tokens"]) is int
        assert body["n"] == 1
        assert body["stream"] is False
        assert body["response_format"] == {"type": "json_object"}
        assert body["thinking"] == {"type": "disabled"}
        assert "tools" not in body
        return _success_response()

    adapter = OpenAICompatibleAdapter(
        _make_profile(), transport=httpx.MockTransport(handler)
    )
    try:
        assert adapter._client.follow_redirects is False
        assert adapter._client.trust_env is False
        timeout = adapter._client.timeout
        assert timeout.connect == 10.0
        assert timeout.read == 60.0
        assert timeout.write == 10.0
        assert timeout.pool == 5.0

        response = await adapter.generate_structured(
            system_prompt="synthetic system",
            user_prompt="synthetic user",
        )
        assert len(calls) == 1
        assert response.raw_text == CONTENT
        assert response.metadata.provider == "deepseek"
        assert response.metadata.model == "deepseek-flash"
        assert response.metadata.profile_id == "deepseek-flash"
        assert response.metadata.input_tokens == 42
        assert response.metadata.output_tokens == 24
        assert response.metadata.http_requests == 1
        assert adapter.model_spec == adapter._profile.spec
        assert SECRET not in repr(adapter)
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
async def test_keyless_loopback_profile_omits_authorization_and_respects_json_mode() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert str(request.url) == "http://127.0.0.1:8000/v1/chat/completions"
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["max_tokens"] == 256
        assert "thinking" not in body
        assert body["response_format"] == {"type": "json_object"}
        return _success_response()

    profile = _make_profile(
        profile_id="local-vllm",
        provider="vllm",
        model="synthetic-local",
        base_url="http://127.0.0.1:8000/v1/",
        api_key=None,
        api_key_env=None,
        max_tokens=256,
        supports_json_mode=True,
    )
    adapter = OpenAICompatibleAdapter(profile, transport=httpx.MockTransport(handler))
    try:
        response = await adapter.generate_structured(
            system_prompt="s", user_prompt="u"
        )
        assert response.raw_text == CONTENT
        assert len(calls) == 1
    finally:
        await adapter.aclose()

    calls.clear()

    def handler_no_json(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = json.loads(request.content)
        assert "response_format" not in body
        return _success_response()

    profile_no_json = _make_profile(
        profile_id="local-vllm",
        provider="vllm",
        model="synthetic-local",
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        api_key_env=None,
        max_tokens=256,
        supports_json_mode=False,
    )
    adapter = OpenAICompatibleAdapter(
        profile_no_json, transport=httpx.MockTransport(handler_no_json)
    )
    try:
        response = await adapter.generate_structured(
            system_prompt="s", user_prompt="u"
        )
        assert response.raw_text == CONTENT
        assert len(calls) == 1
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
async def test_proxy_url_plus_mock_transport_never_attempts_a_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _success_response()

    def forbidden_connect(self: socket.socket, address: Any) -> Any:
        raise AssertionError("real socket connection attempted")

    monkeypatch.setattr(socket.socket, "connect", forbidden_connect)
    profile = _make_profile(proxy_url="http://127.0.0.1:1")
    adapter = OpenAICompatibleAdapter(profile, transport=httpx.MockTransport(handler))
    try:
        response = await adapter.generate_structured(
            system_prompt="s", user_prompt="u"
        )
        assert response.raw_text == CONTENT
        assert len(calls) == 1
        assert str(calls[0].url) == "https://api.deepseek.com/chat/completions"
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_max_tokens",
    [True, False, 0, -1, 2001, "10", 10.0, None],
)
async def test_deepseek_strict_max_tokens_rejected_before_http(
    bad_max_tokens: Any,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _success_response()

    adapter = OpenAICompatibleAdapter(
        _make_profile(), transport=httpx.MockTransport(handler)
    )
    try:
        if bad_max_tokens is None:
            # Sending None means "use spec default", which is valid.
            response = await adapter.generate_structured(
                system_prompt="s", user_prompt="u", max_tokens=None
            )
            assert response.raw_text == CONTENT
            assert len(calls) == 1
            assert json.loads(calls[0].content)["max_tokens"] == 2000
            return
        with pytest.raises(ValueError, match="max_tokens"):
            await adapter.generate_structured(
                system_prompt="s", user_prompt="u", max_tokens=bad_max_tokens
            )
        assert len(calls) == 0
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "requested,expected",
    [(1, 1), (2000, 2000)],
)
async def test_deepseek_strict_max_tokens_bounds_accepted(
    requested: int, expected: int
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert json.loads(request.content)["max_tokens"] == expected
        return _success_response()

    adapter = OpenAICompatibleAdapter(
        _make_profile(), transport=httpx.MockTransport(handler)
    )
    try:
        await adapter.generate_structured(
            system_prompt="s", user_prompt="u", max_tokens=requested
        )
        assert len(calls) == 1
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_max_tokens", [True, False, 0, -1, 384001, "10", 10.0])
async def test_non_deepseek_max_tokens_rejected_before_http(
    bad_max_tokens: Any,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _success_response()

    profile = _make_profile(
        profile_id="local-vllm",
        provider="vllm",
        model="synthetic-local",
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        api_key_env=None,
    )
    adapter = OpenAICompatibleAdapter(profile, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(ValueError, match="max_tokens"):
            await adapter.generate_structured(
                system_prompt="s", user_prompt="u", max_tokens=bad_max_tokens
            )
        assert len(calls) == 0
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
async def test_non_deepseek_accepts_large_max_tokens_and_merges_extra_body() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = json.loads(request.content)
        assert body["max_tokens"] == 2001
        assert body["custom_field"] == "synthetic-extra"
        return _success_response()

    profile = _make_profile(
        profile_id="local-vllm",
        provider="vllm",
        model="synthetic-local",
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        api_key_env=None,
        extra_body={"custom_field": "synthetic-extra"},
    )
    adapter = OpenAICompatibleAdapter(profile, transport=httpx.MockTransport(handler))
    try:
        await adapter.generate_structured(
            system_prompt="s", user_prompt="u", max_tokens=2001
        )
        assert len(calls) == 1
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "usage,expected_input,expected_output",
    [
        ({"prompt_tokens": True, "completion_tokens": False}, None, None),
        ({"prompt_tokens": "12", "completion_tokens": 3.5}, None, None),
        (None, None, None),
        ({"prompt_tokens": 0, "completion_tokens": 7}, 0, 7),
        ("not-a-dict", None, None),
    ],
)
async def test_token_usage_extraction_strict_int_only(
    usage: Any, expected_input: int | None, expected_output: int | None
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        response = _success_response()
        payload = json.loads(response.content)
        if usage is None:
            payload.pop("usage", None)
        else:
            payload["usage"] = usage
        return httpx.Response(200, json=payload)

    adapter = OpenAICompatibleAdapter(
        _make_profile(), transport=httpx.MockTransport(handler)
    )
    try:
        result = await adapter.generate_structured(
            system_prompt="s", user_prompt="u"
        )
        assert result.metadata.input_tokens == expected_input
        assert result.metadata.output_tokens == expected_output
        assert len(calls) == 1
    finally:
        await adapter.aclose()


def _scenario_response(
    scenario: str, request: httpx.Request
) -> httpx.Response:
    if scenario == "401":
        return httpx.Response(401, text=f"upstream body leaking {SECRET}")
    if scenario == "402":
        return httpx.Response(402, text=f"upstream body leaking {SECRET}")
    if scenario == "429":
        return httpx.Response(429, text=f"upstream body leaking {SECRET}")
    if scenario == "503":
        return httpx.Response(503, text=f"upstream body leaking {SECRET}")
    if scenario == "302":
        return httpx.Response(
            302, headers={"location": "https://example.invalid/never"}
        )
    if scenario == "500":
        return httpx.Response(500, text=f"upstream body leaking {SECRET}")
    if scenario == "read_timeout":
        raise httpx.ReadTimeout(f"timeout leaking {SECRET}", request=request)
    if scenario == "connect_error":
        raise httpx.ConnectError(f"connect leaking {SECRET}", request=request)
    if scenario == "network_error":
        raise httpx.ReadError(f"network leaking {SECRET}", request=request)
    if scenario == "protocol_error":
        raise httpx.RemoteProtocolError(
            f"protocol leaking {SECRET}", request=request
        )
    if scenario == "non_json":
        return httpx.Response(200, text="not-json synthetic")
    if scenario == "huge_integer":
        return httpx.Response(
            200, text='{"improved_prompt": ' + "9" * 5000 + "}"
        )
    if scenario == "deep_nesting":
        return httpx.Response(200, text="[" * 2000 + "]" * 2000)
    if scenario == "json_list":
        return httpx.Response(200, json=["not", "a", "dict"])
    if scenario == "empty_choices":
        return httpx.Response(200, json={"choices": []})
    if scenario == "multiple_choices":
        choice = {
            "message": {"content": CONTENT},
            "finish_reason": "stop",
        }
        return httpx.Response(200, json={"choices": [choice, choice]})
    if scenario == "missing_choices":
        return httpx.Response(200, json={})
    if scenario == "finish_length":
        return _success_response(finish_reason="length")
    if scenario == "empty_content":
        return _success_response(content="   ")
    if scenario == "non_string_content":
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": {"nested": "value"}},
                        "finish_reason": "stop",
                    }
                ]
            },
        )
    if scenario == "non_dict_message":
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": "synthetic", "finish_reason": "stop"}
                ]
            },
        )
    raise AssertionError(f"unknown scenario: {scenario}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario,expected_error,expected_status,expected_code",
    [
        ("401", LLMAuthenticationError, 502, "llm_authentication_failed"),
        ("402", LLMInsufficientBalanceError, 502, "llm_insufficient_balance"),
        ("429", LLMRateLimitError, 429, "llm_rate_limited"),
        ("503", LLMUpstreamUnavailableError, 503, "llm_unavailable"),
        ("302", LLMUpstreamFailureError, 502, "llm_upstream_error"),
        ("500", LLMUpstreamFailureError, 502, "llm_upstream_error"),
        ("read_timeout", LLMUpstreamTimeoutError, 504, "llm_timeout"),
        ("connect_error", LLMUpstreamUnavailableError, 503, "llm_unavailable"),
        ("network_error", LLMUpstreamUnavailableError, 503, "llm_unavailable"),
        ("protocol_error", LLMUpstreamFailureError, 502, "llm_upstream_error"),
        (
            "non_json",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "huge_integer",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "deep_nesting",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "json_list",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "empty_choices",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "multiple_choices",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "missing_choices",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "finish_length",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "empty_content",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "non_string_content",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
        (
            "non_dict_message",
            LLMIncompleteResponseError,
            502,
            "llm_incomplete_response",
        ),
    ],
)
async def test_all_error_classes_single_post_and_zero_secret_leakage(
    scenario: str,
    expected_error: type[Exception],
    expected_status: int,
    expected_code: str,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _scenario_response(scenario, request)

    adapter = OpenAICompatibleAdapter(
        _make_profile(), transport=httpx.MockTransport(handler)
    )
    try:
        with pytest.raises(expected_error) as exc_info:
            await adapter.generate_structured(
                system_prompt="s", user_prompt="u"
            )
        exception = exc_info.value
        assert type(exception) is expected_error
        assert exception.http_status == expected_status  # type: ignore[attr-defined]
        assert exception.error_code == expected_code  # type: ignore[attr-defined]
        assert len(calls) == 1
        rendered = "".join(
            traceback.format_exception(
                type(exception), exception, exception.__traceback__
            )
        )
        assert SECRET not in str(exception)
        assert SECRET not in rendered
    finally:
        await adapter.aclose()
