"""Full negative and production-parity tests for the Phase 3 eval runner."""

from __future__ import annotations

import asyncio
import copy
import gzip
import json
import os
import subprocess
import sys
import textwrap
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import httpx
import pytest
from pydantic import SecretStr

os.environ.setdefault("HEMDOV_DISABLE_DOTENV", "1")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")

import eval.src.engine_comparison_eval as mod
from api.quality_gates import GateSeverity
from eval.src.eval_dataset_adapter import EvalCase
from hemdov.domain.entities.prompt_artifact import PromptArtifact
from hemdov.domain.errors import (
    InferenceCircuitOpenError,
    LLMAuthenticationError,
    LLMIncompleteResponseError,
    LLMInsufficientBalanceError,
    LLMUpstreamTimeoutError,
    LLMUpstreamUnavailableError,
)
from hemdov.infrastructure.adapters import deepseek_adapter as deepseek_adapter_module
from hemdov.infrastructure.llm.profile_loader import (
    LoadedProfiles,
    ProviderProfileConfig,
    TransportPolicy,
)
from hemdov.infrastructure.config import Settings
from hemdov.domain.value_objects.model_spec import ModelSpec, ProviderProtocol
from hemdov.domain.value_objects import (
    PROMPT_BUNDLE_SCHEMA_VERSION,
    PromptBundle,
    PromptDemo,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BUNDLE_PATH = _REPO_ROOT / "models/prompt_bundle_v1.json"
_OTHER_GUARD_KEYS = (
    "LITELLM_LOCAL_MODEL_COST_MAP",
    "LITELLM_MODE",
    "PYTHON_DOTENV_DISABLED",
    "HEMDOV_DISABLE_DOTENV",
)
_REGION_KEYS = (
    "DATASET",
    "EXECUTION_ENGINE",
    "LLM_PROVIDER",
    "LLM_MODEL",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_API_BASE",
)


def _clean_env(
    extra: dict[str, str] | None = None,
    *,
    include_home: bool = True,
) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in set(mod.RESTART_SENSITIVE_ENV_KEYS)
        and key not in _OTHER_GUARD_KEYS
    }
    env["PYTHONPATH"] = str(_REPO_ROOT)
    if include_home:
        env.setdefault("HOME", os.environ.get("HOME", "/tmp"))
    if extra:
        env.update(extra)
    return env


def _minimal_clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(_REPO_ROOT),
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    if extra:
        env.update(extra)
    return env


def _settings(**overrides: Any) -> Settings:
    fields: dict[str, Any] = {
        "EXECUTION_ENGINE": "dspy",
        "LLM_PROVIDER": "deepseek",
        "LLM_MODEL": "deepseek-flash",
        "DEEPSEEK_API_KEY": "sk-synthetic-dedicated-key",
        "DEEPSEEK_API_BASE": "https://api.deepseek.com",
        "PROMPT_BUNDLE_MAX_DEMOS": 2,
        "INFERENCE_BREAKER_MAX_FAILURES": 5,
        "INFERENCE_BREAKER_COOLDOWN_SECONDS": 60.0,
    }
    fields.update(overrides)
    return mod._IsolatedSettings(_env_file=None, **fields)


def _profile_config(
    *,
    profile_id: str = "deepseek-eval",
    provider: str = "deepseek",
    model: str = "deepseek-flash",
    protocol: ProviderProtocol = ProviderProtocol.OPENAI_COMPATIBLE,
    base_url: str = "https://api.deepseek.com",
    temperature: float = 0.0,
    max_tokens: int = 2000,
    available: bool = True,
) -> ProviderProfileConfig:
    spec = ModelSpec(
        profile_id=profile_id,
        provider=provider,
        model=model,
        protocol=protocol,
        temperature=temperature,
        max_tokens=max_tokens,
        supports_json_mode=True,
    )
    return ProviderProfileConfig(
        spec=spec,
        base_url=base_url,
        api_key_env="DEEPSEEK_API_KEY",
        api_key=SecretStr("sk-" + "synthetic"),
        available=available,
        transport_policy=TransportPolicy(),
        extra_body={},
        proxy_url=None,
    )


def _text_case(
    *,
    min_length: int = 50,
    must_not_contain: list[str] | None = None,
    must_not_have_placeholders: bool = True,
    must_not_be_chatty: bool = True,
    should_contain: list[str] | None = None,
    min_confidence: float = 0.5,
) -> EvalCase:
    return EvalCase(
        case_id="synthetic-text",
        input="synthetic input",
        context="",
        expected_complexity="simple",
        template_id="improved_prompt_md",
        expect_json=False,
        asserts={
            "minFinalPromptLength": min_length,
            "maxQuestions": 2,
            "minConfidence": min_confidence,
            "mustNotContain": list(must_not_contain or []),
            "mustNotHavePlaceholders": must_not_have_placeholders,
            "mustNotBeChatty": must_not_be_chatty,
            "shouldContain": list(should_contain or []),
        },
    )


def _json_case() -> EvalCase:
    return EvalCase(
        case_id="synthetic-json",
        input="synthetic json input",
        context="",
        expected_complexity="complex",
        template_id="json",
        expect_json=True,
        asserts={
            "minFinalPromptLength": 50,
            "maxQuestions": 2,
            "minConfidence": 0.5,
            "mustNotContain": ["as an ai"],
            "mustNotHavePlaceholders": True,
            "mustNotBeChatty": True,
            "shouldContain": [],
        },
    )


def _artifact(
    *,
    improved_prompt: str | None = None,
    confidence: float | None = 0.9,
) -> PromptArtifact:
    return PromptArtifact(
        improved_prompt=improved_prompt
        or (
            "Act as a systems architect. Define clear objectives, constraints "
            "and verification steps for the requested design. Organize the "
            "answer in phases with explicit inputs, deliverables and measurable "
            "acceptance criteria. Keep reasoning structured and verify assumptions."
        ),
        role="Systems architect",
        directive="Define clear objectives and constraints.",
        framework="decomposition",
        guardrails=("State assumptions explicitly", "Verify constraints"),
        reasoning="Synthetic test artifact.",
        confidence=confidence,
    )


def _budget(
    *,
    committed: float = 0.0,
    max_budget: float | None = None,
    enabled: bool = False,
    max_tokens: int = 2000,
) -> mod._RunBudget:
    rates = mod.resolve_rates("deepseek", "deepseek-flash")
    assert rates is not None
    return mod._RunBudget(
        rates=rates,
        max_budget_usd=max_budget,
        committed_spend_usd=committed,
        enabled=enabled,
        max_tokens=max_tokens,
    )


def _request(content_size: int = 100) -> httpx.Request:
    payload = {
        "model": "deepseek-flash",
        "messages": [{"role": "user", "content": "x" * content_size}],
        "max_tokens": 2000,
    }
    return httpx.Request(
        "POST",
        "https://api.deepseek.com/chat/completions",
        headers={"content-type": "application/json"},
        content=json.dumps(payload).encode("utf-8"),
    )


def _request_with_reserved_cost_0042() -> httpx.Request:
    payload: dict[str, Any] = {
        "model": "deepseek-flash",
        "messages": [{"role": "user", "content": ""}],
        "max_tokens": 2000,
    }
    padding = 6000 - len(json.dumps(payload).encode("utf-8"))
    payload["messages"][0]["content"] = "x" * padding
    content = json.dumps(payload).encode("utf-8")
    assert len(content) == 6000
    return httpx.Request(
        "POST",
        "https://api.deepseek.com/chat/completions",
        headers={"content-type": "application/json"},
        content=content,
    )


def _wire_response(
    content: str | None = None,
    *,
    status: int = 200,
    body: Any | None = None,
    usage: Any | None = None,
) -> httpx.Response:
    if body is None:
        if content is None:
            content = mod._mock_direct_content()
        payload: Any = mod._openai_response_payload(content)
        if usage is not None:
            payload["usage"] = usage
        body = payload
    if isinstance(body, (bytes, bytearray)):
        return httpx.Response(status, content=bytes(body))
    return httpx.Response(status, json=body)


class _SyncStream(httpx.SyncByteStream):
    def __init__(
        self,
        chunks: list[bytes],
        *,
        error: BaseException | None = None,
        flag: dict[str, bool] | None = None,
        close_error: BaseException | None = None,
    ) -> None:
        self._chunks = chunks
        self._error = error
        self._flag = flag
        self._close_error = close_error

    def __iter__(self):
        for chunk in self._chunks:
            yield chunk
        if self._error is not None:
            raise self._error

    def close(self) -> None:
        if self._flag is not None:
            self._flag["closed"] = True
        if self._close_error is not None:
            raise self._close_error


class _AsyncStream(httpx.AsyncByteStream):
    def __init__(
        self,
        chunks: list[bytes],
        *,
        error: BaseException | None = None,
        flag: dict[str, bool] | None = None,
    ) -> None:
        self._chunks = chunks
        self._error = error
        self._flag = flag

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk
        if self._error is not None:
            raise self._error

    async def aclose(self) -> None:
        if self._flag is not None:
            self._flag["closed"] = True


def _run_wire(
    kind: str,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    budget: mod._RunBudget,
    request: httpx.Request | None = None,
) -> tuple[mod.AttemptWireState, httpx.Response | None, BaseException | None]:
    state = mod.AttemptWireState()
    req = request or _request()
    if kind == "sync":
        inner: httpx.BaseTransport = httpx.MockTransport(handler)
        transport = mod.RecordingSyncTransport(
            inner, state=state, budget=budget, clock=lambda: 1.0
        )
        try:
            response = transport.handle_request(req)
            return (state, response, None)
        except BaseException as exc:
            return (state, None, exc)
    inner_async: httpx.AsyncBaseTransport = httpx.MockTransport(handler)
    transport_async = mod.RecordingAsyncTransport(
        inner_async, state=state, budget=budget, clock=lambda: 1.0
    )

    async def _go() -> httpx.Response:
        return await transport_async.handle_async_request(req)

    try:
        return (state, asyncio.run(_go()), None)
    except BaseException as exc:
        return (state, None, exc)


def _classify_wire(
    kind: str,
    state: mod.AttemptWireState,
    budget: mod._RunBudget,
    accumulator: mod._EngineAccumulator,
    *,
    case: EvalCase | None = None,
    result: Any = None,
    exception: BaseException | None = None,
):
    cost_usd = mod._account_attempt_spend(state, budget, accumulator)
    engine = "dspy" if kind == "sync" else "direct"
    return mod._classify_and_build_attempt(
        case or _text_case(),
        engine,
        repeat_index=0,
        result=result,
        exception=exception,
        state=state,
        e2e_latency_ms=10.0,
        cost_usd=cost_usd,
        accumulator=accumulator,
    )


def _summary(**overrides: Any) -> mod.EngineSummary:
    fields: dict[str, Any] = {
        "case_count": 40,
        "attempt_count": 40,
        "contract_pass_count": 40,
        "contract_pass_rate": 1.0,
        "json_case_count": 4,
        "json_format_pass_count": 4,
        "json_format_pass_rate": 1.0,
        "min_http_posts_per_attempt": 1,
        "max_http_posts_per_attempt": 1,
        "p50_latency_ms": 100.0,
        "p95_latency_ms": 100.0,
        "total_prompt_tokens": 20000,
        "total_completion_tokens": 12000,
        "total_cache_hit_tokens": 0,
        "total_cost_usd": 0.02,
        "reserved_unpriced_spend_usd": 0.0,
        "unpriced_failed_attempts_count": 0,
        "unhandled_5xx_count": 0,
        "diagnostic_min_confidence_pass_rate": 1.0,
        "diagnostic_should_contain_avg": 0.5,
    }
    fields.update(overrides)
    return mod.EngineSummary(**fields)


def _comparisons() -> list[dict[str, Any]]:
    return [
        {
            "direct": {"case_id": f"case-{index:02d}"},
            "dspy": {"case_id": f"case-{index:02d}"},
        }
        for index in range(40)
    ]


def _attempt(**overrides: Any) -> mod.AttemptRecord:
    fields: dict[str, Any] = {
        "repeat_index": 0,
        "e2e_latency_ms": 10.0,
        "wire_latency_ms": 10.0,
        "attempted_http_posts": 1,
        "completed_http_posts": 1,
        "http_status": 200,
        "usage_present": True,
        "prompt_tokens": 500,
        "completion_tokens": 300,
        "cache_hit_tokens": 0,
        "cost_usd": 0.00051,
        "contract_pass": True,
        "json_format_pass": None,
        "text_completeness_pass": True,
        "diagnostic_min_confidence_pass": True,
        "diagnostic_should_contain_ratio": 1.0,
        "quality_gates_v0_1_pass": True,
        "quality_gates_v0_2_warnings": [],
        "failure_kind": None,
        "failure_detail": None,
    }
    fields.update(overrides)
    return mod.AttemptRecord(**fields)


