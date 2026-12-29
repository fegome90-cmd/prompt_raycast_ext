"""Unit tests for the Ollama raw httpx adapter."""

from __future__ import annotations

import json
import traceback
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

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
from hemdov.infrastructure.llm.ollama_adapter import OllamaAdapter
from hemdov.infrastructure.llm.profile_loader import ProviderProfileConfig

CONTENT = '{"improved_prompt": "synthetic ollama prompt"}'
SECRET = "sk-" + "synthetic-ollama-secret-value"


def _make_profile(
    *,
    profile_id: str = "local-ollama",
    model: str = "qwen3:8b",
    base_url: str = "http://localhost:11434",
    temperature: float = 0.1,
    max_tokens: int = 512,
    supports_json_mode: bool = True,
    extra_body: dict[str, Any] | None = None,
    api_key: str | None = None,
) -> ProviderProfileConfig:
    spec = ModelSpec(
        profile_id=profile_id,
        provider="ollama",
        model=model,
        protocol=ProviderProtocol.OLLAMA,
        temperature=temperature,
        max_tokens=max_tokens,
        supports_json_mode=supports_json_mode,
    )
    return ProviderProfileConfig(
        spec=spec,
        base_url=base_url,
        api_key_env=None,
        api_key=SecretStr(api_key) if api_key is not None else None,
        available=True,
        extra_body=dict(extra_body or {}),
    )


def _ollama_response(
    *,
    content: Any = CONTENT,
    done: Any = True,
    include_done_reason: bool = True,
    done_reason: Any = "stop",
    include_counts: bool = True,
    prompt_eval_count: Any = 11,
    eval_count: Any = 7,
) -> httpx.Response:
    payload: dict[str, Any] = {
        "model": "qwen3:8b",
        "message": {"role": "assistant", "content": content},
        "done": done,
    }
    if include_done_reason:
        payload["done_reason"] = done_reason
    if include_counts:
        payload["prompt_eval_count"] = prompt_eval_count
        payload["eval_count"] = eval_count
    return httpx.Response(200, json=payload)