def _patch_live_models(
    monkeypatch: pytest.MonkeyPatch,
    clock: mod._VirtualClock,
    *,
    sync_content: str | None = None,
    direct_content: str | None = None,
) -> dict[str, int]:
    counts = {"sync": 0, "async": 0}
    dspy_content = sync_content if sync_content is not None else mod._mock_dspy_content()
    direct_text = (
        direct_content if direct_content is not None else mod._mock_direct_content()
    )

    def sync_handler(request: httpx.Request) -> httpx.Response:
        counts["sync"] += 1
        clock.advance()
        return httpx.Response(
            200, json=mod._openai_response_payload(dspy_content)
        )

    def async_handler(request: httpx.Request) -> httpx.Response:
        counts["async"] += 1
        clock.advance()
        return httpx.Response(
            200, json=mod._openai_response_payload(direct_text)
        )

    monkeypatch.setattr(
        mod,
        "_live_sync_inner_transport",
        lambda: httpx.MockTransport(sync_handler),
    )
    monkeypatch.setattr(
        mod,
        "_live_async_inner_transport",
        lambda _profile: httpx.MockTransport(async_handler),
    )
    monkeypatch.setattr(mod, "_resolve_live_clock", lambda: clock)
    return counts


def _live_argv(output: Path, *, repeats: int = 1, budget: str = "0.30") -> list[str]:
    return [
        "--mode",
        "live",
        "--confirm-live-spend",
        "--repeats",
        str(repeats),
        "--max-budget-usd",
        budget,
        "--bundle",
        str(_BUNDLE_PATH),
        "--output",
        str(output),
    ]


# ---------------------------------------------------------------------------
# Dry-run end-to-end, schema, refusals, isolation
# ---------------------------------------------------------------------------


def test_dry_run_full_gate_schema_and_no_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_path = tmp_path / "dry-run-report.json"
    monkeypatch.chdir(tmp_path)
    cache_calls: list[dict[str, Any]] = []
    original_configure_cache = mod.dspy.configure_cache

    def _spy_configure_cache(*args: Any, **kwargs: Any) -> Any:
        cache_calls.append({"args": args, "kwargs": kwargs})
        return original_configure_cache(*args, **kwargs)

    monkeypatch.setattr(mod.dspy, "configure_cache", _spy_configure_cache)
    rc = mod.main(
        [
            "--mode",
            "dry-run",
            "--bundle",
            str(_BUNDLE_PATH),
            "--output",
            str(output_path),
        ]
    )
    assert rc == 0
    assert cache_calls
    assert cache_calls[0]["kwargs"] == {
        "enable_disk_cache": False,
        "enable_memory_cache": False,
    }
    assert not (tmp_path / "data").exists()
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["schema_version"] == "1.0"
    assert report["run_mode"] == "dry-run"
    assert isinstance(report["git_sha"], str) and report["git_sha"]
    assert report["dataset_summary"] == {
        "total_cases": 40,
        "by_complexity": {"simple": 24, "moderate": 6, "complex": 10},
        "json_cases": 4,
    }
    assert set(report["runtime_config_fingerprint"].keys()) == {
        "default_profile_id",
        "provider",
        "model",
        "protocol",
        "base_url",
        "temperature",
        "max_tokens",
        "supports_json_mode",
        "extra_body_keys",
        "extra_body_sha256",
        "proxy_configured",
        "inference_breaker_max_failures",
        "inference_breaker_cooldown_seconds",
        "instruction_version",
        "max_bundle_demos",
        "bundle_id",
        "bundle_content_sha256",
        "bundle_file_sha256",
    }
    assert len(report["runtime_config_fingerprint"]) == 18
    assert report["eval_run_policy"] == {
        "interleaved_order": True,
        "repeats": 1,
        "max_budget_usd": None,
    }
    assert set(report["eval_run_policy"].keys()) == {
        "interleaved_order",
        "repeats",
        "max_budget_usd",
    }
    assert report["gate_passed"] is True
    assert report["gate_checks"] == {
        "c1": True,
        "c2": True,
        "c3": True,
        "c4": True,
        "c5": True,
        "c6": True,
        "c7": True,
    }
    for engine_name in ("dspy", "direct"):
        summary = report["engines"][engine_name]
        assert set(summary.keys()) == {
            "case_count",
            "attempt_count",
            "contract_pass_count",
            "contract_pass_rate",
            "json_case_count",
            "json_format_pass_count",
            "json_format_pass_rate",
            "min_http_posts_per_attempt",
            "max_http_posts_per_attempt",
            "p50_latency_ms",
            "p95_latency_ms",
            "total_prompt_tokens",
            "total_completion_tokens",
            "total_cache_hit_tokens",
            "total_cost_usd",
            "reserved_unpriced_spend_usd",
            "unpriced_failed_attempts_count",
            "unhandled_5xx_count",
            "diagnostic_min_confidence_pass_rate",
            "diagnostic_should_contain_avg",
        }
        assert summary["case_count"] == 40
        assert summary["attempt_count"] == 40
        assert summary["min_http_posts_per_attempt"] == 1
        assert summary["max_http_posts_per_attempt"] == 1
        assert summary["p50_latency_ms"] == 10.0
        assert summary["p95_latency_ms"] == 10.0
        assert summary["contract_pass_count"] == 40
        assert summary["json_format_pass_rate"] == 1.0
        assert summary["total_cost_usd"] == 0.0204
        assert summary["unhandled_5xx_count"] == 0
        assert summary["unpriced_failed_attempts_count"] == 0
        assert summary["reserved_unpriced_spend_usd"] == 0.0
    assert len(report["cases"]) == 40
    assert report["cases"][0]["first_engine"] == "dspy"
    assert report["cases"][1]["first_engine"] == "direct"
    assert report["cases"][0]["dspy"]["run_order_index"] == 0
    assert report["cases"][0]["direct"]["run_order_index"] == 1
    assert report["cases"][1]["direct"]["run_order_index"] == 0
    assert report["cases"][1]["dspy"]["run_order_index"] == 1
    first_case = report["cases"][0]
    assert set(first_case.keys()) == {
        "case_id",
        "complexity",
        "expect_json",
        "first_engine",
        "dspy",
        "direct",
    }
    engine_case = first_case["dspy"]
    assert set(engine_case.keys()) == {
        "case_id",
        "complexity",
        "expect_json",
        "run_order_index",
        "attempts",
        "contract_pass",
        "json_format_pass",
        "e2e_latency_ms",
        "attempted_http_posts_min",
        "attempted_http_posts_max",
        "total_cost_usd",
        "diagnostic_min_confidence_pass",
        "diagnostic_should_contain_ratio",
    }
    attempt = engine_case["attempts"][0]
    assert set(attempt.keys()) == {
        "repeat_index",
        "e2e_latency_ms",
        "wire_latency_ms",
        "attempted_http_posts",
        "completed_http_posts",
        "http_status",
        "usage_present",
        "prompt_tokens",
        "completion_tokens",
        "cache_hit_tokens",
        "cost_usd",
        "contract_pass",
        "json_format_pass",
        "text_completeness_pass",
        "diagnostic_min_confidence_pass",
        "diagnostic_should_contain_ratio",
        "quality_gates_v0_1_pass",
        "quality_gates_v0_2_warnings",
        "failure_kind",
        "failure_detail",
    }
    assert attempt["json_format_pass"] is None
    assert attempt["text_completeness_pass"] is True
    json_case = next(
        case for case in report["cases"] if case["case_id"] == "complex-007"
    )
    assert json_case["expect_json"] is True
    assert json_case["direct"]["json_format_pass"] is True
    assert json_case["direct"]["attempts"][0]["text_completeness_pass"] is None
    assert json_case["dspy"]["json_format_pass"] is True
    assert json_case["dspy"]["attempts"][0]["text_completeness_pass"] is None
    serialized = json.dumps(report, ensure_ascii=False)
    for forbidden in ("Bearer ", "sk-", "raw_content_text", "request_headers"):
        assert forbidden not in serialized
    for forbidden_key in (
        "headers",
        "request_headers",
        "response_headers",
        "raw_body",
        "raw_content_text",
        "api_key",
        "authorization",
    ):
        assert forbidden_key not in serialized


def test_dry_run_mocks_are_protocol_compatible() -> None:
    direct = mod._mock_direct_content()
    parsed = json.loads(direct)
    assert isinstance(parsed, dict)
    assert parsed["framework"] == "decomposition"
    assert isinstance(parsed["guardrails"], list)
    dspy_content = mod._mock_dspy_content()
    with pytest.raises(json.JSONDecodeError):
        json.loads(dspy_content)
    assert "[[ ## improved_prompt ## ]]" in dspy_content
    assert "[[ ## guardrails ## ]]" in dspy_content
    assert "[[ ## completed ## ]]" in dspy_content
    assert "sure," not in mod._MOCK_IMPROVED_PROMPT.lower()
    assert "prompt" not in mod._MOCK_IMPROVED_PROMPT.lower()


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--output", str(mod.LIVE_REPORT_PATH)],
        ["--confirm-live-spend", "--output", "__TMP_OUT__"],
        ["--max-budget-usd", "0.30", "--output", "__TMP_OUT__"],
        ["--repeats", "2", "--output", "__TMP_OUT__"],
    ],
)
def test_dry_run_refusals(
    tmp_path: Path, extra_args: list[str]
) -> None:
    out = tmp_path / "out.json"
    args = ["--mode", "dry-run", "--bundle", str(_BUNDLE_PATH)]
    for item in extra_args:
        args.append(str(out) if item == "__TMP_OUT__" else item)
    rc = mod.main(args)
    assert rc == 2
    assert not out.exists()


# ---------------------------------------------------------------------------
# Production-parity config & live preflight
# ---------------------------------------------------------------------------


def test_dspy_production_parity_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    original_create = mod.create_deepseek_adapter
    original_selector = mod.StrategySelector
    original_context = mod.dspy.context

    def _create_spy(**kwargs: Any) -> Any:
        captured["create_kwargs"] = kwargs
        lm = original_create(**kwargs)
        captured["lm"] = lm
        return lm

    class _SelectorSpy:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["selector_args"] = args
            captured["selector_kwargs"] = kwargs
            self._inner = original_selector(*args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    def _context_spy(*args: Any, **kwargs: Any):
        captured["context_kwargs"] = kwargs
        return original_context(*args, **kwargs)

    monkeypatch.setattr(mod, "create_deepseek_adapter", _create_spy)
    monkeypatch.setattr(mod, "StrategySelector", _SelectorSpy)
    monkeypatch.setattr(mod.dspy, "context", _context_spy)

    virtual_clock = mod._VirtualClock()
    case = _text_case()
    state, budget, accumulator = (
        mod.AttemptWireState(),
        _budget(),
        mod._EngineAccumulator(),
    )
    dummy_recording = mod.RecordingSyncTransport(
        httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json=mod._openai_response_payload(mod._mock_dspy_content()),
            )
        ),
        state=mod.AttemptWireState(),
        budget=_budget(),
    )
    with mod._patched_default_httpx_client(dummy_recording):
        client = deepseek_adapter_module.DefaultHttpxClient()
        timeout = client.timeout
        assert client.follow_redirects is False
        assert client._trust_env is False
        assert timeout.connect == 10.0
        assert timeout.read == 60.0
        assert timeout.write == 10.0
        assert timeout.pool == 5.0
        client.close()

    # _run_dspy_attempt creates its own state; invoke it with dry-run mocks.
    record, wire_state, _latency = mod._run_dspy_attempt(
        case,
        dspy_model="deepseek-flash",
        dspy_api_key="sk-synthetic",
        dspy_api_base="https://api.deepseek.com",
        budget=budget,
        accumulator=accumulator,
        clock=virtual_clock,
        mode="dry-run",
        virtual_clock=virtual_clock,
    )
    assert record.contract_pass is True
    assert state.attempted_http_posts == 0
    assert wire_state.attempted_http_posts == 1
    assert captured["create_kwargs"] == {
        "model": "deepseek-flash",
        "api_key": "sk-synthetic",
        "api_base": "https://api.deepseek.com",
        "temperature": 0.0,
        "use_v3_signature": True,
        "strict_api_route": True,
    }
    assert captured["selector_kwargs"] == {
        "use_nlac": False,
        "complex_enabled": False,
    }
    assert isinstance(
        captured["context_kwargs"]["adapter"],
        deepseek_adapter_module.DeepSeekNoFallbackChatAdapter,
    )
    assert captured["context_kwargs"]["lm"] is captured["lm"]
    lm = captured["lm"]
    assert lm.temperature == 0.0
    assert lm.max_tokens == 2000
    assert lm._strict_api_route is True
    assert lm.use_v3_signature is True
    assert lm.client.max_retries == 0


def test_direct_production_parity_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    original_use_case = mod.ImprovePromptUseCase

    class _UseCaseSpy(original_use_case):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["use_case_args"] = args
            captured["use_case_kwargs"] = kwargs
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(mod, "ImprovePromptUseCase", _UseCaseSpy)
    virtual_clock = mod._VirtualClock()
    settings = _settings(
        INFERENCE_BREAKER_MAX_FAILURES=3,
        INFERENCE_BREAKER_COOLDOWN_SECONDS=12.5,
    )
    loaded = LoadedProfiles(
        default_profile_id="deepseek-eval",
        profiles=(_profile_config(),),
    )
    loaded_bundle = mod._load_bundle_for_path(_BUNDLE_PATH)
    budget = _budget()
    accumulator = mod._EngineAccumulator()
    breaker = mod.KeyedCircuitBreaker(max_failures=3, cooldown_seconds=12.5)
    record, wire_state, _latency = asyncio.run(
        mod._run_direct_attempt(
            _text_case(),
            loaded_profiles=loaded,
            loaded_bundle=loaded_bundle,
            settings=settings,
            budget=budget,
            accumulator=accumulator,
            inference_breaker=breaker,
            persistence_breaker=mod.KeyedCircuitBreaker(
                max_failures=5, cooldown_seconds=300.0
            ),
            clock=virtual_clock,
            mode="dry-run",
            virtual_clock=virtual_clock,
        )
    )
    assert record.contract_pass is True
    assert wire_state.attempted_http_posts == 1
    kwargs = captured["use_case_kwargs"]
    assert kwargs["total_timeout_seconds"] == 119.0
    assert kwargs["inference_timeout_seconds"] == 115.0
    assert kwargs["sqlite_enabled"] is False
    assert kwargs["metrics_calculator"] is None
    assert kwargs["prompt_bundle"].bundle_id == loaded_bundle.bundle.bundle_id
    assert kwargs["max_bundle_demos"] == 2
    assert kwargs["inference_breaker"] is breaker