@pytest.mark.asyncio
async def test_ollama_single_post_payload_headers_and_metadata() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "POST"
        assert str(request.url) == "http://localhost:11434/api/chat"
        assert request.headers["content-type"] == "application/json"
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["model"] == "qwen3:8b"
        assert body["messages"] == [
            {"role": "system", "content": "synthetic system"},
            {"role": "user", "content": "synthetic user"},
        ]
        assert body["stream"] is False
        assert body["format"] == "json"
        assert body["options"] == {
            "temperature": 0.1,
            "num_predict": 512,
        }
        assert "response_format" not in body
        assert "max_tokens" not in body
        return _ollama_response()

    profile = _make_profile(base_url="http://localhost:11434/")
    adapter = OllamaAdapter(profile, transport=httpx.MockTransport(handler))
    try:
        assert adapter.model_spec == profile.spec
        response = await adapter.generate_structured(
            system_prompt="synthetic system",
            user_prompt="synthetic user",
        )
        assert len(calls) == 1
        assert response.raw_text == CONTENT
        assert response.metadata.provider == "ollama"
        assert response.metadata.model == "qwen3:8b"
        assert response.metadata.profile_id == "local-ollama"
        assert response.metadata.input_tokens == 11
        assert response.metadata.output_tokens == 7
        assert response.metadata.http_requests == 1
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
async def test_ollama_json_mode_false_extra_body_and_max_tokens_override() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = json.loads(request.content)
        assert "format" not in body
        assert body["keep_alive"] == "5m"
        assert body["options"]["num_predict"] == 128
        return _ollama_response()

    profile = _make_profile(
        supports_json_mode=False,
        extra_body={"keep_alive": "5m"},
    )
    adapter = OllamaAdapter(profile, transport=httpx.MockTransport(handler))
    try:
        response = await adapter.generate_structured(
            system_prompt="s",
            user_prompt="u",
            max_tokens=128,
        )
        assert response.raw_text == CONTENT
        assert len(calls) == 1
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
async def test_ollama_done_reason_missing_is_accepted() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _ollama_response(include_done_reason=False)

    adapter = OllamaAdapter(
        _make_profile(), transport=httpx.MockTransport(handler)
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
@pytest.mark.parametrize(
    "scenario,expected_error,expected_status,expected_code",
    [
        ("length", LLMIncompleteResponseError, 502, "llm_incomplete_response"),
        ("error_reason", LLMIncompleteResponseError, 502, "llm_incomplete_response"),
        ("not_done", LLMIncompleteResponseError, 502, "llm_incomplete_response"),
        ("missing_done", LLMIncompleteResponseError, 502, "llm_incomplete_response"),
        ("empty_content", LLMIncompleteResponseError, 502, "llm_incomplete_response"),
        ("non_string_content", LLMIncompleteResponseError, 502, "llm_incomplete_response"),
        ("non_dict_message", LLMIncompleteResponseError, 502, "llm_incomplete_response"),
        ("non_json", LLMIncompleteResponseError, 502, "llm_incomplete_response"),
        ("json_list", LLMIncompleteResponseError, 502, "llm_incomplete_response"),
        ("connect_error", LLMUpstreamUnavailableError, 503, "llm_unavailable"),
        ("network_error", LLMUpstreamUnavailableError, 503, "llm_unavailable"),
        ("read_timeout", LLMUpstreamTimeoutError, 504, "llm_timeout"),
        ("401", LLMAuthenticationError, 502, "llm_authentication_failed"),
        ("402", LLMInsufficientBalanceError, 502, "llm_insufficient_balance"),
        ("429", LLMRateLimitError, 429, "llm_rate_limited"),
        ("503", LLMUpstreamUnavailableError, 503, "llm_unavailable"),
        ("500", LLMUpstreamFailureError, 502, "llm_upstream_error"),
        ("302", LLMUpstreamFailureError, 502, "llm_upstream_error"),
    ],
)
async def test_ollama_errors_single_post_and_zero_secret_leakage(
    scenario: str,
    expected_error: type[Exception],
    expected_status: int,
    expected_code: str,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if scenario == "length":
            return _ollama_response(done_reason="length")
        if scenario == "error_reason":
            return _ollama_response(done_reason="error")
        if scenario == "not_done":
            return _ollama_response(done=False)
        if scenario == "missing_done":
            response = _ollama_response()
            payload = json.loads(response.content)
            payload.pop("done", None)
            return httpx.Response(200, json=payload)
        if scenario == "empty_content":
            return _ollama_response(content="   ")
        if scenario == "non_string_content":
            return _ollama_response(content={"nested": "value"})
        if scenario == "non_dict_message":
            return httpx.Response(
                200,
                json={"done": True, "done_reason": "stop", "message": "synthetic"},
            )
        if scenario == "non_json":
            return httpx.Response(200, text="not-json synthetic")
        if scenario == "json_list":
            return httpx.Response(200, json=["not", "a", "dict"])
        if scenario == "connect_error":
            raise httpx.ConnectError(f"connect leaking {SECRET}", request=request)
        if scenario == "network_error":
            raise httpx.ReadError(f"network leaking {SECRET}", request=request)
        if scenario == "read_timeout":
            raise httpx.ReadTimeout(f"timeout leaking {SECRET}", request=request)
        if scenario in ("401", "402", "429", "503", "500"):
            return httpx.Response(
                int(scenario),
                text=f"upstream body leaking {SECRET}",
            )
        if scenario == "302":
            return httpx.Response(
                302, headers={"location": "https://example.invalid/never"}
            )
        raise AssertionError(f"unknown scenario: {scenario}")

    adapter = OllamaAdapter(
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt_count,eval_count,expected_input,expected_output",
    [
        (True, False, None, None),
        ("11", 7.0, None, None),
        (None, None, None, None),
        (0, 5, 0, 5),
    ],
)
async def test_ollama_token_usage_extraction_strict_int_only(
    prompt_count: Any,
    eval_count: Any,
    expected_input: int | None,
    expected_output: int | None,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if prompt_count is None and eval_count is None:
            return _ollama_response(include_counts=False)
        return _ollama_response(
            prompt_eval_count=prompt_count,
            eval_count=eval_count,
        )

    adapter = OllamaAdapter(
        _make_profile(), transport=httpx.MockTransport(handler)
    )
    try:
        response = await adapter.generate_structured(
            system_prompt="s", user_prompt="u"
        )
        assert response.metadata.input_tokens == expected_input
        assert response.metadata.output_tokens == expected_output
        assert len(calls) == 1
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_max_tokens", [True, False, 0, -1, 384001, "10", 10.0]
)
async def test_ollama_rejects_invalid_max_tokens_before_http(
    bad_max_tokens: Any,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _ollama_response()

    adapter = OllamaAdapter(
        _make_profile(), transport=httpx.MockTransport(handler)
    )
    try:
        with pytest.raises(ValueError, match="max_tokens"):
            await adapter.generate_structured(
                system_prompt="s",
                user_prompt="u",
                max_tokens=bad_max_tokens,
            )
        assert len(calls) == 0
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
async def test_ollama_accepts_large_non_deepseek_max_tokens() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = json.loads(request.content)
        assert body["options"]["num_predict"] == 2001
        return _ollama_response()

    adapter = OllamaAdapter(
        _make_profile(), transport=httpx.MockTransport(handler)
    )
    try:
        await adapter.generate_structured(
            system_prompt="s",
            user_prompt="u",
            max_tokens=2001,
        )
        assert len(calls) == 1
    finally:
        await adapter.aclose()


@pytest.mark.asyncio
async def test_ollama_never_sends_authorization_header_even_if_profile_has_key() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert "authorization" not in request.headers
        return _ollama_response()

    profile = _make_profile(api_key=SECRET)
    adapter = OllamaAdapter(profile, transport=httpx.MockTransport(handler))
    try:
        response = await adapter.generate_structured(
            system_prompt="s", user_prompt="u"
        )
        assert response.raw_text == CONTENT
        assert len(calls) == 1
    finally:
        await adapter.aclose()