def test_live_default_profile_validation_and_breaker_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod._validate_live_default_profile(
            LoadedProfiles(default_profile_id=None, profiles=())
        )
    base = _profile_config()
    for drifted in (
        ProviderProfileConfig(
            spec=base.spec,
            base_url=base.base_url,
            api_key_env=base.api_key_env,
            api_key=base.api_key,
            available=False,
        ),
        _profile_config(provider="openai"),
        _profile_config(model="deepseek-v4-flash"),
        _profile_config(base_url="https://api.deepseek.com/v1"),
        _profile_config(temperature=0.3),
        _profile_config(max_tokens=1000),
        _profile_config(protocol=ProviderProtocol.OLLAMA),
    ):
        loaded = LoadedProfiles(
            default_profile_id=drifted.spec.profile_id,
            profiles=(drifted,),
        )
        with pytest.raises(mod.UnsupportedEvalAdapterError):
            mod._validate_live_default_profile(loaded)

    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "EXECUTION_ENGINE=dspy",
                "LLM_PROVIDER=deepseek",
                "LLM_MODEL=deepseek-flash",
                "DEEPSEEK_API_KEY=sk-synthetic-dedicated-key",
                "DEEPSEEK_API_BASE=https://api.deepseek.com",
                "PROMPT_BUNDLE_MAX_DEMOS=2",
                "INFERENCE_BREAKER_MAX_FAILURES=3",
                "INFERENCE_BREAKER_COOLDOWN_SECONDS=12.5",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "_REPO_ROOT", tmp_path)
    clock = mod._VirtualClock()
    counts = _patch_live_models(monkeypatch, clock)
    load_calls: list[Settings] = []
    original_load_profiles = mod.load_profiles

    def _profiles_spy(settings_arg: Settings) -> LoadedProfiles:
        load_calls.append(settings_arg)
        return original_load_profiles(settings_arg)

    use_case_kwargs: list[dict[str, Any]] = []
    original_use_case = mod.ImprovePromptUseCase

    class _UseCaseSpy(original_use_case):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            use_case_kwargs.append(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(mod, "load_profiles", _profiles_spy)
    monkeypatch.setattr(mod, "ImprovePromptUseCase", _UseCaseSpy)
    output = tmp_path / "live-report.json"
    rc = mod.main(
        _live_argv(output),
        inherited_env={
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "LITELLM_MODE": "PRODUCTION",
        },
    )
    assert rc == 0
    assert len(load_calls) == 1 and load_calls[0].INFERENCE_BREAKER_MAX_FAILURES == 3
    assert counts == {"sync": 40, "async": 40}
    assert os.environ.get("PYTHON_DOTENV_DISABLED") == "1"
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["run_mode"] == "live"
    assert report["gate_passed"] is True
    assert report["eval_run_policy"] == {
        "interleaved_order": True,
        "repeats": 1,
        "max_budget_usd": 0.30,
    }
    assert report["runtime_config_fingerprint"][
        "inference_breaker_max_failures"
    ] == 3
    assert report["runtime_config_fingerprint"][
        "inference_breaker_cooldown_seconds"
    ] == 12.5
    assert use_case_kwargs
    breaker = use_case_kwargs[0]["inference_breaker"]
    assert breaker._max_failures == 3
    assert breaker._cooldown_seconds == 12.5


@pytest.mark.parametrize(
    "overrides",
    [
        {"EXECUTION_ENGINE": "direct"},
        {"LLM_PROVIDER": "openai"},
        {"LLM_PROVIDER": " deepseek "},
        {"LLM_MODEL": "deepseek-chat"},
        {"DEEPSEEK_API_KEY": None},
        {"DEEPSEEK_API_KEY": "wrong-prefix"},
        {"DEEPSEEK_API_BASE": None},
        {"DEEPSEEK_API_BASE": "https://api.deepseek.com/v1"},
        {"DEEPSEEK_API_BASE": "https://example.invalid"},
    ],
)
def test_validate_dspy_baseline_readiness_rejects(
    overrides: dict[str, Any],
) -> None:
    settings = _settings(**overrides)
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.validate_dspy_baseline_readiness(settings)


def test_validate_dspy_baseline_readiness_accepts_valid_and_closes_client() -> None:
    settings = _settings()
    assert mod.validate_dspy_baseline_readiness(settings) == (
        "deepseek-flash",
        "sk-synthetic-dedicated-key",
        "https://api.deepseek.com",
    )


def test_validate_dspy_rejects_none_base_even_when_load_profiles_synthesizes(
    tmp_path: Path,
) -> None:
    settings = _settings(DEEPSEEK_API_BASE=None)
    loaded = mod.load_profiles(settings)
    assert loaded.default_profile_id is not None
    assert loaded.profiles[0].base_url == "https://api.deepseek.com"
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.validate_dspy_baseline_readiness(settings)


def test_file_backed_profile_drift_and_whitespace_provider_rejected(
    tmp_path: Path,
) -> None:
    profiles_path = tmp_path / "profiles.json"
    profiles_path.write_text(
        json.dumps(
            {
                "default_profile": "deepseek-eval",
                "profiles": [
                    {
                        "id": "deepseek-eval",
                        "provider": "deepseek",
                        "protocol": "openai_compatible",
                        "model": "deepseek-flash",
                        "base_url": "https://api.deepseek.com",
                        "api_key_env": "DEEPSEEK_API_KEY",
                        "temperature": 0.0,
                        "max_tokens": 2000,
                        "supports_json_mode": True,
                        "extra_body": {},
                        "proxy_url": None,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    drifted = _settings(
        LLM_PROFILES_PATH=str(profiles_path),
        LLM_PROVIDER="openai",
        DEEPSEEK_API_KEY="sk-synthetic-dedicated-key",
        DEEPSEEK_API_BASE="https://api.deepseek.com",
    )
    loaded = mod.load_profiles(drifted)
    assert loaded.profiles[0].provider == "deepseek"
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.validate_dspy_baseline_readiness(drifted)

    padded = _settings(
        LLM_PROFILES_PATH=str(profiles_path),
        LLM_PROVIDER=" deepseek ",
        DEEPSEEK_API_KEY="sk-synthetic-dedicated-key",
        DEEPSEEK_API_BASE="https://api.deepseek.com",
    )
    assert mod.load_profiles(padded).profiles[0].provider == "deepseek"
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.validate_dspy_baseline_readiness(padded)


def test_load_persisted_dotenv_isolation_and_rejections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "missing.env"
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.load_persisted_dotenv_settings(missing)

    masking_env = tmp_path / "masking.env"
    masking_env.write_text(
        "\n".join(
            [
                "LLM_PROVIDER=openai",
                "LLM_MODEL=deepseek-flash",
                "DEEPSEEK_API_KEY=sk-synthetic-dedicated-key",
                "DEEPSEEK_API_BASE=https://api.deepseek.com",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    settings = mod.load_persisted_dotenv_settings(masking_env)
    assert settings.LLM_PROVIDER == "openai"
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.validate_dspy_baseline_readiness(settings)

    interpolation_env = tmp_path / "interpolation.env"
    interpolation_env.write_text(
        "LLM_PROVIDER=${BASELINE_PROVIDER:-openai}\n", encoding="utf-8"
    )
    monkeypatch.setenv("BASELINE_PROVIDER", "deepseek")
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.load_persisted_dotenv_settings(interpolation_env)

    ambient_env = tmp_path / "ambient.env"
    ambient_env.write_text("API_HOST=127.0.0.1\n", encoding="utf-8")
    monkeypatch.setenv("API_PORT", "8002")
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    isolated = mod.load_persisted_dotenv_settings(ambient_env)
    assert isolated.API_PORT == 8001
    assert isolated.LLM_PROVIDER == "ollama"

    overrides_settings = mod.load_persisted_dotenv_settings(
        masking_env,
        overrides={"EXECUTION_ENGINE": "direct", "UNKNOWN_KEY": "ignored"},
    )
    assert overrides_settings.EXECUTION_ENGINE == "direct"


def test_validate_inherited_live_env_reports_only_key_names() -> None:
    with pytest.raises(mod.UnsupportedEvalAdapterError) as exc_info:
        mod.validate_inherited_live_env(
            {"HEMDOV_DISABLE_DOTENV": "1", "DEEPSEEK_API_KEY": "sk-secret-value"}
        )
    message = str(exc_info.value)
    assert "HEMDOV_DISABLE_DOTENV" in message
    assert "DEEPSEEK_API_KEY" in message
    assert "sk-secret-value" not in message
    mod.validate_inherited_live_env(
        {"LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_MODE": "PRODUCTION"}
    )
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.validate_inherited_live_env({"HEMDOV_DISABLE_DOTENV": "1"})


def test_pm2_env_hemdov_disable_dotenv_rejected() -> None:
    pm2_json = [
        {
            "name": "raycast-ext-api",
            "pm2_env": {"env": {"HEMDOV_DISABLE_DOTENV": "1", "PATH": "/bin"}},
        }
    ]
    env = pm2_json[0]["pm2_env"]["env"]
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.validate_inherited_live_env(env)


@pytest.mark.parametrize(
    "overrides",
    [
        {"API_PORT": 80},
        {"API_PORT": 8002},
        {"API_HOST": " 127.0.0.1 ", "API_PORT": 8001},
        {"API_HOST": "0.0.0.0", "ALLOW_NON_LOOPBACK_BIND": True},
        {"API_HOST": "example.com"},
    ],
)
def test_validate_cutover_server_binding_rejections(
    overrides: dict[str, Any],
) -> None:
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        mod.validate_cutover_server_binding(_settings(**overrides))


def test_validate_cutover_server_binding_accepts_loopback_8001() -> None:
    mod.validate_cutover_server_binding(
        _settings(API_HOST="127.0.0.1", API_PORT=8001)
    )
    mod.validate_cutover_server_binding(
        _settings(API_HOST="localhost", API_PORT=8001)
    )


def test_n16_isolated_constructor_and_reserved_kwargs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HEMDOV_DISABLE_DOTENV", raising=False)
    assert "HEMDOV_DISABLE_DOTENV" not in os.environ
    bad_cwd = tmp_path / "bad_cwd"
    bad_cwd.mkdir()
    (bad_cwd / ".env").write_bytes(b"\xff\xfe\x80\x81=bad\n")
    monkeypatch.chdir(bad_cwd)
    with pytest.raises(UnicodeDecodeError):
        Settings()

    valid_dotenv = tmp_path / "valid.env"
    valid_dotenv.write_text(
        "\n".join(
            [
                "LLM_PROVIDER=deepseek",
                "API_PORT=8123",
                "_env_file=/nonexistent/evil.env",
                "_secrets_dir=/nonexistent",
                "_build_sources=evil",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    loaded = mod.load_persisted_dotenv_settings(valid_dotenv)
    assert loaded.LLM_PROVIDER == "deepseek"
    assert loaded.API_PORT == 8123


def test_m18_fresh_subprocess_cold_import_isolated_from_bad_cwd_env(
    tmp_path: Path,
) -> None:
    bad_cwd = tmp_path / "bad_cwd"
    bad_cwd.mkdir()
    (bad_cwd / ".env").write_bytes(b"\xff\xfe\x80\x81=bad\n")
    valid_dotenv = tmp_path / "valid.env"
    valid_dotenv.write_text(
        "LLM_PROVIDER=deepseek\nAPI_PORT=8001\n", encoding="utf-8"
    )
    script = textwrap.dedent(
        f"""
        import os
        import eval.src.engine_comparison_eval as mod
        assert "HEMDOV_DISABLE_DOTENV" not in os.environ
        mod.validate_inherited_live_env(mod._PRE_MUTATION_INHERITED_ENV)
        settings = mod.load_persisted_dotenv_settings({str(valid_dotenv)!r})
        assert settings.LLM_PROVIDER == "deepseek"
        print("M18_OK")
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=bad_cwd,
        env=_minimal_clean_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert "M18_OK" in proc.stdout


def test_budget_preflight_formula_and_live_preflight_rejection() -> None:
    assert mod._preflight_budget_minimum(1) == Decimal("0.252")
    assert mod._preflight_budget_minimum(3) == Decimal("0.756")
    assert Decimal("0.30") >= mod._preflight_budget_minimum(1)
    assert Decimal("0.30") < mod._preflight_budget_minimum(3)
    assert Decimal("0.756") >= mod._preflight_budget_minimum(3)
    output = Path("/tmp/phase3-unused-budget-test.json")
    rc = mod.main(
        _live_argv(output, repeats=3, budget="0.30"),
        inherited_env={
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "LITELLM_MODE": "PRODUCTION",
        },
    )
    assert rc == 2
    assert not output.exists()


# ---------------------------------------------------------------------------
# Subprocess / Makefile bootstrap regressions
# ---------------------------------------------------------------------------


def test_makefile_targets_and_live_recipe_omits_dotenv_guard() -> None:
    dry = subprocess.run(
        ["make", "-n", "eval-phase3-dry"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert dry.returncode == 0
    assert "PYTHON_DOTENV_DISABLED=1" in dry.stdout
    assert "HEMDOV_DISABLE_DOTENV=1" in dry.stdout
    assert "--mode dry-run" in dry.stdout

    live_env = dict(os.environ)
    live_env["CONFIRM_LIVE_SPEND"] = "1"
    live = subprocess.run(
        ["make", "-n", "eval-phase3-live"],
        cwd=_REPO_ROOT,
        env=live_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert live.returncode == 0
    assert "PYTHON_DOTENV_DISABLED" not in live.stdout
    for key in mod.RESTART_SENSITIVE_ENV_KEYS:
        assert key not in live.stdout
    assert "--mode live" in live.stdout
    assert "--max-budget-usd 0.30" in live.stdout

    refused_env = dict(os.environ)
    refused_env["CONFIRM_LIVE_SPEND"] = ""
    refused = subprocess.run(
        ["make", "eval-phase3-live"],
        cwd=_REPO_ROOT,
        env=refused_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert refused.returncode == 2
    assert "Refusing live paid eval" in (refused.stdout + refused.stderr)


def test_main_bootstrap_clean_vs_inherited_keys(tmp_path: Path) -> None:
    missing_bundle = tmp_path / "missing-bundle.json"
    output = tmp_path / "out.json"
    args = [
        sys.executable,
        "-m",
        "eval.src.engine_comparison_eval",
        "--mode",
        "live",
        "--confirm-live-spend",
        "--repeats",
        "1",
        "--max-budget-usd",
        "0.30",
        "--bundle",
        str(missing_bundle),
        "--output",
        str(output),
    ]
    clean = subprocess.run(
        args,
        cwd=tmp_path,
        env=_minimal_clean_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert clean.returncode == 2
    assert "Restart-sensitive keys inherited" not in clean.stderr
    assert "Refusing live eval" not in clean.stderr
    assert "Persisted .env" not in clean.stderr
    assert "Prompt bundle" in clean.stderr
    assert "missing or unreadable" in clean.stderr

    for key, value in (
        ("PYTHON_DOTENV_DISABLED", "1"),
        ("HEMDOV_DISABLE_DOTENV", "1"),
    ):
        inherited = subprocess.run(
            args,
            cwd=tmp_path,
            env=_minimal_clean_env({key: value}),
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert inherited.returncode == 2
        assert "Refusing live eval" in inherited.stderr
        assert key in inherited.stderr


def test_m17_fresh_subprocess_imported_main_default_snapshot(
    tmp_path: Path,
) -> None:
    output = tmp_path / "live-subprocess-report.json"
    script = textwrap.dedent(
        f"""
        import httpx
        import eval.src.engine_comparison_eval as mod

        settings = mod._IsolatedSettings(
            _env_file=None,
            EXECUTION_ENGINE="dspy",
            LLM_PROVIDER="deepseek",
            LLM_MODEL="deepseek-flash",
            DEEPSEEK_API_KEY="sk-synthetic-dedicated-key",
            DEEPSEEK_API_BASE="https://api.deepseek.com",
            PROMPT_BUNDLE_MAX_DEMOS=2,
            INFERENCE_BREAKER_MAX_FAILURES=5,
            INFERENCE_BREAKER_COOLDOWN_SECONDS=60.0,
        )
        mod.load_persisted_dotenv_settings = lambda *_a, **_k: settings
        clock = mod._VirtualClock()
        counts = {{"sync": 0, "async": 0}}

        def sync_handler(request):
            counts["sync"] += 1
            clock.advance()
            return httpx.Response(200, json=mod._openai_response_payload(mod._mock_dspy_content()))

        def async_handler(request):
            counts["async"] += 1
            clock.advance()
            return httpx.Response(200, json=mod._openai_response_payload(mod._mock_direct_content()))

        mod._live_sync_inner_transport = lambda: httpx.MockTransport(sync_handler)
        mod._live_async_inner_transport = lambda _profile: httpx.MockTransport(async_handler)
        mod._resolve_live_clock = lambda: clock
        rc = mod.main([
            "--mode", "live",
            "--confirm-live-spend",
            "--repeats", "1",
            "--max-budget-usd", "0.30",
            "--bundle", {str(_BUNDLE_PATH)!r},
            "--output", {str(output)!r},
        ])
        assert "HEMDOV_DISABLE_DOTENV" not in mod._PRE_MUTATION_INHERITED_ENV
        assert rc == 0, rc
        assert counts == {{"sync": 40, "async": 40}}, counts
        print("M17_SUBPROCESS_OK")
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=_minimal_clean_env(
            {
                "LITELLM_LOCAL_MODEL_COST_MAP": "True",
                "LITELLM_MODE": "PRODUCTION",
            }
        ),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert "M17_SUBPROCESS_OK" in proc.stdout
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["gate_passed"] is True
    assert report["run_mode"] == "live"
    assert report["engines"]["dspy"]["min_http_posts_per_attempt"] == 1
    assert report["engines"]["direct"]["max_http_posts_per_attempt"] == 1


def test_live_zero_baseline_aborts_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings()
    monkeypatch.setattr(
        mod, "load_persisted_dotenv_settings", lambda *_a, **_k: settings
    )

    def sync_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=mod._openai_response_payload(mod._mock_dspy_content())
        )

    def async_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=mod._openai_response_payload(mod._mock_direct_content())
        )

    monkeypatch.setattr(
        mod, "_live_sync_inner_transport", lambda: httpx.MockTransport(sync_handler)
    )
    monkeypatch.setattr(
        mod,
        "_live_async_inner_transport",
        lambda _profile: httpx.MockTransport(async_handler),
    )
    monkeypatch.setattr(mod, "_resolve_live_clock", lambda: (lambda: 42.0))
    output = tmp_path / "zero-baseline.json"
    rc = mod.main(
        _live_argv(output),
        inherited_env={
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "LITELLM_MODE": "PRODUCTION",
        },
    )
    assert rc == 2
    assert not output.exists()


@pytest.mark.parametrize(
    "inherited_key",
    ["PYTHON_DOTENV_DISABLED", "HEMDOV_DISABLE_DOTENV"],
)
def test_m17_subprocess_inherited_key_rejected_before_transport(
    tmp_path: Path, inherited_key: str
) -> None:
    output = tmp_path / "never.json"
    script = textwrap.dedent(
        f"""
        import httpx
        import eval.src.engine_comparison_eval as mod

        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(200, json=mod._openai_response_payload(mod._mock_direct_content()))

        mod._live_sync_inner_transport = lambda: httpx.MockTransport(handler)
        mod._live_async_inner_transport = lambda _profile: httpx.MockTransport(handler)
        rc = mod.main([
            "--mode", "live",
            "--confirm-live-spend",
            "--repeats", "1",
            "--max-budget-usd", "0.30",
            "--bundle", {str(_BUNDLE_PATH)!r},
            "--output", {str(output)!r},
        ])
        print(rc, len(calls))
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=_minimal_clean_env(
            {
                "LITELLM_LOCAL_MODEL_COST_MAP": "True",
                "LITELLM_MODE": "PRODUCTION",
                inherited_key: "1",
            }
        ),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "2 0"


# ---------------------------------------------------------------------------
# Budget enforcement & verified cost
# ---------------------------------------------------------------------------


def test_integrated_sdk_budget_denial_through_real_adapter() -> None:
    state = mod.AttemptWireState()
    budget = _budget(committed=0.296, max_budget=0.30, enabled=True)
    dispatches: list[int] = []

    def inner_handler(request: httpx.Request) -> httpx.Response:
        dispatches.append(1)
        return httpx.Response(
            200, json=mod._openai_response_payload(mod._mock_direct_content())
        )

    recording = mod.RecordingSyncTransport(
        httpx.MockTransport(inner_handler),
        state=state,
        budget=budget,
        clock=lambda: 1.0,
    )
    original_default_client = deepseek_adapter_module.DefaultHttpxClient

    def _factory(*_args: Any, **_kwargs: Any) -> httpx.Client:
        return httpx.Client(
            transport=recording,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(60.0, connect=10.0, write=10.0, pool=5.0),
        )

    deepseek_adapter_module.DefaultHttpxClient = _factory
    try:
        adapter = mod.create_deepseek_adapter(
            model="deepseek-flash",
            api_key="sk-synthetic-dedicated-key",
            api_base="https://api.deepseek.com",
            temperature=0.0,
            use_v3_signature=True,
            strict_api_route=True,
        )
        with pytest.raises(LLMUpstreamUnavailableError):
            adapter(prompt="A" * 6000)
        adapter.client.close()
    finally:
        deepseek_adapter_module.DefaultHttpxClient = original_default_client
    assert state.budget_denied is True
    assert state.budget_denied_reason is not None
    assert state.attempted_http_posts == 0
    assert dispatches == []
    with pytest.raises(mod.BudgetExceededError):
        mod._classify_and_build_attempt(
            _text_case(),
            "dspy",
            repeat_index=0,
            result=None,
            exception=LLMUpstreamUnavailableError(),
            state=state,
            e2e_latency_ms=1.0,
            cost_usd=None,
            accumulator=mod._EngineAccumulator(),
        )


def test_integrated_dspy_attempt_budget_aborts_before_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatches: list[int] = []

    def inner_handler(request: httpx.Request) -> httpx.Response:
        dispatches.append(1)
        return httpx.Response(
            200, json=mod._openai_response_payload(mod._mock_dspy_content())
        )

    monkeypatch.setattr(
        mod,
        "_live_sync_inner_transport",
        lambda: httpx.MockTransport(inner_handler),
    )
    long_case = _text_case()
    long_case = EvalCase(
        case_id="budget",
        input="A" * 6000,
        context="",
        expected_complexity="complex",
        template_id="improved_prompt_md",
        expect_json=False,
        asserts=long_case.asserts,
    )
    budget = _budget(committed=0.296, max_budget=0.30, enabled=True)
    with pytest.raises(mod.BudgetExceededError):
        mod._run_dspy_attempt(
            long_case,
            dspy_model="deepseek-flash",
            dspy_api_key="sk-synthetic-dedicated-key",
            dspy_api_base="https://api.deepseek.com",
            budget=budget,
            accumulator=mod._EngineAccumulator(),
            clock=lambda: 0.0,
            mode="live",
            virtual_clock=None,
        )
    assert dispatches == []


def test_unpriced_post_dispatch_timeout_reserves_cost() -> None:
    budget = _budget(committed=0.0, max_budget=10.0, enabled=True)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("synthetic timeout", request=request)

    state, _response, exc = _run_wire("async", handler, budget=budget)
    assert isinstance(exc, httpx.ConnectTimeout)
    assert state.attempted_http_posts == 1
    assert state.completed_http_posts == 0
    assert state.transport_exception_kind == "timeout"
    assert state.reserved_call_cost_usd > 0.0
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(
        "async",
        state,
        budget,
        accumulator,
        exception=LLMUpstreamTimeoutError(),
    )
    assert record.failure_kind == "timeout"
    assert budget.committed_spend_usd == pytest.approx(
        state.reserved_call_cost_usd
    )
    assert accumulator.reserved_unpriced_spend_usd == pytest.approx(
        state.reserved_call_cost_usd
    )
    assert accumulator.unpriced_failed_attempts_count == 1


@pytest.mark.parametrize(
    "tokens",
    [
        (True, 10, 0),
        (-1, 10, 0),
        (10, 10, 11),
        (10, True, 0),
        (10.0, 10, 0),
    ],
)
def test_calculate_verified_cost_rejects_invalid_tokens(
    tokens: tuple[Any, Any, Any],
) -> None:
    with pytest.raises(mod.MissingTelemetryError):
        mod.calculate_verified_cost("deepseek", "deepseek-flash", *tokens)


def test_calculate_verified_cost_unknown_and_missing_cache_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert mod.calculate_verified_cost(
        "deepseek", "deepseek-flash", 1000, 1000, 0
    ) == pytest.approx(0.0003 + 0.0012)
    with pytest.raises(mod.UnknownPricingError):
        mod.calculate_verified_cost("unknown", "model", 1, 1, 0)
    monkeypatch.setattr(
        mod,
        "resolve_rates",
        lambda provider, model: {"input": 0.001, "output": 0.002},
    )
    cost = mod.calculate_verified_cost("deepseek", "deepseek-flash", 1000, 1000, 500)
    assert cost == pytest.approx(0.0005 + 0.0005 + 0.002)
    monkeypatch.setattr(mod, "resolve_rates", lambda provider, model: None)
    with pytest.raises(mod.UnknownPricingError):
        mod.calculate_verified_cost("deepseek", "deepseek-flash", 1, 1, 0)
    monkeypatch.setattr(
        mod,
        "resolve_rates",
        lambda provider, model: {"input": -1.0, "output": 0.1},
    )
    with pytest.raises(mod.UnknownPricingError):
        mod.calculate_verified_cost("deepseek", "deepseek-flash", 1, 1, 0)


# ---------------------------------------------------------------------------
# Pure gate logic & repeat reductions
# ---------------------------------------------------------------------------


def test_evaluate_gate_conditions_timing_boundaries_exact_decimal() -> None:
    checks, passed = mod.evaluate_gate_conditions(
        _summary(p95_latency_ms=115.0),
        _summary(p95_latency_ms=100.0),
        _comparisons(),
    )
    assert checks["c5"] is True
    assert passed is True

    checks, passed = mod.evaluate_gate_conditions(
        _summary(p95_latency_ms=115.001),
        _summary(p95_latency_ms=100.0),
        _comparisons(),
    )
    assert checks["c5"] is False and passed is False

    checks, passed = mod.evaluate_gate_conditions(
        _summary(p95_latency_ms=115.1),
        _summary(p95_latency_ms=100.0),
        _comparisons(),
    )
    assert checks["c5"] is False and passed is False

    checks, passed = mod.evaluate_gate_conditions(
        _summary(p95_latency_ms=0.0),
        _summary(p95_latency_ms=0.0),
        _comparisons(),
    )
    assert checks["c5"] is False and passed is False


def test_evaluate_gate_conditions_cost_and_other_conditions() -> None:
    checks, passed = mod.evaluate_gate_conditions(
        _summary(total_cost_usd=0.025),
        _summary(total_cost_usd=0.02),
        _comparisons(),
    )
    assert checks["c6"] is True
    assert passed is True

    checks, _ = mod.evaluate_gate_conditions(
        _summary(total_cost_usd=0.02500001),
        _summary(total_cost_usd=0.02),
        _comparisons(),
    )
    assert checks["c6"] is False

    for min_posts, max_posts in ((1, 0), (1, 2)):
        checks, passed = mod.evaluate_gate_conditions(
            _summary(
                min_http_posts_per_attempt=min_posts,
                max_http_posts_per_attempt=max_posts,
            ),
            _summary(),
            _comparisons(),
        )
        assert checks["c2"] is False and passed is False

    checks, _ = mod.evaluate_gate_conditions(
        _summary(contract_pass_count=38),
        _summary(contract_pass_count=38),
        _comparisons(),
    )
    assert checks["c3"] is False
    checks, _ = mod.evaluate_gate_conditions(
        _summary(contract_pass_count=39),
        _summary(contract_pass_count=40),
        _comparisons(),
    )
    assert checks["c3"] is True
    checks, _ = mod.evaluate_gate_conditions(
        _summary(contract_pass_count=40),
        _summary(contract_pass_count=40),
        _comparisons(),
    )
    assert checks["c3"] is True
    checks, _ = mod.evaluate_gate_conditions(
        _summary(contract_pass_count=38),
        _summary(contract_pass_count=37),
        _comparisons(),
    )
    assert checks["c3"] is False

    checks, _ = mod.evaluate_gate_conditions(
        _summary(json_format_pass_rate=0.75),
        _summary(),
        _comparisons(),
    )
    assert checks["c4"] is False
    checks, _ = mod.evaluate_gate_conditions(
        _summary(json_format_pass_rate=None),
        _summary(),
        _comparisons(),
    )
    assert checks["c4"] is False
    checks, _ = mod.evaluate_gate_conditions(
        _summary(unhandled_5xx_count=1),
        _summary(),
        _comparisons(),
    )
    assert checks["c7"] is False

    duplicate_comparisons = _comparisons()
    duplicate_comparisons[-1] = copy.deepcopy(duplicate_comparisons[-2])
    checks, passed = mod.evaluate_gate_conditions(
        _summary(),
        _summary(),
        duplicate_comparisons,
    )
    assert checks["c1"] is False and passed is False


def test_evaluate_gate_conditions_c1_fails_closed_without_case_comparisons() -> None:
    checks, passed = mod.evaluate_gate_conditions(
        _summary(),
        _summary(),
        None,
    )
    assert checks["c1"] is False
    assert passed is False


def test_repeat_three_reductions_and_tie_handling() -> None:
    case_text = _text_case()
    case_json = _json_case()
    attempts = [
        _attempt(
            repeat_index=0,
            contract_pass=True,
            json_format_pass=True,
            e2e_latency_ms=10.0,
            cost_usd=0.001,
            diagnostic_min_confidence_pass=True,
            diagnostic_should_contain_ratio=0.5,
            attempted_http_posts=1,
        ),
        _attempt(
            repeat_index=1,
            contract_pass=True,
            json_format_pass=False,
            e2e_latency_ms=20.0,
            cost_usd=0.002,
            diagnostic_min_confidence_pass=False,
            diagnostic_should_contain_ratio=1.0,
            attempted_http_posts=1,
        ),
        _attempt(
            repeat_index=2,
            contract_pass=False,
            json_format_pass=True,
            e2e_latency_ms=30.0,
            cost_usd=None,
            diagnostic_min_confidence_pass=False,
            diagnostic_should_contain_ratio=None,
            attempted_http_posts=1,
        ),
    ]
    reduced = mod._reduce_attempts(case_json, attempts, run_order_index=1)
    assert reduced.contract_pass is True
    assert reduced.json_format_pass is True
    assert reduced.e2e_latency_ms == 20.0
    assert reduced.total_cost_usd == 0.003
    assert reduced.attempted_http_posts_min == 1
    assert reduced.attempted_http_posts_max == 1
    assert reduced.diagnostic_min_confidence_pass is False
    assert reduced.diagnostic_should_contain_ratio == 0.75
    assert mod._reduce_attempts(
        case_text, attempts[:2], run_order_index=0
    ).json_format_pass is None

    tie_reduced = mod._reduce_attempts(
        case_text,
        [
            _attempt(diagnostic_min_confidence_pass=True),
            _attempt(diagnostic_min_confidence_pass=False),
        ],
        run_order_index=0,
    )
    assert tie_reduced.diagnostic_min_confidence_pass is False
    none_reduced = mod._reduce_attempts(
        case_text,
        [
            _attempt(
                diagnostic_min_confidence_pass=None,
                diagnostic_should_contain_ratio=None,
            )
        ],
        run_order_index=0,
    )
    assert none_reduced.diagnostic_min_confidence_pass is None
    assert none_reduced.diagnostic_should_contain_ratio is None


# ---------------------------------------------------------------------------
# Non-tautological scoring & hard asserts
# ---------------------------------------------------------------------------


def test_direct_raw_json_strictness() -> None:
    valid = mod._mock_direct_content()
    ok, report = mod._direct_raw_json_pass(valid)
    assert ok is True and report is not None
    assert "J1_empty" in report.v0_2_gates
    for bad in (
        "```json\n" + valid + "\n```",
        "{not json",
        '["x"]',
        "null",
        "42",
        valid.replace('"role": "Systems architect"', '"role": "   "'),
        valid.replace('"guardrails":', '"guardrails_removed":'),
    ):
        ok, _report = mod._direct_raw_json_pass(bad)
        assert ok is False
    parsed = json.loads(valid)
    parsed["guardrails"] = []
    assert mod._direct_raw_json_pass(json.dumps(parsed))[0] is False
    parsed["guardrails"] = ["ok", "   "]
    assert mod._direct_raw_json_pass(json.dumps(parsed))[0] is False


def test_direct_raw_json_absent_j1_after_early_return_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_report = SimpleNamespace(
        v0_1_gates={
            "gate1_format": SimpleNamespace(status=GateSeverity.PASS),
        },
        v0_1_pass=True,
        v0_2_gates={},
    )
    monkeypatch.setattr(
        mod, "evaluate_output", lambda *args, **kwargs: fake_report
    )
    ok, _report = mod._direct_raw_json_pass(mod._mock_direct_content())
    assert ok is False


def test_dspy_structured_prediction_compliance() -> None:
    valid = SimpleNamespace(
        improved_prompt="A sufficiently long improved prompt for the structured check.",
        role="Architect",
        directive="Design",
        framework="decomposition",
        guardrails="Stay concise\nAvoid guessing",
        reasoning="why",
        confidence="0.9",
    )
    assert mod._dspy_raw_structured_ok(valid) is True
    assert mod._dspy_raw_structured_ok(
        SimpleNamespace(**{**vars(valid), "guardrails": ["one", "two"]})
    ) is True

    for broken in (
        SimpleNamespace(**{k: v for k, v in vars(valid).items() if k != "role"}),
        SimpleNamespace(**{**vars(valid), "directive": "   "}),
        SimpleNamespace(**{**vars(valid), "guardrails": "\n  \n"}),
        SimpleNamespace(**{**vars(valid), "guardrails": []}),
        SimpleNamespace(**{**vars(valid), "guardrails": ["ok", " "]}),
        SimpleNamespace(**{**vars(valid), "framework": ""}),
    ):
        assert mod._dspy_raw_structured_ok(broken) is False


def test_text_completeness_gate_ignores_v01_completeness_fallback() -> None:
    prompt = "A" * 60
    artifact = _artifact(improved_prompt=prompt, confidence=None)
    case = _text_case(min_length=50, should_contain=[])
    state = mod.AttemptWireState(
        http_status=200,
        attempted_http_posts=1,
        completed_http_posts=1,
        usage_present=True,
        prompt_tokens=500,
        completion_tokens=300,
        cache_hit_tokens=0,
    )
    scoring = mod._score_attempt(case, "direct", artifact, state)
    assert scoring.text_completeness_pass is True
    assert scoring.quality_gates_v0_1_pass is False
    assert scoring.diagnostic_min_confidence_pass is None
    assert scoring.diagnostic_should_contain_ratio is None


def test_placeholder_detection_is_bilingual_safe() -> None:
    positive_prompts = [
        "Documenta el método de TypeScript con parámetros, valor de retorno, un ejemplo y los errores que puede devolver.",
        "Documenta todos los métodos y todo el flujo.",
        "Todo esto describe la migración.",
    ]
    for prompt in positive_prompts:
        assert mod._PLACEHOLDER_RE.search(prompt) is None
        ok, detail = mod._hard_asserts_pass(
            _text_case(min_length=1),
            _artifact(improved_prompt=prompt),
        )
        assert ok is True, detail
    for marker in (
        "TBD",
        "TODO: completar",
        "FIXME",
        "[INSERT api]",
        "[insert api]",
        "{{token}}",
    ):
        prompt = f"Prompt with {marker} inside"
        assert mod._PLACEHOLDER_RE.search(prompt) is not None
        ok, detail = mod._hard_asserts_pass(
            _text_case(min_length=1),
            _artifact(improved_prompt=prompt),
        )
        assert ok is False
        assert detail == "placeholder marker present"


def test_hard_case_asserts_negative_cases() -> None:
    base = _artifact(improved_prompt="A" * 200, confidence=0.9)
    assert mod._hard_asserts_pass(_text_case(), base)[0] is True
    cases = [
        (_text_case(min_length=250), base),
        (_text_case(must_not_contain=["banana"]), _artifact(improved_prompt="A" * 60 + " BaNaNa " + "B" * 100)),
        (_text_case(), _artifact(improved_prompt="A" * 60 + " TBD " + "B" * 100)),
        (
            _text_case(),
            _artifact(improved_prompt="Sure, " + "A" * 200),
        ),
        (
            _text_case(),
            _artifact(improved_prompt="Here is " + "A" * 200),
        ),
    ]
    for case, artifact in cases:
        ok, detail = mod._hard_asserts_pass(case, artifact)
        assert ok is False
        assert detail is not None
    assert mod._hard_asserts_pass(
        _text_case(must_not_contain=["ser"]),
        _artifact(improved_prompt="Service " + "A" * 100),
    )[0] is False
    low_confidence = mod._score_attempt(
        _text_case(min_confidence=0.7, should_contain=[]),
        "direct",
        _artifact(confidence=0.2),
        mod.AttemptWireState(),
    )
    assert low_confidence.diagnostic_min_confidence_pass is False
    assert low_confidence.diagnostic_should_contain_ratio is None


def test_non_tautological_end_to_end_direct_json_failure_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fenced = "```json\n" + mod._mock_direct_content() + "\n```"

    def _bad_handler_factory(_clock: Any):
        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=mod._openai_response_payload(fenced),
            )

        return _handler

    monkeypatch.setattr(mod, "_make_dry_run_direct_handler", _bad_handler_factory)
    output = tmp_path / "bad-direct.json"
    rc = mod.main(
        [
            "--mode",
            "dry-run",
            "--bundle",
            str(_BUNDLE_PATH),
            "--output",
            str(output),
        ]
    )
    assert rc == 1
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["gate_passed"] is False
    assert report["engines"]["direct"]["json_format_pass_rate"] < 1.0


# ---------------------------------------------------------------------------
# Exhaustive wire / 13-step outcome classification & spend accounting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_wire_budget_denied_before_dispatch(kind: str) -> None:
    dispatches: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        dispatches.append(1)
        return _wire_response()

    budget = _budget(committed=0.296, max_budget=0.30, enabled=True)
    state, _response, exc = _run_wire(
        kind, handler, budget=budget, request=_request(6000)
    )
    assert isinstance(exc, mod.BudgetExceededError)
    assert state.budget_denied is True
    assert state.budget_denied_reason is not None
    assert state.attempted_http_posts == 0
    assert dispatches == []
    accumulator = mod._EngineAccumulator()
    with pytest.raises(mod.BudgetExceededError):
        _classify_wire(kind, state, budget, accumulator)
    assert accumulator.unpriced_failed_attempts_count == 0


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_wire_cumulative_multi_post_budget_denial_settles_cleanly(
    kind: str,
) -> None:
    dispatches: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        dispatches.append(1)
        return _wire_response()

    budget = _budget(committed=0.294, max_budget=0.30, enabled=True)
    state = mod.AttemptWireState()
    request = _request_with_reserved_cost_0042()
    if kind == "sync":
        transport = mod.RecordingSyncTransport(
            httpx.MockTransport(handler),
            state=state,
            budget=budget,
            clock=lambda: 1.0,
        )
        response = transport.handle_request(request)
        assert response.status_code == 200
        with pytest.raises(mod.BudgetExceededError):
            transport.handle_request(request)
    else:
        transport_async = mod.RecordingAsyncTransport(
            httpx.MockTransport(handler),
            state=state,
            budget=budget,
            clock=lambda: 1.0,
        )

        async def _go() -> int:
            response = await transport_async.handle_async_request(request)
            assert response.status_code == 200
            with pytest.raises(mod.BudgetExceededError):
                await transport_async.handle_async_request(request)
            return response.status_code

        assert asyncio.run(_go()) == 200
    assert len(dispatches) == 1
    assert state.budget_denied is True
    assert state.budget_denied_reason is not None
    assert state.attempted_http_posts == 1
    assert len(state.dispatched_posts) == 1
    assert budget.in_flight_reserved_usd == pytest.approx(0.0042)
    accumulator = mod._EngineAccumulator()
    settled_cost = mod._account_attempt_spend(state, budget, accumulator)
    assert settled_cost == pytest.approx(0.00051)
    assert budget.in_flight_reserved_usd == 0.0
    assert state.dispatched_posts[0].settled is True
    assert accumulator.total_cost_usd == pytest.approx(0.00051)
    assert accumulator.unpriced_failed_attempts_count == 0


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_wire_mixed_priced_and_unpriced_posts_settle_independently(
    kind: str,
) -> None:
    dispatches: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        dispatches.append(1)
        if len(dispatches) == 1:
            return _wire_response()
        return _wire_response(status=503, body={"error": {"message": "x"}})

    budget = _budget(committed=0.0, max_budget=10.0, enabled=True)
    state = mod.AttemptWireState()
    request = _request_with_reserved_cost_0042()
    if kind == "sync":
        transport = mod.RecordingSyncTransport(
            httpx.MockTransport(handler),
            state=state,
            budget=budget,
            clock=lambda: 1.0,
        )
        assert transport.handle_request(request).status_code == 200
        assert transport.handle_request(request).status_code == 503
    else:
        transport_async = mod.RecordingAsyncTransport(
            httpx.MockTransport(handler),
            state=state,
            budget=budget,
            clock=lambda: 1.0,
        )

        async def _go() -> tuple[int, int]:
            first = await transport_async.handle_async_request(request)
            second = await transport_async.handle_async_request(request)
            return (first.status_code, second.status_code)

        assert asyncio.run(_go()) == (200, 503)
    assert len(dispatches) == 2
    assert state.attempted_http_posts == 2
    assert len(state.dispatched_posts) == 2
    assert budget.in_flight_reserved_usd == pytest.approx(0.0084)
    accumulator = mod._EngineAccumulator()
    settled_cost = mod._account_attempt_spend(state, budget, accumulator)
    assert settled_cost == pytest.approx(0.00051)
    assert accumulator.total_cost_usd == pytest.approx(0.00051)
    assert accumulator.reserved_unpriced_spend_usd == pytest.approx(0.0042)
    assert accumulator.unpriced_failed_attempts_count == 1
    assert budget.in_flight_reserved_usd == 0.0
    assert budget.committed_spend_usd == pytest.approx(0.00471)
    assert all(post.settled for post in state.dispatched_posts)


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(
    ("status", "exception_type"),
    [
        (401, LLMAuthenticationError),
        (402, LLMInsufficientBalanceError),
    ],
)
def test_wire_auth_abort(
    kind: str, status: int, exception_type: type[Exception]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _wire_response(status=status, body={"error": {"message": "x"}})

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is None
    assert state.http_status == status
    assert state.completed_http_posts == 1
    accumulator = mod._EngineAccumulator()
    with pytest.raises(mod.UpstreamAuthAbortError):
        _classify_wire(
            kind,
            state,
            budget,
            accumulator,
            exception=exception_type(),
        )


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_classification_circuit_breaker_and_cache_bypass(kind: str) -> None:
    state = mod.AttemptWireState()
    budget = _budget()
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(
        kind,
        state,
        budget,
        accumulator,
        exception=InferenceCircuitOpenError("deepseek-eval"),
    )
    assert record.failure_kind == "circuit_breaker_open"
    assert record.attempted_http_posts == 0
    assert record.contract_pass is False
    assert accumulator.unpriced_failed_attempts_count == 0

    with pytest.raises(mod.MissingTelemetryError):
        _classify_wire(
            kind,
            mod.AttemptWireState(),
            budget,
            accumulator,
            result=_artifact(),
        )


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(
    ("wire_exc", "domain_exc", "expected_kind"),
    [
        ("timeout", LLMUpstreamTimeoutError, "timeout"),
        ("connection", LLMUpstreamUnavailableError, "transport_error"),
    ],
)
def test_wire_pre_response_transport_failure(
    kind: str,
    wire_exc: str,
    domain_exc: type[Exception],
    expected_kind: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if wire_exc == "timeout":
            raise httpx.ReadTimeout("synthetic", request=request)
        raise httpx.ConnectError("synthetic", request=request)

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is not None
    assert state.attempted_http_posts == 1
    assert state.completed_http_posts == 0
    assert state.transport_exception_kind == wire_exc
    assert state.usage_present is False
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(
        kind,
        state,
        budget,
        accumulator,
        exception=domain_exc(),
    )
    assert record.failure_kind == expected_kind
    assert record.cost_usd is None
    assert budget.committed_spend_usd == pytest.approx(
        state.reserved_call_cost_usd
    )
    assert accumulator.unpriced_failed_attempts_count == 1
    assert accumulator.reserved_unpriced_spend_usd == pytest.approx(
        state.reserved_call_cost_usd
    )


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_wire_compressed_http200_decoded_replay(kind: str) -> None:
    body_payload = mod._openai_response_payload(mod._mock_direct_content())
    raw_json = json.dumps(body_payload).encode("utf-8")
    compressed = gzip.compress(raw_json)
    flag = {"closed": False}

    def handler(request: httpx.Request) -> httpx.Response:
        stream: httpx.SyncByteStream | httpx.AsyncByteStream
        if kind == "sync":
            stream = _SyncStream([compressed], flag=flag)
        else:
            stream = _AsyncStream([compressed], flag=flag)
        return httpx.Response(
            200,
            headers={
                "content-encoding": "gzip",
                "content-length": str(len(compressed)),
                "transfer-encoding": "chunked",
                "x-test": "ok",
            },
            stream=stream,
        )

    budget = _budget()
    state, response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is None and response is not None
    assert response.status_code == 200
    assert response.content == raw_json
    assert state.usage_present is True
    assert state.prompt_tokens == 500
    assert state.completion_tokens == 300
    assert state.cache_hit_tokens == 0
    assert state.completed_http_posts == 1
    assert flag["closed"] is True
    lowered = {key.lower() for key in response.headers.keys()}
    assert "content-encoding" not in lowered
    assert "transfer-encoding" not in lowered
    assert response.headers["content-length"] == str(len(raw_json))
    assert response.headers["content-length"] != str(len(compressed))
    assert response.headers.get("x-test") == "ok"
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(
        kind,
        state,
        budget,
        accumulator,
        result=_artifact(),
    )
    assert record.contract_pass is True
    assert record.cost_usd == 0.00051
    assert budget.committed_spend_usd == pytest.approx(0.00051)
    assert accumulator.total_cost_usd == pytest.approx(0.00051)
    assert accumulator.unpriced_failed_attempts_count == 0
    assert accumulator.reserved_unpriced_spend_usd == 0.0


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_wire_http503_with_valid_usage_commits_actual_cost_once(kind: str) -> None:
    usage = {
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "prompt_cache_hit_tokens": 10,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return _wire_response(
            status=503,
            body={"error": {"message": "synthetic"}, "usage": usage},
        )

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is None
    assert state.http_status == 503
    assert state.usage_present is True
    assert state.prompt_tokens == 100
    assert state.cache_hit_tokens == 10
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(
        kind,
        state,
        budget,
        accumulator,
        exception=LLMUpstreamUnavailableError(),
    )
    expected_cost = (
        (90 / 1000.0) * 0.0003
        + (10 / 1000.0) * 0.000006
        + (50 / 1000.0) * 0.0012
    )
    assert record.failure_kind == "http_5xx"
    assert record.usage_present is True
    assert record.cost_usd == pytest.approx(expected_cost)
    assert budget.committed_spend_usd == pytest.approx(expected_cost)
    assert accumulator.total_cost_usd == pytest.approx(expected_cost)
    assert accumulator.unpriced_failed_attempts_count == 0
    assert accumulator.reserved_unpriced_spend_usd == 0.0
    assert accumulator.unhandled_5xx_count == 1


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_wire_http503_without_usage_reserves_once(kind: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _wire_response(status=503, body={"error": {"message": "x"}})

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is None
    assert state.usage_present is False
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(
        kind,
        state,
        budget,
        accumulator,
        exception=LLMUpstreamUnavailableError(),
    )
    assert record.failure_kind == "http_5xx"
    assert record.cost_usd is None
    assert budget.committed_spend_usd == pytest.approx(
        state.reserved_call_cost_usd
    )
    assert accumulator.unpriced_failed_attempts_count == 1
    assert accumulator.reserved_unpriced_spend_usd == pytest.approx(
        state.reserved_call_cost_usd
    )
    assert accumulator.unhandled_5xx_count == 1


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_wire_body_read_timeout_closes_and_reserves(kind: str) -> None:
    flag = {"closed": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if kind == "sync":
            stream: httpx.SyncByteStream | httpx.AsyncByteStream = _SyncStream(
                [], error=httpx.ReadTimeout("body"), flag=flag
            )
        else:
            stream = _AsyncStream(
                [], error=httpx.ReadTimeout("body"), flag=flag
            )
        return httpx.Response(200, stream=stream)

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is not None
    assert state.http_status == 200
    assert state.completed_http_posts == 0
    assert state.body_read_error_kind == "timeout"
    assert flag["closed"] is True
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(
        kind, state, budget, accumulator, exception=LLMUpstreamTimeoutError()
    )
    assert record.failure_kind == "body_read_timeout"
    assert accumulator.unpriced_failed_attempts_count == 1
    assert budget.committed_spend_usd == pytest.approx(
        state.reserved_call_cost_usd
    )


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_wire_body_size_limit_closes_and_reserves(kind: str) -> None:
    flag = {"closed": False}

    def handler(request: httpx.Request) -> httpx.Response:
        chunk = b"x" * (mod.MAX_WIRE_BODY_BYTES + 1)
        if kind == "sync":
            stream: httpx.SyncByteStream | httpx.AsyncByteStream = _SyncStream(
                [chunk], flag=flag
            )
        else:
            stream = _AsyncStream([chunk], flag=flag)
        return httpx.Response(200, stream=stream)

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert isinstance(exc, httpx.ReadError)
    assert state.body_read_error_kind == "size_limit"
    assert state.completed_http_posts == 0
    assert flag["closed"] is True
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(kind, state, budget, accumulator)
    assert record.failure_kind == "body_size_limit"
    assert accumulator.unpriced_failed_attempts_count == 1


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(
    "stream_error",
    ["decoding", "oserror"],
)
def test_wire_stream_failure_closes_and_reserves(
    kind: str, stream_error: str
) -> None:
    flag = {"closed": False}
    error = (
        httpx.DecodingError("synthetic decoding failure")
        if stream_error == "decoding"
        else OSError("synthetic mid-stream failure")
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if kind == "sync":
            stream: httpx.SyncByteStream | httpx.AsyncByteStream = _SyncStream(
                [b"not-json"], error=error, flag=flag
            )
        else:
            stream = _AsyncStream([b"not-json"], error=error, flag=flag)
        return httpx.Response(200, stream=stream)

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is not None
    assert state.body_read_error_kind == "stream_error"
    assert state.completed_http_posts == 0
    assert flag["closed"] is True
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(kind, state, budget, accumulator)
    assert record.failure_kind == "body_stream_error"
    assert accumulator.unpriced_failed_attempts_count == 1
    assert budget.committed_spend_usd == pytest.approx(
        state.reserved_call_cost_usd
    )


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(
    "bad_body",
    [b"\xff\xfe\x80", b"not json", b'["array"]', b"null"],
)
def test_wire_http200_malformed_envelope(
    kind: str, bad_body: bytes
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=bad_body)

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is None
    assert state.http_status == 200
    assert state.completed_http_posts == 1
    assert state.envelope_malformed is True
    assert state.usage_present is False
    assert state.usage_invalid is False
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(kind, state, budget, accumulator)
    assert record.failure_kind == "malformed_envelope"
    assert record.failure_kind != "missing_usage"
    assert accumulator.unpriced_failed_attempts_count == 1


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(
    ("status", "expected_kind"),
    [
        (429, "rate_limit"),
        (302, "http_redirect"),
        (400, "http_4xx"),
        (403, "http_4xx"),
        (204, "http_unexpected_status"),
        (201, "http_unexpected_status"),
    ],
)
def test_wire_non_200_statuses(
    kind: str, status: int, expected_kind: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if status == 204:
            return httpx.Response(204, content=b"")
        return _wire_response(status=status, body={"error": {"message": "x"}})

    budget = _budget()
    state, _response, _exc = _run_wire(kind, handler, budget=budget)
    assert state.http_status == status
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(kind, state, budget, accumulator)
    assert record.failure_kind == expected_kind
    assert record.usage_present is False


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(
    "usage",
    [
        None,
        {"prompt_tokens": "10", "completion_tokens": 5},
        {"prompt_tokens": True, "completion_tokens": 5},
        {"prompt_tokens": 10, "completion_tokens": -1},
        {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "prompt_cache_hit_tokens": 11,
        },
    ],
)
def test_wire_http200_invalid_or_missing_usage_aborts(
    kind: str, usage: Any
) -> None:
    payload = mod._openai_response_payload(mod._mock_direct_content())
    payload.pop("usage", None)
    if usage is not None:
        payload["usage"] = usage

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is None
    assert state.usage_present is False
    assert state.usage_invalid is True
    accumulator = mod._EngineAccumulator()
    with pytest.raises(mod.MissingTelemetryError):
        _classify_wire(kind, state, budget, accumulator)


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(
    ("engine_exception", "expected_kind", "unhandled_increment"),
    [
        (LLMIncompleteResponseError(), "incomplete_artifact", 0),
        (ValueError("synthetic unexpected"), "unhandled", 1),
    ],
)
def test_wire_http200_valid_usage_followed_by_exception_preserves_cost(
    kind: str,
    engine_exception: Exception,
    expected_kind: str,
    unhandled_increment: int,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _wire_response()

    budget = _budget()
    state, _response, exc = _run_wire(kind, handler, budget=budget)
    assert exc is None
    assert state.usage_present is True
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(
        kind,
        state,
        budget,
        accumulator,
        exception=engine_exception,
    )
    assert record.failure_kind == expected_kind
    assert record.cost_usd == 0.00051
    assert accumulator.total_cost_usd == pytest.approx(0.00051)
    assert accumulator.unhandled_5xx_count == unhandled_increment
    assert budget.committed_spend_usd == pytest.approx(0.00051)
    assert accumulator.unpriced_failed_attempts_count == 0


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_catch_all_unmatched_exception_unhandled(kind: str) -> None:
    state = mod.AttemptWireState()
    budget = _budget()
    accumulator = mod._EngineAccumulator()
    record = _classify_wire(
        kind,
        state,
        budget,
        accumulator,
        exception=RuntimeError("unexpected before dispatch"),
    )
    assert record.failure_kind == "unhandled"
    assert accumulator.unhandled_5xx_count == 1
    assert record.cost_usd is None


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_wire_http200_usage_invalid_but_valid_cache_hit_boundary(
    kind: str,
) -> None:
    usage = {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "prompt_cache_hit_tokens": 10,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        payload = mod._openai_response_payload(mod._mock_direct_content())
        payload["usage"] = usage
        return httpx.Response(200, json=payload)

    budget = _budget()
    state, _response, _exc = _run_wire(kind, handler, budget=budget)
    assert state.usage_present is True
    assert state.usage_invalid is False
    cost = mod.calculate_verified_cost("deepseek", "deepseek-flash", 10, 5, 10)
    assert cost == pytest.approx(
        (0 / 1000.0) * 0.0003
        + (10 / 1000.0) * 0.000006
        + (5 / 1000.0) * 0.0012
    )


# ---------------------------------------------------------------------------
# Leakage preflight & non-strict dspy abort
# ---------------------------------------------------------------------------


def test_bundle_leakage_preflight_blocks_before_any_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    demo = PromptDemo.from_dict(
        {
            "demo_id": "leak-demo",
            "complexity": "simple",
            "original_idea": "Documenta una función en TypeScript",
            "context": "",
            "improved_prompt": "Act as a helper and document the function clearly."
            * 4,
            "role": "Helper",
            "directive": "Document the function",
            "framework": "decomposition",
            "guardrails": ["Stay concise", "Verify input"],
            "reasoning": "synthetic",
            "confidence": 0.8,
        }
    )
    demos = (demo,)
    content_sha = PromptBundle.compute_content_sha256(
        schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
        bundle_id="leak-bundle",
        instruction_version="direct-v1",
        source_dataset="eval/datasets/bundle_seed_demos.json",
        created_at="2026-12-30T00:00:00Z",
        demos=demos,
    )
    bundle = PromptBundle(
        schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
        bundle_id="leak-bundle",
        instruction_version="direct-v1",
        source_dataset="eval/datasets/bundle_seed_demos.json",
        created_at="2026-12-30T00:00:00Z",
        demos=demos,
        content_sha256=content_sha,
    )
    bundle_path = tmp_path / "leak-bundle.json"
    bundle_path.write_text(json.dumps(bundle.to_dict()), encoding="utf-8")
    called = {"evaluation": False}

    async def _fail_evaluation(**kwargs: Any) -> dict[str, Any]:
        called["evaluation"] = True
        raise AssertionError("evaluation must not start after leakage")

    monkeypatch.setattr(mod, "_run_evaluation", _fail_evaluation)
    output = tmp_path / "must-not-exist.json"
    rc = mod.main(
        [
            "--mode",
            "dry-run",
            "--bundle",
            str(bundle_path),
            "--output",
            str(output),
        ]
    )
    assert rc == 2
    assert called["evaluation"] is False
    assert not output.exists()


def test_runtime_config_fingerprint_computed_before_any_engine_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded_bundle = mod._load_bundle_for_path(_BUNDLE_PATH)
    cases = mod.load_eval_cases()
    clock = mod._VirtualClock()
    profile = mod._dry_run_profile()
    loaded_profiles = mod.LoadedProfiles(
        default_profile_id="deepseek-eval",
        profiles=(profile,),
    )
    engine_calls = {"dspy": 0, "direct": 0}
    handler_calls = {"dspy": 0, "direct": 0}

    def _forbidden_dspy(*_args: Any, **_kwargs: Any) -> Any:
        engine_calls["dspy"] += 1
        raise AssertionError("dspy attempt must not run before fingerprint")

    async def _forbidden_direct(*_args: Any, **_kwargs: Any) -> Any:
        engine_calls["direct"] += 1
        raise AssertionError("direct attempt must not run before fingerprint")

    def _forbidden_handler(*_args: Any, **_kwargs: Any) -> Any:
        handler_calls["dspy"] += 1
        raise AssertionError("dry-run HTTP handler must not be built")

    def _forbidden_direct_handler(*_args: Any, **_kwargs: Any) -> Any:
        handler_calls["direct"] += 1
        raise AssertionError("dry-run HTTP handler must not be built")

    monkeypatch.setattr(mod, "_run_dspy_attempt", _forbidden_dspy)
    monkeypatch.setattr(mod, "_run_direct_attempt", _forbidden_direct)
    monkeypatch.setattr(mod, "_make_dry_run_dspy_handler", _forbidden_handler)
    monkeypatch.setattr(
        mod, "_make_dry_run_direct_handler", _forbidden_direct_handler
    )

    def _raise_fingerprint(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise mod.UnsupportedEvalAdapterError("fingerprint preflight failure")

    monkeypatch.setattr(
        mod, "build_runtime_config_fingerprint", _raise_fingerprint
    )
    output = tmp_path / "must-not-write.json"
    with pytest.raises(mod.UnsupportedEvalAdapterError):
        asyncio.run(
            mod._run_evaluation(
                mode="dry-run",
                repeats=1,
                max_budget_usd=None,
                bundle_path=_BUNDLE_PATH,
                output_path=output,
                clock=clock,
                virtual_clock=clock,
                settings=mod._dry_run_settings(),
                loaded_profiles=loaded_profiles,
                loaded_bundle=loaded_bundle,
                dspy_model="deepseek-flash",
                dspy_api_key="sk-" + "dryrun-local-mock",
                dspy_api_base="https://api.deepseek.com",
                cases=cases,
            )
        )
    assert engine_calls == {"dspy": 0, "direct": 0}
    assert handler_calls == {"dspy": 0, "direct": 0}
    assert not output.exists()


def test_non_strict_dspy_baseline_rejected_by_live_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(LLM_PROVIDER="ollama", LLM_MODEL="llama3")
    monkeypatch.setattr(
        mod, "load_persisted_dotenv_settings", lambda *_a, **_k: settings
    )
    called = {"evaluation": False}

    async def _fail_evaluation(**kwargs: Any) -> dict[str, Any]:
        called["evaluation"] = True
        raise AssertionError("evaluation must not start")

    monkeypatch.setattr(mod, "_run_evaluation", _fail_evaluation)
    output = tmp_path / "never.json"
    rc = mod.main(
        _live_argv(output),
        inherited_env={
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "LITELLM_MODE": "PRODUCTION",
        },
    )
    assert rc == 2
    assert called["evaluation"] is False
    assert not output.exists()


def test_r1_direct_cleanup_exception_still_settles_dispatched_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases = mod.load_eval_cases()
    loaded_bundle = mod._load_bundle_for_path(_BUNDLE_PATH)
    loaded_profiles = LoadedProfiles(
        default_profile_id="deepseek-eval",
        profiles=(mod._dry_run_profile(),),
    )
    clock = mod._VirtualClock()
    budget = _budget(committed=0.0, max_budget=1.0, enabled=True)
    accumulator = mod._EngineAccumulator()

    async def _failing_aclose(self: Any) -> None:
        raise OSError("registry close failure")

    monkeypatch.setattr(mod.ProviderRegistry, "aclose", _failing_aclose)
    inference_breaker = mod.KeyedCircuitBreaker(max_failures=5, cooldown_seconds=60.0)
    persistence_breaker = mod.KeyedCircuitBreaker(max_failures=5, cooldown_seconds=300.0)

    with pytest.raises(mod.UnsupportedEvalAdapterError, match="Direct engine setup failed"):
        asyncio.run(
            mod._run_direct_attempt(
                cases[0],
                loaded_profiles=loaded_profiles,
                loaded_bundle=loaded_bundle,
                settings=mod._dry_run_settings(),
                budget=budget,
                accumulator=accumulator,
                inference_breaker=inference_breaker,
                persistence_breaker=persistence_breaker,
                clock=clock,
                mode="dry-run",
                virtual_clock=clock,
            )
        )

    assert budget.in_flight_reserved_usd == 0.0
    assert budget.committed_spend_usd == pytest.approx(0.00051)
    assert accumulator.total_cost_usd == pytest.approx(0.00051)
    assert accumulator.unpriced_failed_attempts_count == 0


def test_r1_dspy_cleanup_exception_still_settles_dispatched_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases = mod.load_eval_cases()
    clock = mod._VirtualClock()
    budget = _budget(committed=0.0, max_budget=1.0, enabled=True)
    accumulator = mod._EngineAccumulator()

    real_create = mod.create_deepseek_adapter

    def _wrapped_create(*args: Any, **kwargs: Any) -> Any:
        lm = real_create(*args, **kwargs)
        orig_close = lm.client.close

        def _failing_close() -> None:
            orig_close()
            raise OSError("dspy client close failure")

        lm.client.close = _failing_close
        return lm

    monkeypatch.setattr(mod, "create_deepseek_adapter", _wrapped_create)

    with pytest.raises(mod.UnsupportedEvalAdapterError, match="DSPy engine setup failed"):
        mod._run_dspy_attempt(
            cases[0],
            dspy_model="deepseek-flash",
            dspy_api_key="sk-" + "dryrun-local-mock",
            dspy_api_base="https://api.deepseek.com",
            budget=budget,
            accumulator=accumulator,
            clock=clock,
            mode="dry-run",
            virtual_clock=clock,
        )

    assert budget.in_flight_reserved_usd == 0.0
    assert budget.committed_spend_usd == pytest.approx(0.00051)
    assert accumulator.total_cost_usd == pytest.approx(0.00051)
    assert accumulator.unpriced_failed_attempts_count == 0


def test_r2_unrepresentable_token_count_preserves_reservation_and_unsettled() -> None:
    huge = 10**400
    with pytest.raises(mod.MissingTelemetryError):
        mod.calculate_verified_cost("deepseek", "deepseek-flash", huge, 300, 0)

    budget = _budget(committed=0.0, max_budget=1.0, enabled=True)
    budget.in_flight_reserved_usd = 0.0042
    post = mod._DispatchedPostRecord(
        reserved_cost_usd=0.0042,
        usage_present=True,
        prompt_tokens=huge,
        completion_tokens=300,
        cache_hit_tokens=0,
        settled=False,
    )
    state = mod.AttemptWireState(
        attempted_http_posts=1,
        completed_http_posts=1,
        usage_present=True,
        prompt_tokens=huge,
        completion_tokens=300,
        cache_hit_tokens=0,
        dispatched_posts=[post],
    )
    accumulator = mod._EngineAccumulator()

    with pytest.raises(mod.MissingTelemetryError):
        mod._account_attempt_spend(state, budget, accumulator)
    assert post.settled is False
    assert budget.in_flight_reserved_usd == pytest.approx(0.0042)
    assert budget.committed_spend_usd == 0.0
    assert accumulator.total_cost_usd == 0.0

    with pytest.raises(mod.MissingTelemetryError):
        mod._account_attempt_spend(state, budget, accumulator)


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_r2_wire_envelope_huge_prompt_tokens_classified_invalid(kind: str) -> None:
    huge_json = (
        '{"choices":[{"message":{"content":"ok"}}],'
        f'"usage":{{"prompt_tokens":{10**400},"completion_tokens":300}}}}'
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=huge_json,
            request=request,
        )

    budget = _budget(committed=0.0, max_budget=1.0, enabled=True)
    state, _response, exc = _run_wire(
        kind,
        handler,
        budget=budget,
        request=_request_with_reserved_cost_0042(),
    )
    assert exc is None
    assert state.http_status == 200
    assert state.completed_http_posts == 1
    assert state.usage_present is False
    assert state.usage_invalid is True
    accumulator = mod._EngineAccumulator()
    with pytest.raises(mod.MissingTelemetryError):
        _classify_wire(kind, state, budget, accumulator)
    assert budget.in_flight_reserved_usd == 0.0
    assert accumulator.unpriced_failed_attempts_count == 1
    assert accumulator.reserved_unpriced_spend_usd == pytest.approx(0.0042)


def test_body_read_failure_on_503_increments_unhandled_5xx_count() -> None:
    cases = mod.load_eval_cases()
    state = mod.AttemptWireState(
        attempted_http_posts=1,
        completed_http_posts=0,
        http_status=503,
        body_read_error_kind="timeout",
        reserved_call_cost_usd=0.0042,
        dispatched_posts=[mod._DispatchedPostRecord(reserved_cost_usd=0.0042)],
    )
    budget = _budget(committed=0.0, max_budget=1.0, enabled=True)
    budget.in_flight_reserved_usd = 0.0042
    accumulator = mod._EngineAccumulator()
    cost = mod._account_attempt_spend(state, budget, accumulator)
    record = mod._classify_and_build_attempt(
        cases[0],
        "direct",
        repeat_index=0,
        result=None,
        exception=httpx.ReadTimeout("body timeout"),
        state=state,
        e2e_latency_ms=10.0,
        cost_usd=cost,
        accumulator=accumulator,
    )
    assert record.failure_kind == "body_read_timeout"
    assert accumulator.unhandled_5xx_count == 1


def test_output_directory_rejected_before_any_engine_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded_bundle = mod._load_bundle_for_path(_BUNDLE_PATH)
    cases = mod.load_eval_cases()
    clock = mod._VirtualClock()
    loaded_profiles = mod.LoadedProfiles(
        default_profile_id="deepseek-eval",
        profiles=(mod._dry_run_profile(),),
    )
    calls = {"dspy": 0, "direct": 0}

    def _forbidden_dspy(*_a: Any, **_k: Any) -> Any:
        calls["dspy"] += 1
        raise AssertionError("DSPy must not run")

    async def _forbidden_direct(*_a: Any, **_k: Any) -> Any:
        calls["direct"] += 1
        raise AssertionError("Direct must not run")

    monkeypatch.setattr(mod, "_run_dspy_attempt", _forbidden_dspy)
    monkeypatch.setattr(mod, "_run_direct_attempt", _forbidden_direct)
    out_dir = tmp_path / "existing-dir"
    out_dir.mkdir()

    with pytest.raises(mod.UnsupportedEvalAdapterError, match="directory"):
        asyncio.run(
            mod._run_evaluation(
                mode="dry-run",
                repeats=1,
                max_budget_usd=None,
                bundle_path=_BUNDLE_PATH,
                output_path=out_dir,
                clock=clock,
                virtual_clock=clock,
                settings=mod._dry_run_settings(),
                loaded_profiles=loaded_profiles,
                loaded_bundle=loaded_bundle,
                dspy_model="deepseek-flash",
                dspy_api_key="sk-" + "dryrun-local-mock",
                dspy_api_base="https://api.deepseek.com",
                cases=cases,
            )
        )
    assert calls == {"dspy": 0, "direct": 0}

    # Existing valid file stays untouched when write fails via os.replace.
    existing_file = tmp_path / "report.json"
    existing_file.write_text("KEEP_OLD_REPORT", encoding="utf-8")
    monkeypatch.undo()

    def _boom(_src: Path | str, _dst: Path | str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(mod.os, "replace", _boom)
    with pytest.raises(mod.UnsupportedEvalAdapterError, match="Unable to write eval report"):
        asyncio.run(
            mod._run_evaluation(
                mode="dry-run",
                repeats=1,
                max_budget_usd=None,
                bundle_path=_BUNDLE_PATH,
                output_path=existing_file,
                clock=clock,
                virtual_clock=clock,
                settings=mod._dry_run_settings(),
                loaded_profiles=loaded_profiles,
                loaded_bundle=loaded_bundle,
                dspy_model="deepseek-flash",
                dspy_api_key="sk-" + "dryrun-local-mock",
                dspy_api_base="https://api.deepseek.com",
                cases=cases,
            )
        )
    assert existing_file.read_text(encoding="utf-8") == "KEEP_OLD_REPORT"
    assert [p for p in tmp_path.iterdir() if p.suffix == ".tmp"] == []


def test_runtime_leakage_guard_rejects_eval_input_hidden_only_in_demo_context() -> None:
    cases = mod.load_eval_cases()
    loaded_bundle = mod._load_bundle_for_path(_BUNDLE_PATH)
    target_case = cases[0]
    base_demo = loaded_bundle.bundle.demos[0]
    from hemdov.domain.value_objects import PromptBundle, PromptDemo

    leaking_demo = PromptDemo(
        demo_id=base_demo.demo_id,
        complexity=base_demo.complexity,
        original_idea=(
            "Organiza una guía extensa de arquitectura distribuida para equipos "
            "de plataforma con métricas de latencia resiliencia y presupuestos de error"
        ),
        context=target_case.input,
        improved_prompt=base_demo.improved_prompt,
        role=base_demo.role,
        directive=base_demo.directive,
        framework=base_demo.framework,
        guardrails=base_demo.guardrails,
        reasoning=base_demo.reasoning,
        confidence=base_demo.confidence,
    )
    demos = (leaking_demo, *loaded_bundle.bundle.demos[1:])
    sha = PromptBundle.compute_content_sha256(
        schema_version=loaded_bundle.bundle.schema_version,
        bundle_id=loaded_bundle.bundle.bundle_id,
        instruction_version=loaded_bundle.bundle.instruction_version,
        source_dataset=loaded_bundle.bundle.source_dataset,
        created_at=loaded_bundle.bundle.created_at,
        demos=demos,
    )
    leaking_bundle = PromptBundle(
        schema_version=loaded_bundle.bundle.schema_version,
        bundle_id=loaded_bundle.bundle.bundle_id,
        instruction_version=loaded_bundle.bundle.instruction_version,
        source_dataset=loaded_bundle.bundle.source_dataset,
        created_at=loaded_bundle.bundle.created_at,
        demos=demos,
        content_sha256=sha,
    )
    wrapped = mod.LoadedPromptBundle(
        bundle=leaking_bundle, file_sha256=loaded_bundle.file_sha256
    )
    with pytest.raises(mod.EvalLeakageError):
        mod._check_leakage(cases, wrapped)
