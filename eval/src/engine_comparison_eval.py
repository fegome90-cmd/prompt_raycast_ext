"""Production-parity 40-case ``dspy`` vs ``direct`` engine evaluation gate.

The module intentionally keeps a tiny stdlib-only bootstrap before any project
or third-party import: it captures the pre-mutation inherited environment,
validates live-run restart-sensitive inherited keys before mutating anything,
forces third-party offline guards, and isolates the first import boundary from
an unrelated or undecodable CWD ``.env`` file.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from types import MappingProxyType

RESTART_SENSITIVE_ENV_KEYS = (
    "HEMDOV_DISABLE_DOTENV",
    "PYTHON_DOTENV_DISABLED",
    "API_HOST",
    "API_PORT",
    "ALLOW_NON_LOOPBACK_BIND",
    "CORS_ORIGINS",
    "EXECUTION_ENGINE",
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_API_BASE",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "LLM_PROFILES_PATH",
    "LLM_DEFAULT_PROFILE",
    "PROMPT_BUNDLE_PATH",
    "PROMPT_BUNDLE_SHA256",
    "PROMPT_BUNDLE_MAX_DEMOS",
    "INFERENCE_BREAKER_MAX_FAILURES",
    "INFERENCE_BREAKER_COOLDOWN_SECONDS",
    "PERSISTENCE_TIMEOUT_SECONDS",
)


class UnsupportedEvalAdapterError(RuntimeError):
    """Raised when eval runtime configuration is not production-parity safe."""


class EvalLeakageError(RuntimeError):
    """Raised when prompt-bundle demos overlap the canonical eval dataset."""


class UnknownPricingError(RuntimeError):
    """Raised when no explicit pricing row exists for the evaluated model."""


class MissingTelemetryError(RuntimeError):
    """Raised when wire usage telemetry is missing or structurally invalid."""


class BudgetExceededError(RuntimeError):
    """Raised when the local pre-dispatch budget reservation is exceeded."""


class UpstreamAuthAbortError(RuntimeError):
    """Raised on global 401/402 authentication or billing refusal."""


def validate_inherited_live_env(env: Mapping[str, str]) -> None:
    """Reject genuinely inherited restart-sensitive keys (names only)."""
    present = sorted(key for key in RESTART_SENSITIVE_ENV_KEYS if key in env)
    if present:
        raise UnsupportedEvalAdapterError(
            "Restart-sensitive keys inherited in live environment: "
            + ", ".join(present)
        )


_PRE_MUTATION_INHERITED_ENV: Mapping[str, str] = MappingProxyType(dict(os.environ))


def _parse_early_mode(argv: list[str]) -> str | None:
    if "-h" in argv or "--help" in argv:
        return None
    mode: str | None = None
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--mode":
            if index + 1 < len(argv):
                mode = argv[index + 1]
                index += 2
                continue
        elif arg.startswith("--mode="):
            mode = arg.split("=", 1)[1]
        index += 1
    return mode


_EARLY_MODE = _parse_early_mode(sys.argv[1:])

if __name__ == "__main__" and _EARLY_MODE == "live":
    try:
        validate_inherited_live_env(_PRE_MUTATION_INHERITED_ENV)
    except UnsupportedEvalAdapterError as _early_error:
        print(f"Refusing live eval: {_early_error}", file=sys.stderr)
        raise SystemExit(2) from None

# Internal third-party offline guards are forced after the pre-mutation snapshot
# and early CLI live validation, before importing any third-party package.
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["LITELLM_MODE"] = "PRODUCTION"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

_HAD_PRIOR_HEMDOV_DISABLE_DOTENV = "HEMDOV_DISABLE_DOTENV" in os.environ
_PRIOR_HEMDOV_DISABLE_DOTENV = os.environ.get("HEMDOV_DISABLE_DOTENV")
os.environ["HEMDOV_DISABLE_DOTENV"] = "1"

try:
    import argparse
    import asyncio
    import hashlib
    import json
    import math
    import re
    import statistics
    import tempfile
    import time
    import unicodedata
    from collections.abc import Callable, Sequence
    from contextlib import contextmanager
    from dataclasses import asdict, dataclass, field
    from datetime import datetime, timezone
    from decimal import Decimal
    from pathlib import Path
    from typing import Any, Literal

    import dspy
    import httpx
    import litellm
    from dspy.utils.exceptions import AdapterParseError
    from dotenv import dotenv_values
    from dotenv.variables import Variable, parse_variables
    from pydantic import SecretStr, ValidationError
    from pydantic_settings import SettingsConfigDict

    import api.launcher as api_launcher
    from api.quality_gates import GateSeverity, evaluate_output
    from eval.src.eval_dataset_adapter import (
        PROMPT_ARTIFACT_JSON_TEMPLATE_SPEC,
        PROMPT_TEXT_TEMPLATE_SPEC,
        EvalCase,
        EvalDatasetError,
        load_eval_cases,
    )
    from eval.src.strategy_selector import StrategySelector
    from hemdov.application import (
        INSTRUCTION_VERSION,
        ImprovePromptCommand,
        ImprovePromptUseCase,
    )
    from hemdov.domain.entities.prompt_artifact import (
        PromptArtifact,
        dspy_prediction_to_artifact,
    )
    from hemdov.domain.errors import (
        InferenceCircuitOpenError,
        LLMAuthenticationError,
        LLMIncompleteResponseError,
        LLMInsufficientBalanceError,
        LLMUpstreamFailureError,
        LLMUpstreamTimeoutError,
        LLMUpstreamUnavailableError,
        ProfileConfigError,
        PromptBundleError,
    )
    from hemdov.domain.value_objects.model_spec import ModelSpec, ProviderProtocol
    from hemdov.infrastructure.adapters import deepseek_adapter as deepseek_adapter_module
    from hemdov.infrastructure.adapters.deepseek_adapter import (
        DeepSeekNoFallbackChatAdapter,
        DeepSeekRouteConfigError,
        create_deepseek_adapter,
    )
    from hemdov.infrastructure.config import Settings
    from hemdov.infrastructure.llm import (
        KeyedCircuitBreaker,
        ProviderRegistry,
        load_profiles,
    )
    from hemdov.infrastructure.llm.profile_loader import (
        LoadedProfiles,
        ProviderProfileConfig,
        TransportPolicy,
    )
    from hemdov.infrastructure.llm.prompt_bundle_loader import (
        LoadedPromptBundle,
        load_prompt_bundle,
    )
    from hemdov.infrastructure.pricing import resolve_rates
finally:
    if __name__ == "__main__" and _EARLY_MODE == "dry-run":
        os.environ["HEMDOV_DISABLE_DOTENV"] = "1"
    elif _HAD_PRIOR_HEMDOV_DISABLE_DOTENV:
        os.environ["HEMDOV_DISABLE_DOTENV"] = _PRIOR_HEMDOV_DISABLE_DOTENV or ""
    else:
        os.environ.pop("HEMDOV_DISABLE_DOTENV", None)

_LITELLM_MODULE_NAME = litellm.__name__

_REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE_REPORT_PATH = _REPO_ROOT / "eval/phase3-engine-comparison-40cases.json"
DEFAULT_BUNDLE_PATH = _REPO_ROOT / "models/prompt_bundle_v1.json"
MAX_WIRE_BODY_BYTES = 1 * 1024 * 1024
_RAW_CONTENT_CAP_CHARS = 64 * 1024
_DEFAULT_MAX_TOKENS = 2000
_CANONICAL_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
_PROVIDER = "deepseek"
_MODEL = "deepseek-flash"
_PLACEHOLDER_RE = re.compile(
    r"(?:\b(?:TBD|TODO|FIXME)\b|(?i:\[INSERT[^\]]*\])|\{\{.*?\}\})"
)
_CHATTY_PREFIXES = (
    "sure,",
    "here is",
    "of course",
    "certainly",
    "claro,",
    "aquí tienes",
)
_GLOBAL_ABORT_TYPES = (
    EvalDatasetError,
    PromptBundleError,
    EvalLeakageError,
    UnsupportedEvalAdapterError,
    UnknownPricingError,
    MissingTelemetryError,
    BudgetExceededError,
    UpstreamAuthAbortError,
)

# Deterministic dry-run synthetic artifact (avoid every dataset banned substring).
_MOCK_IMPROVED_PROMPT = (
    "Act as a systems architect. Define clear objectives, constraints and "
    "verification steps for the requested design. Organize the answer in "
    "phases with explicit inputs, deliverables and measurable acceptance "
    "criteria. Keep the reasoning structured, verify assumptions before "
    "proceeding, and state unknown areas explicitly instead of guessing. "
    "Include a short validation checklist and a rollback note for each phase."
)
_MOCK_ROLE = "Systems architect"
_MOCK_DIRECTIVE = "Define clear objectives, constraints and verification steps."
_MOCK_FRAMEWORK = "decomposition"
_MOCK_GUARDRAILS = (
    "State assumptions explicitly",
    "Verify constraints before answering",
    "Keep the plan measurable",
)
_MOCK_REASONING = "Synthetic deterministic evaluation response."
_MOCK_CONFIDENCE = 0.9
_SYNTHETIC_USAGE = {
    "prompt_tokens": 500,
    "completion_tokens": 300,
    "prompt_cache_hit_tokens": 0,
}


def _normalize_text(text: str) -> str:
    if not isinstance(text, str):
        return ""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = unicodedata.normalize("NFD", normalized)
    normalized = "".join(
        char for char in normalized if unicodedata.category(char) != "Mn"
    )
    normalized = normalized.casefold()
    normalized = "".join(
        char if char.isalnum() else " " for char in normalized
    )
    return " ".join(normalized.split())


def _is_locally_valid_key(key: str | None, *, prefix: str | None = None) -> bool:
    if not isinstance(key, str) or not key:
        return False
    if any(character.isspace() for character in key):
        return False
    if prefix is not None and not key.startswith(prefix):
        return False
    return True


class _IsolatedSettings(Settings):
    """Settings subclass with file, ambient env and secrets sources disabled."""

    model_config = SettingsConfigDict(**{**Settings.model_config, "env_file": None})

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        return (init_settings,)


def load_persisted_dotenv_settings(
    dotenv_path: Path | None = None,
    *,
    overrides: Mapping[str, str] | None = None,
) -> Settings:
    """Load ``Settings`` strictly from a persisted ``.env`` file only."""
    target = _REPO_ROOT / ".env" if dotenv_path is None else Path(dotenv_path)
    if not target.is_file():
        raise UnsupportedEvalAdapterError("Persisted .env file is missing")
    try:
        raw_values = dotenv_values(target, interpolate=False)
    except (OSError, UnicodeDecodeError, ValueError):
        raise UnsupportedEvalAdapterError(
            "Persisted .env file is unreadable"
        ) from None

    for value in raw_values.values():
        if not isinstance(value, str):
            continue
        try:
            has_variable = any(
                isinstance(atom, Variable) for atom in parse_variables(value)
            )
        except ValueError:
            raise UnsupportedEvalAdapterError(
                "Persisted .env contains an invalid interpolated value"
            ) from None
        if has_variable:
            raise UnsupportedEvalAdapterError(
                "Persisted .env contains environment-dependent interpolation"
            )

    merged: dict[str, str] = {
        key: value for key, value in raw_values.items() if value is not None
    }
    if overrides:
        merged.update({str(key): value for key, value in overrides.items()})
    allowed_fields = frozenset(Settings.model_fields.keys())
    filtered = {
        key: value for key, value in merged.items() if key in allowed_fields
    }
    try:
        return _IsolatedSettings(_env_file=None, **filtered)
    except (OSError, UnicodeDecodeError, ValidationError, ValueError):
        raise UnsupportedEvalAdapterError(
            "Persisted .env failed settings validation"
        ) from None


def validate_cutover_server_binding(settings: Settings) -> None:
    """Validate server binding with production rules plus exact loopback/port."""
    try:
        api_launcher.validate_server_binding(settings)
    except ValueError:
        raise UnsupportedEvalAdapterError(
            "Persisted server binding is invalid"
        ) from None
    host = settings.API_HOST
    if (
        not isinstance(host, str)
        or host != host.strip()
        or host.lower() not in {"127.0.0.1", "localhost"}
    ):
        raise UnsupportedEvalAdapterError(
            "Persisted API_HOST must be an unstripped loopback host"
        )
    if settings.API_PORT != 8001:
        raise UnsupportedEvalAdapterError("Persisted API_PORT must be 8001")


def validate_dspy_baseline_readiness(settings: Settings) -> tuple[str, str, str]:
    """Validate production DSPy dispatch semantics with exact predicates."""
    if settings.EXECUTION_ENGINE != "dspy":
        raise UnsupportedEvalAdapterError(
            "DSPy baseline requires EXECUTION_ENGINE=dspy"
        )
    if not isinstance(settings.LLM_PROVIDER, str) or (
        settings.LLM_PROVIDER.lower() != "deepseek"
    ):
        raise UnsupportedEvalAdapterError(
            "DSPy baseline requires LLM_PROVIDER=deepseek"
        )
    if settings.LLM_MODEL != _MODEL:
        raise UnsupportedEvalAdapterError(
            "DSPy baseline requires LLM_MODEL=deepseek-flash"
        )
    dspy_api_key = settings.resolve_api_key("DEEPSEEK_API_KEY")
    if not _is_locally_valid_key(dspy_api_key, prefix="sk-"):
        raise UnsupportedEvalAdapterError(
            "DSPy baseline requires a dedicated DEEPSEEK_API_KEY"
        )
    api_base = settings.DEEPSEEK_API_BASE
    try:
        lm = create_deepseek_adapter(
            model=settings.LLM_MODEL,
            api_key=dspy_api_key,
            api_base=api_base,
            temperature=0.0,
            use_v3_signature=True,
            strict_api_route=True,
        )
    except (DeepSeekRouteConfigError, ValueError):
        raise UnsupportedEvalAdapterError(
            "DSPy baseline DeepSeek strict route configuration rejected"
        ) from None
    try:
        return (settings.LLM_MODEL, dspy_api_key or "", api_base or "")
    finally:
        lm.client.close()


def build_runtime_config_fingerprint(
    settings: Settings,
    profile: ProviderProfileConfig,
    loaded_bundle: LoadedPromptBundle,
) -> dict[str, Any]:
    """Build the exact 18-key non-secret runtime fingerprint."""
    extra_body_keys = sorted(str(key) for key in profile.extra_body.keys())
    extra_body_json = json.dumps(
        profile.extra_body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    extra_body_sha256 = hashlib.sha256(
        extra_body_json.encode("utf-8")
    ).hexdigest()
    return {
        "default_profile_id": profile.spec.profile_id,
        "provider": profile.provider,
        "model": profile.model,
        "protocol": profile.protocol.value,
        "base_url": profile.base_url.rstrip("/"),
        "temperature": profile.temperature,
        "max_tokens": profile.max_tokens,
        "supports_json_mode": profile.supports_json_mode,
        "extra_body_keys": extra_body_keys,
        "extra_body_sha256": extra_body_sha256,
        "proxy_configured": bool(profile.proxy_url),
        "inference_breaker_max_failures": settings.INFERENCE_BREAKER_MAX_FAILURES,
        "inference_breaker_cooldown_seconds": (
            settings.INFERENCE_BREAKER_COOLDOWN_SECONDS
        ),
        "instruction_version": INSTRUCTION_VERSION,
        "max_bundle_demos": settings.PROMPT_BUNDLE_MAX_DEMOS,
        "bundle_id": loaded_bundle.bundle.bundle_id,
        "bundle_content_sha256": loaded_bundle.bundle.content_sha256,
        "bundle_file_sha256": loaded_bundle.file_sha256,
    }


def _valid_rate(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) >= 0.0
    )


def calculate_verified_cost(
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cache_hit_tokens: int,
) -> float:
    """Fail-closed verified cost from exact non-bool integer token counts."""
    for value in (prompt_tokens, completion_tokens, cache_hit_tokens):
        if not _valid_token_value(value):
            raise MissingTelemetryError(
                "Token counts must be representable non-negative integers"
            )
    if cache_hit_tokens > prompt_tokens:
        raise MissingTelemetryError("cache_hit_tokens exceeds prompt_tokens")
    rates = resolve_rates(provider, model)
    if rates is None:
        raise UnknownPricingError("No explicit pricing row for provider/model")
    input_rate = rates.get("input")
    output_rate = rates.get("output")
    cache_hit_rate = rates.get("cache_hit", input_rate)
    if not (
        _valid_rate(input_rate)
        and _valid_rate(output_rate)
        and _valid_rate(cache_hit_rate)
    ):
        raise UnknownPricingError("Pricing row contains invalid rates")
    uncached_in = prompt_tokens - cache_hit_tokens
    try:
        total = (
            (uncached_in / 1000.0) * float(input_rate)
            + (cache_hit_tokens / 1000.0) * float(cache_hit_rate)
            + (completion_tokens / 1000.0) * float(output_rate)
        )
    except OverflowError:
        raise MissingTelemetryError(
            "Token counts overflow floating-point cost calculation"
        ) from None
    if not math.isfinite(total):
        raise MissingTelemetryError("Computed cost is not finite")
    return total


@dataclass
class _DispatchedPostRecord:
    """Per-POST budget reservation and settlement state."""

    reserved_cost_usd: float
    usage_present: bool = False
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cache_hit_tokens: int | None = None
    settled: bool = False


@dataclass
class AttemptWireState:
    """Independent mutable wire state captured for one engine attempt."""

    budget_denied: bool = False
    budget_denied_reason: str | None = None
    attempted_http_posts: int = 0
    completed_http_posts: int = 0
    http_status: int | None = None
    body_read_error_kind: Literal["timeout", "size_limit", "stream_error"] | None = None
    envelope_malformed: bool = False
    usage_present: bool = False
    usage_invalid: bool = False
    transport_exception_kind: Literal["timeout", "connection", "other"] | None = None
    reserved_call_cost_usd: float = 0.0
    wire_latency_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cache_hit_tokens: int | None = None
    raw_content_text: str | None = None
    dispatched_posts: list[_DispatchedPostRecord] = field(default_factory=list)


@dataclass
class _RunBudget:
    rates: dict[str, float]
    max_budget_usd: float | None
    committed_spend_usd: float = 0.0
    enabled: bool = False
    max_tokens: int = _DEFAULT_MAX_TOKENS
    in_flight_reserved_usd: float = 0.0


def _valid_token_value(value: Any) -> bool:
    if type(value) is not int or value < 0:
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _extract_usage(parsed: dict[str, Any]) -> tuple[int, int, int] | None:
    usage = parsed.get("usage")
    if not isinstance(usage, dict):
        return None
    if "prompt_tokens" in usage or "completion_tokens" in usage:
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        cache_hit_tokens = usage.get("prompt_cache_hit_tokens", 0)
    elif "prompt_eval_count" in usage or "eval_count" in usage:
        prompt_tokens = usage.get("prompt_eval_count")
        completion_tokens = usage.get("eval_count")
        cache_hit_tokens = 0
    else:
        return None
    if not (
        _valid_token_value(prompt_tokens)
        and _valid_token_value(completion_tokens)
        and _valid_token_value(cache_hit_tokens)
    ):
        return None
    if cache_hit_tokens > prompt_tokens:
        return None
    return (int(prompt_tokens), int(completion_tokens), int(cache_hit_tokens))


def _parse_wire_envelope(
    state: AttemptWireState,
    body: bytes,
    http_status: int,
    post_rec: _DispatchedPostRecord | None = None,
) -> None:
    try:
        text = body.decode("utf-8")
        parsed = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        state.envelope_malformed = True
        return
    if not isinstance(parsed, dict):
        state.envelope_malformed = True
        return

    choices = parsed.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, str):
                state.raw_content_text = content[:_RAW_CONTENT_CAP_CHARS]

    usage = _extract_usage(parsed)
    if usage is not None:
        prompt_tokens, completion_tokens, cache_hit_tokens = usage
        if post_rec is not None:
            post_rec.usage_present = True
            post_rec.prompt_tokens = prompt_tokens
            post_rec.completion_tokens = completion_tokens
            post_rec.cache_hit_tokens = cache_hit_tokens
        state.usage_present = True
        state.prompt_tokens = (state.prompt_tokens or 0) + prompt_tokens
        state.completion_tokens = (
            (state.completion_tokens or 0) + completion_tokens
        )
        state.cache_hit_tokens = (state.cache_hit_tokens or 0) + cache_hit_tokens
    elif http_status == 200:
        state.usage_invalid = True


def _reconstruct_response(
    request: httpx.Request,
    response: httpx.Response,
    state: AttemptWireState,
    body: bytes,
) -> httpx.Response:
    excluded = {
        b"content-encoding",
        b"content-length",
        b"transfer-encoding",
    }
    replay_headers = [
        (key, value)
        for key, value in response.headers.raw
        if key.lower() not in excluded
    ]
    status = state.http_status if state.http_status is not None else 500
    return httpx.Response(
        status_code=status,
        headers=replay_headers,
        content=body,
        request=request,
    )


def _compute_reserved_cost(
    request: httpx.Request,
    budget: _RunBudget,
) -> tuple[float, str | None]:
    content = request.content
    if isinstance(content, (bytes, bytearray)):
        content_bytes = bytes(content)
    else:
        content_bytes = b""
    est_input_tokens = len(content_bytes)
    max_tokens = budget.max_tokens
    try:
        parsed = json.loads(content_bytes.decode("utf-8"))
        if (
            isinstance(parsed, dict)
            and type(parsed.get("max_tokens")) is int
            and parsed["max_tokens"] > 0
        ):
            max_tokens = parsed["max_tokens"]
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        pass
    rates = budget.rates
    cost = (
        (est_input_tokens / 1000.0) * float(rates["input"])
        + (max_tokens / 1000.0) * float(rates["output"])
    )
    reason = None
    if budget.enabled and budget.max_budget_usd is not None:
        if (
            budget.committed_spend_usd
            + budget.in_flight_reserved_usd
            + cost
            > budget.max_budget_usd
        ):
            reason = "projected spend exceeds max_budget_usd"
    return (cost, reason)


def _check_budget_before_dispatch(
    request: httpx.Request,
    state: AttemptWireState,
    budget: _RunBudget,
) -> _DispatchedPostRecord:
    reserved_cost, denial_reason = _compute_reserved_cost(request, budget)
    if denial_reason is not None:
        state.budget_denied = True
        state.budget_denied_reason = denial_reason
        raise BudgetExceededError(denial_reason)
    budget.in_flight_reserved_usd += reserved_cost
    state.reserved_call_cost_usd += reserved_cost
    state.attempted_http_posts += 1
    post_rec = _DispatchedPostRecord(reserved_cost_usd=reserved_cost)
    state.dispatched_posts.append(post_rec)
    return post_rec


def _record_transport_exception(
    state: AttemptWireState, exc: BaseException
) -> None:
    if isinstance(exc, httpx.TimeoutException):
        state.transport_exception_kind = "timeout"
    elif isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
        state.transport_exception_kind = "connection"
    else:
        state.transport_exception_kind = "other"


def _record_body_read_error(
    state: AttemptWireState, exc: BaseException
) -> None:
    if state.body_read_error_kind is not None:
        return
    if isinstance(exc, httpx.TimeoutException):
        state.body_read_error_kind = "timeout"
    else:
        state.body_read_error_kind = "stream_error"


class RecordingSyncTransport(httpx.BaseTransport):
    """Synchronous recording/stream-bounded transport for the DSPy path."""

    def __init__(
        self,
        inner_transport: httpx.BaseTransport,
        state: AttemptWireState | None = None,
        budget: _RunBudget | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._inner = inner_transport
        self.state = state if state is not None else AttemptWireState()
        self._budget = budget if budget is not None else _default_budget()
        self._clock = clock

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        state = self.state
        post_rec = _check_budget_before_dispatch(request, state, self._budget)
        wire_start = self._clock()
        try:
            try:
                response = self._inner.handle_request(request)
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                _record_transport_exception(state, exc)
                raise
            state.http_status = response.status_code
            body_parts: list[bytes] = []
            body_size = 0
            try:
                try:
                    for chunk in response.iter_bytes():
                        body_size += len(chunk)
                        if body_size > MAX_WIRE_BODY_BYTES:
                            state.body_read_error_kind = "size_limit"
                            raise httpx.ReadError(
                                "Wire response exceeded MAX_WIRE_BODY_BYTES"
                            )
                        body_parts.append(chunk)
                except BaseException as exc:
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    _record_body_read_error(state, exc)
                    raise
            finally:
                response.close()
            state.completed_http_posts += 1
            body = b"".join(body_parts)
            _parse_wire_envelope(
                state, body, response.status_code, post_rec
            )
            return _reconstruct_response(request, response, state, body)
        finally:
            state.wire_latency_ms = round(
                (self._clock() - wire_start) * 1000.0, 3
            )

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if callable(close):
            close()


class RecordingAsyncTransport(httpx.AsyncBaseTransport):
    """Asynchronous recording/stream-bounded transport for the direct path."""

    def __init__(
        self,
        inner_transport: httpx.AsyncBaseTransport,
        state: AttemptWireState | None = None,
        budget: _RunBudget | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._inner = inner_transport
        self.state = state if state is not None else AttemptWireState()
        self._budget = budget if budget is not None else _default_budget()
        self._clock = clock

    async def handle_async_request(
        self, request: httpx.Request
    ) -> httpx.Response:
        state = self.state
        post_rec = _check_budget_before_dispatch(
            request, state, self._budget
        )
        wire_start = self._clock()
        try:
            try:
                response = await self._inner.handle_async_request(request)
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                _record_transport_exception(state, exc)
                raise
            state.http_status = response.status_code
            body_parts: list[bytes] = []
            body_size = 0
            try:
                try:
                    async for chunk in response.aiter_bytes():
                        body_size += len(chunk)
                        if body_size > MAX_WIRE_BODY_BYTES:
                            state.body_read_error_kind = "size_limit"
                            raise httpx.ReadError(
                                "Wire response exceeded MAX_WIRE_BODY_BYTES"
                            )
                        body_parts.append(chunk)
                except BaseException as exc:
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    _record_body_read_error(state, exc)
                    raise
            finally:
                await response.aclose()
            state.completed_http_posts += 1
            body = b"".join(body_parts)
            _parse_wire_envelope(
                state, body, response.status_code, post_rec
            )
            return _reconstruct_response(request, response, state, body)
        finally:
            state.wire_latency_ms = round(
                (self._clock() - wire_start) * 1000.0, 3
            )

    async def aclose(self) -> None:
        aclose = getattr(self._inner, "aclose", None)
        if callable(aclose):
            await aclose()


def _default_budget() -> _RunBudget:
    rates = resolve_rates(_PROVIDER, _MODEL)
    if rates is None:
        rates = {"input": 0.0, "output": 0.0, "cache_hit": 0.0}
    return _RunBudget(
        rates=rates,
        max_budget_usd=None,
        enabled=False,
        max_tokens=_DEFAULT_MAX_TOKENS,
    )


@dataclass
class _VirtualClock:
    now: float = 0.0
    step: float = 0.010

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float | None = None) -> None:
        self.now += self.step if seconds is None else seconds


def _openai_response_payload(content: str) -> dict[str, Any]:
    return {
        "id": "synthetic-eval",
        "object": "chat.completion",
        "created": 1,
        "model": _MODEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": dict(_SYNTHETIC_USAGE),
    }


def _mock_direct_content() -> str:
    return json.dumps(
        {
            "improved_prompt": _MOCK_IMPROVED_PROMPT,
            "role": _MOCK_ROLE,
            "directive": _MOCK_DIRECTIVE,
            "framework": _MOCK_FRAMEWORK,
            "guardrails": list(_MOCK_GUARDRAILS),
            "reasoning": _MOCK_REASONING,
            "confidence": _MOCK_CONFIDENCE,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _mock_dspy_content() -> str:
    guardrails = "\n".join(_MOCK_GUARDRAILS)
    return (
        "[[ ## reasoning ## ]]\n"
        f"{_MOCK_REASONING}\n"
        "[[ ## improved_prompt ## ]]\n"
        f"{_MOCK_IMPROVED_PROMPT}\n"
        "[[ ## role ## ]]\n"
        f"{_MOCK_ROLE}\n"
        "[[ ## directive ## ]]\n"
        f"{_MOCK_DIRECTIVE}\n"
        "[[ ## framework ## ]]\n"
        f"{_MOCK_FRAMEWORK}\n"
        "[[ ## guardrails ## ]]\n"
        f"{guardrails}\n"
        "[[ ## confidence ## ]]\n"
        f"{_MOCK_CONFIDENCE}\n"
        "[[ ## completed ## ]]"
    )


def _make_dry_run_direct_handler(clock: _VirtualClock):
    content = _mock_direct_content()

    def _handler(request: httpx.Request) -> httpx.Response:
        clock.advance()
        return httpx.Response(200, json=_openai_response_payload(content))

    return _handler


def _make_dry_run_dspy_handler(clock: _VirtualClock):
    content = _mock_dspy_content()

    def _handler(request: httpx.Request) -> httpx.Response:
        clock.advance()
        return httpx.Response(200, json=_openai_response_payload(content))

    return _handler


def _live_sync_inner_transport() -> httpx.BaseTransport:
    return httpx.HTTPTransport()


def _live_async_inner_transport(
    profile: ProviderProfileConfig,
) -> httpx.AsyncBaseTransport:
    return httpx.AsyncHTTPTransport(proxy=profile.proxy_url)


@contextmanager
def _patched_default_httpx_client(recording_transport: RecordingSyncTransport):
    original = deepseek_adapter_module.DefaultHttpxClient

    def _factory(*_args: Any, **_kwargs: Any) -> httpx.Client:
        return httpx.Client(
            transport=recording_transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(
                60.0, connect=10.0, write=10.0, pool=5.0
            ),
        )

    deepseek_adapter_module.DefaultHttpxClient = _factory
    try:
        yield
    finally:
        deepseek_adapter_module.DefaultHttpxClient = original


def _dry_run_profile() -> ProviderProfileConfig:
    spec = ModelSpec(
        profile_id="deepseek-eval",
        provider=_PROVIDER,
        model=_MODEL,
        protocol=ProviderProtocol.OPENAI_COMPATIBLE,
        temperature=0.0,
        max_tokens=_DEFAULT_MAX_TOKENS,
        supports_json_mode=True,
    )
    return ProviderProfileConfig(
        spec=spec,
        base_url=_CANONICAL_DEEPSEEK_BASE_URL,
        api_key_env="DEEPSEEK_API_KEY",
        api_key=SecretStr("sk-" + "dryrun-local-mock"),
        available=True,
        transport_policy=TransportPolicy(
            max_retries=0,
            follow_redirects=False,
            trust_env=False,
        ),
        extra_body={},
        proxy_url=None,
    )


def _dry_run_settings() -> Settings:
    return _IsolatedSettings(
        _env_file=None,
        PROMPT_BUNDLE_MAX_DEMOS=2,
    )


def _validate_live_default_profile(loaded: LoadedProfiles) -> ProviderProfileConfig:
    if loaded.default_profile_id is None:
        raise UnsupportedEvalAdapterError(
            "Live profile configuration has no default profile"
        )
    default_profile = None
    for profile in loaded.profiles:
        if profile.spec.profile_id == loaded.default_profile_id:
            default_profile = profile
            break
    if default_profile is None:
        raise UnsupportedEvalAdapterError(
            "Live default profile is not present in configured profiles"
        )
    if default_profile.available is not True:
        raise UnsupportedEvalAdapterError(
            "Live default profile is unavailable"
        )
    if default_profile.provider != _PROVIDER:
        raise UnsupportedEvalAdapterError(
            "Live default profile must use provider deepseek"
        )
    if default_profile.model != _MODEL:
        raise UnsupportedEvalAdapterError(
            "Live default profile must use model deepseek-flash"
        )
    if default_profile.protocol is not ProviderProtocol.OPENAI_COMPATIBLE:
        raise UnsupportedEvalAdapterError(
            "Live default profile must use openai_compatible protocol"
        )
    if default_profile.base_url.rstrip("/") != _CANONICAL_DEEPSEEK_BASE_URL:
        raise UnsupportedEvalAdapterError(
            "Live default profile must use the canonical DeepSeek base_url"
        )
    if default_profile.temperature != 0.0:
        raise UnsupportedEvalAdapterError(
            "Live default profile must use temperature 0.0"
        )
    if default_profile.max_tokens != _DEFAULT_MAX_TOKENS:
        raise UnsupportedEvalAdapterError(
            "Live default profile must use max_tokens 2000"
        )
    return default_profile


def _check_leakage(cases: Sequence[EvalCase], loaded_bundle: LoadedPromptBundle) -> None:
    variants: list[tuple[str, frozenset[str]]] = []
    for case in cases:
        for text in (case.input, case.context, f"{case.input} {case.context}"):
            norm = _normalize_text(text)
            if norm:
                variants.append((norm, frozenset(norm.split())))
    for demo in loaded_bundle.bundle.demos:
        for text in (
            demo.original_idea,
            demo.context,
            f"{demo.original_idea} {demo.context}",
        ):
            norm = _normalize_text(text)
            if not norm:
                continue
            tokens = frozenset(norm.split())
            for variant_norm, variant_tokens in variants:
                if norm == variant_norm:
                    raise EvalLeakageError(
                        "Prompt bundle demo overlaps eval dataset"
                    )
                if len(tokens) >= 4 and len(variant_tokens) >= 4:
                    union = tokens | variant_tokens
                    if union:
                        similarity = len(tokens & variant_tokens) / len(union)
                        if similarity >= 0.80:
                            raise EvalLeakageError(
                                "Prompt bundle demo is too similar to eval dataset"
                            )


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    repeat_index: int
    e2e_latency_ms: float
    wire_latency_ms: float | None
    attempted_http_posts: int
    completed_http_posts: int
    http_status: int | None
    usage_present: bool
    prompt_tokens: int | None
    completion_tokens: int | None
    cache_hit_tokens: int | None
    cost_usd: float | None
    contract_pass: bool
    json_format_pass: bool | None
    text_completeness_pass: bool | None
    diagnostic_min_confidence_pass: bool | None
    diagnostic_should_contain_ratio: float | None
    quality_gates_v0_1_pass: bool | None
    quality_gates_v0_2_warnings: list[str]
    failure_kind: str | None
    failure_detail: str | None


@dataclass(frozen=True, slots=True)
class EngineCaseRecord:
    case_id: str
    complexity: str
    expect_json: bool
    run_order_index: int
    attempts: list[AttemptRecord]
    contract_pass: bool
    json_format_pass: bool | None
    e2e_latency_ms: float
    attempted_http_posts_min: int
    attempted_http_posts_max: int
    total_cost_usd: float
    diagnostic_min_confidence_pass: bool | None
    diagnostic_should_contain_ratio: float | None


@dataclass(frozen=True, slots=True)
class CaseComparisonRecord:
    case_id: str
    complexity: str
    expect_json: bool
    first_engine: str
    dspy: EngineCaseRecord
    direct: EngineCaseRecord


@dataclass(frozen=True, slots=True)
class EngineSummary:
    case_count: int
    attempt_count: int
    contract_pass_count: int
    contract_pass_rate: float
    json_case_count: int
    json_format_pass_count: int
    json_format_pass_rate: float | None
    min_http_posts_per_attempt: int
    max_http_posts_per_attempt: int
    p50_latency_ms: float
    p95_latency_ms: float
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cache_hit_tokens: int
    total_cost_usd: float
    reserved_unpriced_spend_usd: float
    unpriced_failed_attempts_count: int
    unhandled_5xx_count: int
    diagnostic_min_confidence_pass_rate: float | None
    diagnostic_should_contain_avg: float | None


@dataclass
class _EngineAccumulator:
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_cache_hit_tokens: int = 0
    total_cost_usd: float = 0.0
    reserved_unpriced_spend_usd: float = 0.0
    unpriced_failed_attempts_count: int = 0
    unhandled_5xx_count: int = 0


def _round3(value: float) -> float:
    return round(float(value), 3)


def _round6(value: float) -> float:
    return round(float(value), 6)


def _round8(value: float) -> float:
    return round(float(value), 8)


def _hard_asserts_pass(case: EvalCase, artifact: PromptArtifact) -> tuple[bool, str | None]:
    prompt_text = artifact.improved_prompt
    asserts = case.asserts
    if len(prompt_text.strip()) < asserts["minFinalPromptLength"]:
        return (False, "minFinalPromptLength not met")
    lowered = prompt_text.lower()
    for phrase in asserts["mustNotContain"]:
        if phrase.lower() in lowered:
            return (False, "mustNotContain phrase present")
    if asserts["mustNotHavePlaceholders"] and _PLACEHOLDER_RE.search(prompt_text):
        return (False, "placeholder marker present")
    if asserts["mustNotBeChatty"] and lowered.startswith(_CHATTY_PREFIXES):
        return (False, "chatty prefix present")
    return (True, None)


def _quality_gate_diagnostics(
    report: Any,
) -> tuple[bool | None, list[str]]:
    if report is None:
        return (None, [])
    warnings = sorted(
        gate_id
        for gate_id, result in report.v0_2_gates.items()
        if result.status in (GateSeverity.WARN, GateSeverity.FAIL)
    )
    return (bool(report.v0_1_pass), warnings)


def _direct_raw_json_pass(raw_text: str | None) -> tuple[bool, Any]:
    if not isinstance(raw_text, str):
        return (False, None)
    try:
        parsed = json.loads(raw_text)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return (False, None)
    try:
        report = evaluate_output(
            raw_text,
            template_id="json",
            template_spec=PROMPT_ARTIFACT_JSON_TEMPLATE_SPEC,
        )
    except Exception:  # boundary: gate report must fail closed, never crash eval
        report = None
    if not isinstance(parsed, dict):
        return (False, report)
    required_string_keys = ("improved_prompt", "role", "directive", "framework")
    for key in required_string_keys:
        value = parsed.get(key)
        if not isinstance(value, str) or not value.strip():
            return (False, report)
    guardrails = parsed.get("guardrails")
    if not isinstance(guardrails, list) or not guardrails:
        return (False, report)
    if not all(
        isinstance(item, str) and item.strip() for item in guardrails
    ):
        return (False, report)
    try:
        PromptArtifact.from_mapping(parsed)
    except (LLMIncompleteResponseError, ValueError, TypeError):
        return (False, report)
    if report is None:
        return (False, None)
    gate1 = report.v0_1_gates.get("gate1_format")
    if gate1 is None or gate1.status != GateSeverity.PASS:
        return (False, report)
    if report.v0_1_pass is not True:
        return (False, report)
    j1 = report.v0_2_gates.get("J1_empty")
    if j1 is None or j1.status != GateSeverity.PASS:
        return (False, report)
    return (True, report)


def _non_blank_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _dspy_raw_structured_ok(prediction: Any) -> bool:
    if prediction is None:
        return False
    for attr in ("improved_prompt", "role", "directive", "framework"):
        if not hasattr(prediction, attr):
            return False
        if not _non_blank_string(getattr(prediction, attr)):
            return False
    if not hasattr(prediction, "guardrails"):
        return False
    guardrails = prediction.guardrails
    if isinstance(guardrails, str):
        if not any(line.strip() for line in guardrails.split("\n")):
            return False
    elif isinstance(guardrails, list):
        if not guardrails:
            return False
        if not all(_non_blank_string(item) for item in guardrails):
            return False
    else:
        return False
    try:
        dspy_prediction_to_artifact(prediction)
    except (LLMIncompleteResponseError, ValueError, TypeError):
        return False
    return True


@dataclass
class _ScoringResult:
    artifact: PromptArtifact | None
    json_format_pass: bool | None
    text_completeness_pass: bool | None
    hard_asserts_pass: bool
    hard_assert_failure: str | None
    diagnostic_min_confidence_pass: bool | None
    diagnostic_should_contain_ratio: float | None
    quality_gates_v0_1_pass: bool | None
    quality_gates_v0_2_warnings: list[str]


def _empty_scoring_failure(case: EvalCase) -> _ScoringResult:
    return _ScoringResult(
        artifact=None,
        json_format_pass=False if case.expect_json else None,
        text_completeness_pass=None if case.expect_json else False,
        hard_asserts_pass=False,
        hard_assert_failure="no artifact produced",
        diagnostic_min_confidence_pass=None,
        diagnostic_should_contain_ratio=None,
        quality_gates_v0_1_pass=None,
        quality_gates_v0_2_warnings=[],
    )


def _score_attempt(
    case: EvalCase,
    engine: str,
    result: Any,
    state: AttemptWireState,
) -> _ScoringResult:
    artifact: PromptArtifact | None = None
    raw_report: Any = None
    json_format_pass: bool | None = None
    text_completeness_pass: bool | None = None

    if isinstance(result, PromptArtifact):
        artifact = result
    elif result is not None and engine == "direct":
        try:
            artifact = PromptArtifact(
                improved_prompt=result.improved_prompt,
                role=result.role,
                directive=result.directive,
                framework=result.framework,
                guardrails=tuple(result.guardrails),
                reasoning=result.reasoning,
                confidence=result.confidence,
            )
        except (LLMIncompleteResponseError, ValueError, TypeError):
            artifact = None
    elif result is not None and engine == "dspy":
        try:
            artifact = dspy_prediction_to_artifact(result).artifact
        except (LLMIncompleteResponseError, ValueError, TypeError):
            artifact = None

    if case.expect_json:
        if engine == "direct":
            json_format_pass, raw_report = _direct_raw_json_pass(
                state.raw_content_text
            )
            quality_pass, warnings = _quality_gate_diagnostics(raw_report)
        else:
            json_format_pass = _dspy_raw_structured_ok(result)
            quality_pass, warnings = (None, [])
        text_completeness_pass = None
    else:
        json_format_pass = None
        if artifact is not None:
            try:
                report = evaluate_output(
                    artifact.improved_prompt,
                    template_id="improved_prompt_md",
                    template_spec=PROMPT_TEXT_TEMPLATE_SPEC,
                )
            except Exception:  # boundary: gate report must fail closed
                report = None
            quality_pass, warnings = _quality_gate_diagnostics(report)
            gate1_ok = False
            if report is not None:
                gate1 = report.v0_1_gates.get("gate1_format")
                gate1_ok = gate1 is not None and gate1.status == GateSeverity.PASS
            text_completeness_pass = bool(
                gate1_ok
                and len(artifact.improved_prompt.strip())
                >= case.asserts["minFinalPromptLength"]
            )
        else:
            text_completeness_pass = False
            quality_pass, warnings = (None, [])

    hard_ok = False
    hard_failure: str | None = "no artifact produced"
    diagnostic_min_confidence: bool | None = None
    diagnostic_should_contain: float | None = None
    if artifact is not None:
        hard_ok, hard_failure = _hard_asserts_pass(case, artifact)
        if artifact.confidence is not None:
            diagnostic_min_confidence = (
                artifact.confidence >= float(case.asserts["minConfidence"])
            )
        should_contain = case.asserts["shouldContain"]
        if should_contain:
            lowered = artifact.improved_prompt.lower()
            hits = sum(
                1
                for phrase in should_contain
                if phrase.lower() in lowered
            )
            diagnostic_should_contain = _round6(hits / len(should_contain))

    return _ScoringResult(
        artifact=artifact,
        json_format_pass=json_format_pass,
        text_completeness_pass=text_completeness_pass,
        hard_asserts_pass=hard_ok,
        hard_assert_failure=hard_failure,
        diagnostic_min_confidence_pass=diagnostic_min_confidence,
        diagnostic_should_contain_ratio=diagnostic_should_contain,
        quality_gates_v0_1_pass=quality_pass,
        quality_gates_v0_2_warnings=warnings,
    )


def _account_attempt_spend(
    state: AttemptWireState,
    budget: _RunBudget,
    accumulator: _EngineAccumulator,
) -> float | None:
    if state.attempted_http_posts < 1:
        return None
    attempt_cost_sum = 0.0
    any_priced = False
    for post in state.dispatched_posts:
        if post.settled:
            continue
        if post.usage_present:
            prompt_tokens = post.prompt_tokens
            completion_tokens = post.completion_tokens
            cache_hit_tokens = post.cache_hit_tokens
            if (
                prompt_tokens is None
                or completion_tokens is None
                or cache_hit_tokens is None
            ):
                raise MissingTelemetryError(
                    "Missing accumulated usage telemetry"
                )
            cost = calculate_verified_cost(
                _PROVIDER,
                _MODEL,
                prompt_tokens,
                completion_tokens,
                cache_hit_tokens,
            )
            budget.in_flight_reserved_usd = max(
                0.0, budget.in_flight_reserved_usd - post.reserved_cost_usd
            )
            budget.committed_spend_usd += cost
            accumulator.total_cost_usd += cost
            accumulator.total_prompt_tokens += prompt_tokens
            accumulator.total_completion_tokens += completion_tokens
            accumulator.total_cache_hit_tokens += cache_hit_tokens
            post.settled = True
            attempt_cost_sum += cost
            any_priced = True
        else:
            budget.in_flight_reserved_usd = max(
                0.0, budget.in_flight_reserved_usd - post.reserved_cost_usd
            )
            budget.committed_spend_usd += post.reserved_cost_usd
            accumulator.reserved_unpriced_spend_usd += (
                post.reserved_cost_usd
            )
            accumulator.unpriced_failed_attempts_count += 1
            post.settled = True
    if any_priced:
        return _round8(attempt_cost_sum)
    return None


def _token_fields(state: AttemptWireState) -> tuple[int | None, int | None, int | None]:
    if not state.usage_present:
        return (None, None, None)
    return (state.prompt_tokens, state.completion_tokens, state.cache_hit_tokens)


def _failure_record(
    case: EvalCase,
    *,
    repeat_index: int,
    e2e_latency_ms: float,
    state: AttemptWireState,
    cost_usd: float | None,
    failure_kind: str,
    failure_detail: str | None,
) -> AttemptRecord:
    prompt_tokens, completion_tokens, cache_hit_tokens = _token_fields(state)
    return AttemptRecord(
        repeat_index=repeat_index,
        e2e_latency_ms=_round3(e2e_latency_ms),
        wire_latency_ms=state.wire_latency_ms,
        attempted_http_posts=state.attempted_http_posts,
        completed_http_posts=state.completed_http_posts,
        http_status=state.http_status,
        usage_present=state.usage_present,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cache_hit_tokens=cache_hit_tokens,
        cost_usd=cost_usd,
        contract_pass=False,
        json_format_pass=False if case.expect_json else None,
        text_completeness_pass=None if case.expect_json else False,
        diagnostic_min_confidence_pass=None,
        diagnostic_should_contain_ratio=None,
        quality_gates_v0_1_pass=None,
        quality_gates_v0_2_warnings=[],
        failure_kind=failure_kind,
        failure_detail=failure_detail,
    )


def _classify_and_build_attempt(
    case: EvalCase,
    engine: str,
    *,
    repeat_index: int,
    result: Any,
    exception: BaseException | None,
    state: AttemptWireState,
    e2e_latency_ms: float,
    cost_usd: float | None,
    accumulator: _EngineAccumulator,
) -> AttemptRecord:
    if state.budget_denied:
        raise BudgetExceededError(
            state.budget_denied_reason or "projected spend exceeds max_budget_usd"
        )

    # Ladder Step 2: auth/billing refusal aborts globally.
    if state.http_status in (401, 402) or isinstance(
        exception, (LLMAuthenticationError, LLMInsufficientBalanceError)
    ):
        raise UpstreamAuthAbortError("Upstream authentication/billing refusal")

    # Ladder Step 3: pre-dispatch breaker denial.
    if isinstance(exception, InferenceCircuitOpenError) and (
        state.attempted_http_posts == 0
    ):
        return _failure_record(
            case,
            repeat_index=repeat_index,
            e2e_latency_ms=e2e_latency_ms,
            state=state,
            cost_usd=cost_usd,
            failure_kind="circuit_breaker_open",
            failure_detail="inference circuit breaker denied admission",
        )

    # Ladder Step 4: successful return without wire activity.
    if exception is None and state.attempted_http_posts == 0:
        raise MissingTelemetryError(
            "Engine returned without any HTTP wire activity"
        )

    # Ladder Step 5: streaming body-read failure after headers.
    if state.body_read_error_kind is not None:
        if state.http_status is not None and 500 <= state.http_status <= 599:
            accumulator.unhandled_5xx_count += 1
        mapping = {
            "timeout": "body_read_timeout",
            "size_limit": "body_size_limit",
            "stream_error": "body_stream_error",
        }
        return _failure_record(
            case,
            repeat_index=repeat_index,
            e2e_latency_ms=e2e_latency_ms,
            state=state,
            cost_usd=cost_usd,
            failure_kind=mapping[state.body_read_error_kind],
            failure_detail="wire body read failed",
        )

    # Ladder Step 6: pre-response transport failure (explicitly parenthesized).
    pre_response_failure = state.completed_http_posts == 0 and (
        state.transport_exception_kind in ("timeout", "connection", "other")
        or isinstance(
            exception,
            (
                LLMUpstreamTimeoutError,
                LLMUpstreamUnavailableError,
                TimeoutError,
                LLMUpstreamFailureError,
            ),
        )
    )
    if pre_response_failure:
        is_timeout = state.transport_exception_kind == "timeout" or isinstance(
            exception, (LLMUpstreamTimeoutError, TimeoutError)
        )
        return _failure_record(
            case,
            repeat_index=repeat_index,
            e2e_latency_ms=e2e_latency_ms,
            state=state,
            cost_usd=cost_usd,
            failure_kind="timeout" if is_timeout else "transport_error",
            failure_detail="pre-response transport failure",
        )

    # Ladder Step 7: non-200 HTTP status covering every non-200 status.
    if state.completed_http_posts >= 1 and state.http_status != 200:
        status = state.http_status if state.http_status is not None else 0
        if status == 429:
            failure_kind = "rate_limit"
        elif 300 <= status <= 399:
            failure_kind = "http_redirect"
        elif 400 <= status <= 499:
            failure_kind = "http_4xx"
        elif 500 <= status <= 599:
            failure_kind = "http_5xx"
            accumulator.unhandled_5xx_count += 1
        else:
            failure_kind = "http_unexpected_status"
        return _failure_record(
            case,
            repeat_index=repeat_index,
            e2e_latency_ms=e2e_latency_ms,
            state=state,
            cost_usd=cost_usd,
            failure_kind=failure_kind,
            failure_detail=f"non-200 HTTP status {status}",
        )

    # Ladder Step 8: HTTP 200 malformed wire envelope.
    if state.envelope_malformed:
        return _failure_record(
            case,
            repeat_index=repeat_index,
            e2e_latency_ms=e2e_latency_ms,
            state=state,
            cost_usd=cost_usd,
            failure_kind="malformed_envelope",
            failure_detail="wire envelope was not a JSON object",
        )

    # Ladder Step 9: HTTP 200 valid JSON envelope with missing/invalid usage.
    if state.http_status == 200 and (
        state.usage_invalid or not state.usage_present
    ):
        raise MissingTelemetryError(
            "HTTP 200 response has missing or invalid usage telemetry"
        )

    # Ladder Step 10: HTTP 200 valid usage followed by an exception.
    if exception is not None:
        if isinstance(exception, (LLMIncompleteResponseError, AdapterParseError)):
            return _failure_record(
                case,
                repeat_index=repeat_index,
                e2e_latency_ms=e2e_latency_ms,
                state=state,
                cost_usd=cost_usd,
                failure_kind="incomplete_artifact",
                failure_detail="engine returned incomplete artifact",
            )
        accumulator.unhandled_5xx_count += 1
        return _failure_record(
            case,
            repeat_index=repeat_index,
            e2e_latency_ms=e2e_latency_ms,
            state=state,
            cost_usd=cost_usd,
            failure_kind="unhandled",
            failure_detail=type(exception).__name__,
        )

    # Ladder Step 11: parsed artifact / format / hard assertions.
    if result is None:
        accumulator.unhandled_5xx_count += 1
        return _failure_record(
            case,
            repeat_index=repeat_index,
            e2e_latency_ms=e2e_latency_ms,
            state=state,
            cost_usd=cost_usd,
            failure_kind="unhandled",
            failure_detail="engine returned no result",
        )

    scoring = _score_attempt(case, engine, result, state)
    format_ok = (
        scoring.json_format_pass is True
        if case.expect_json
        else scoring.text_completeness_pass is True
    )
    contract_pass = bool(
        scoring.artifact is not None
        and format_ok
        and scoring.hard_asserts_pass
    )
    failure_kind: str | None = None
    failure_detail: str | None = None
    if not contract_pass:
        if not format_ok:
            failure_kind = "json_format" if case.expect_json else "text_completeness"
            failure_detail = (
                "raw wire JSON strictness failed"
                if case.expect_json and engine == "direct"
                else (
                    "structured prediction compliance failed"
                    if case.expect_json
                    else "text completeness check failed"
                )
            )
        elif not scoring.hard_asserts_pass:
            failure_kind = "hard_assert"
            failure_detail = scoring.hard_assert_failure

    prompt_tokens, completion_tokens, cache_hit_tokens = _token_fields(state)
    return AttemptRecord(
        repeat_index=repeat_index,
        e2e_latency_ms=_round3(e2e_latency_ms),
        wire_latency_ms=state.wire_latency_ms,
        attempted_http_posts=state.attempted_http_posts,
        completed_http_posts=state.completed_http_posts,
        http_status=state.http_status,
        usage_present=state.usage_present,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cache_hit_tokens=cache_hit_tokens,
        cost_usd=cost_usd,
        contract_pass=contract_pass,
        json_format_pass=scoring.json_format_pass,
        text_completeness_pass=scoring.text_completeness_pass,
        diagnostic_min_confidence_pass=scoring.diagnostic_min_confidence_pass,
        diagnostic_should_contain_ratio=scoring.diagnostic_should_contain_ratio,
        quality_gates_v0_1_pass=scoring.quality_gates_v0_1_pass,
        quality_gates_v0_2_warnings=scoring.quality_gates_v0_2_warnings,
        failure_kind=failure_kind,
        failure_detail=failure_detail,
    )


async def _noop_repository_getter():
    return None


async def _run_direct_attempt(
    case: EvalCase,
    *,
    loaded_profiles: LoadedProfiles,
    loaded_bundle: LoadedPromptBundle,
    settings: Settings,
    budget: _RunBudget,
    accumulator: _EngineAccumulator,
    inference_breaker: KeyedCircuitBreaker,
    persistence_breaker: KeyedCircuitBreaker,
    clock: Callable[[], float],
    mode: str,
    virtual_clock: _VirtualClock | None,
) -> tuple[AttemptRecord, AttemptWireState, float]:
    state = AttemptWireState()
    try:
        if mode == "dry-run":
            if virtual_clock is None:
                raise UnsupportedEvalAdapterError("Missing dry-run virtual clock")
            inner_async: httpx.AsyncBaseTransport = httpx.MockTransport(
                _make_dry_run_direct_handler(virtual_clock)
            )
        else:
            default_profile = _validate_live_default_profile(loaded_profiles)
            inner_async = _live_async_inner_transport(default_profile)
        recording_async = RecordingAsyncTransport(
            inner_async,
            state=state,
            budget=budget,
            clock=clock,
        )

        def _transport_factory(
            _profile: ProviderProfileConfig,
        ) -> httpx.AsyncBaseTransport:
            return recording_async

        registry = ProviderRegistry(
            loaded_profiles,
            transport_factory=_transport_factory,
        )
        use_case = ImprovePromptUseCase(
            registry=registry,
            inference_breaker=inference_breaker,
            persistence_breaker=persistence_breaker,
            prompt_repository_getter=_noop_repository_getter,
            metrics_calculator=None,
            total_timeout_seconds=119.0,
            inference_timeout_seconds=115.0,
            sqlite_enabled=False,
            prompt_bundle=loaded_bundle.bundle,
            max_bundle_demos=settings.PROMPT_BUNDLE_MAX_DEMOS,
        )
        exception: BaseException | None = None
        result: Any = None
        cost_usd: float | None = None
        e2e_latency_ms = 0.0
        try:
            try:
                start = clock()
                try:
                    result = await use_case.execute(
                        ImprovePromptCommand(
                            idea=case.input,
                            context=case.context,
                        )
                    )
                except Exception as exc:  # boundary: classify per attempt
                    exception = exc
                end = clock()
                e2e_latency_ms = (end - start) * 1000.0
            finally:
                await registry.aclose()
        finally:
            cost_usd = _account_attempt_spend(state, budget, accumulator)
        record = _classify_and_build_attempt(
            case,
            "direct",
            repeat_index=0,
            result=result,
            exception=exception,
            state=state,
            e2e_latency_ms=e2e_latency_ms,
            cost_usd=cost_usd,
            accumulator=accumulator,
        )
        return (record, state, e2e_latency_ms)
    except _GLOBAL_ABORT_TYPES:
        raise
    except Exception as exc:  # boundary: convert construction error
        raise UnsupportedEvalAdapterError(
            f"Direct engine setup failed: {type(exc).__name__}"
        ) from None


def _run_dspy_attempt(
    case: EvalCase,
    *,
    dspy_model: str,
    dspy_api_key: str,
    dspy_api_base: str,
    budget: _RunBudget,
    accumulator: _EngineAccumulator,
    clock: Callable[[], float],
    mode: str,
    virtual_clock: _VirtualClock | None,
) -> tuple[AttemptRecord, AttemptWireState, float]:
    state = AttemptWireState()
    try:
        if mode == "dry-run":
            if virtual_clock is None:
                raise UnsupportedEvalAdapterError("Missing dry-run virtual clock")
            inner_sync: httpx.BaseTransport = httpx.MockTransport(
                _make_dry_run_dspy_handler(virtual_clock)
            )
        else:
            inner_sync = _live_sync_inner_transport()
        recording_sync = RecordingSyncTransport(
            inner_sync,
            state=state,
            budget=budget,
            clock=clock,
        )
        exception: BaseException | None = None
        result: Any = None
        with _patched_default_httpx_client(recording_sync):
            lm = create_deepseek_adapter(
                model=dspy_model,
                api_key=dspy_api_key,
                api_base=dspy_api_base,
                temperature=0.0,
                use_v3_signature=True,
                strict_api_route=True,
            )
            cost_usd: float | None = None
            e2e_latency_ms = 0.0
            try:
                try:
                    with dspy.context(
                        lm=lm,
                        adapter=DeepSeekNoFallbackChatAdapter(),
                    ):
                        selector = StrategySelector(
                            use_nlac=False,
                            complex_enabled=False,
                        )
                        start = clock()
                        try:
                            strategy = selector.select(case.input, case.context)
                            prediction = strategy.improve(case.input, case.context)
                            result = prediction
                        except Exception as exc:  # boundary: classify per attempt
                            exception = exc
                        end = clock()
                    e2e_latency_ms = (end - start) * 1000.0
                finally:
                    lm.client.close()
            finally:
                cost_usd = _account_attempt_spend(state, budget, accumulator)
        record = _classify_and_build_attempt(
            case,
            "dspy",
            repeat_index=0,
            result=result,
            exception=exception,
            state=state,
            e2e_latency_ms=e2e_latency_ms,
            cost_usd=cost_usd,
            accumulator=accumulator,
        )
        return (record, state, e2e_latency_ms)
    except _GLOBAL_ABORT_TYPES:
        raise
    except Exception as exc:  # boundary: convert construction error
        raise UnsupportedEvalAdapterError(
            f"DSPy engine setup failed: {type(exc).__name__}"
        ) from None


def _reduce_attempts(
    case: EvalCase,
    attempts: Sequence[AttemptRecord],
    *,
    run_order_index: int,
) -> EngineCaseRecord:
    repeats = len(attempts)
    majority = (repeats // 2) + 1
    contract_pass = (
        sum(1 for attempt in attempts if attempt.contract_pass is True) >= majority
    )
    if case.expect_json:
        json_format_pass: bool | None = (
            sum(1 for attempt in attempts if attempt.json_format_pass is True)
            >= majority
        )
    else:
        json_format_pass = None
    latencies = [attempt.e2e_latency_ms for attempt in attempts]
    median_latency = statistics.median(latencies) if latencies else 0.0
    posts = [attempt.attempted_http_posts for attempt in attempts]
    min_posts = min(posts) if posts else 0
    max_posts = max(posts) if posts else 0
    total_cost = round(
        sum(
            attempt.cost_usd
            for attempt in attempts
            if attempt.cost_usd is not None
        ),
        8,
    )
    confidence_vals = [
        attempt.diagnostic_min_confidence_pass
        for attempt in attempts
        if attempt.diagnostic_min_confidence_pass is not None
    ]
    if confidence_vals:
        confidence_reduced: bool | None = (
            sum(1 for value in confidence_vals if value)
            > len(confidence_vals) / 2
        )
    else:
        confidence_reduced = None
    ratio_vals = [
        attempt.diagnostic_should_contain_ratio
        for attempt in attempts
        if attempt.diagnostic_should_contain_ratio is not None
    ]
    ratio_reduced: float | None = (
        _round6(sum(ratio_vals) / len(ratio_vals)) if ratio_vals else None
    )
    return EngineCaseRecord(
        case_id=case.case_id,
        complexity=case.expected_complexity,
        expect_json=case.expect_json,
        run_order_index=run_order_index,
        attempts=list(attempts),
        contract_pass=bool(contract_pass),
        json_format_pass=json_format_pass,
        e2e_latency_ms=_round3(median_latency),
        attempted_http_posts_min=min_posts,
        attempted_http_posts_max=max_posts,
        total_cost_usd=total_cost,
        diagnostic_min_confidence_pass=confidence_reduced,
        diagnostic_should_contain_ratio=ratio_reduced,
    )


def _nearest_rank_percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    rank = math.ceil(percentile * len(ordered))
    index = max(0, min(len(ordered) - 1, rank - 1))
    return _round3(ordered[index])


def _build_engine_summary(
    engine_cases: Sequence[EngineCaseRecord],
    accumulator: _EngineAccumulator,
) -> EngineSummary:
    case_count = len(engine_cases)
    attempts = [
        attempt for case_record in engine_cases for attempt in case_record.attempts
    ]
    attempt_count = len(attempts)
    contract_pass_count = sum(
        1 for case_record in engine_cases if case_record.contract_pass is True
    )
    contract_pass_rate = (
        _round6(contract_pass_count / case_count) if case_count else 0.0
    )
    json_cases = [
        case_record for case_record in engine_cases if case_record.expect_json
    ]
    json_case_count = len(json_cases)
    json_format_pass_count = sum(
        1 for case_record in json_cases if case_record.json_format_pass is True
    )
    json_format_pass_rate: float | None = (
        _round6(json_format_pass_count / json_case_count)
        if json_case_count
        else None
    )
    if attempts:
        min_posts = min(attempt.attempted_http_posts for attempt in attempts)
        max_posts = max(attempt.attempted_http_posts for attempt in attempts)
    else:
        min_posts = 0
        max_posts = 0
    latencies = [case_record.e2e_latency_ms for case_record in engine_cases]
    p50 = _nearest_rank_percentile(latencies, 0.50)
    p95 = _nearest_rank_percentile(latencies, 0.95)
    confidence_vals = [
        case_record.diagnostic_min_confidence_pass
        for case_record in engine_cases
        if case_record.diagnostic_min_confidence_pass is not None
    ]
    confidence_rate: float | None = (
        _round6(sum(1 for value in confidence_vals if value) / len(confidence_vals))
        if confidence_vals
        else None
    )
    ratio_vals = [
        case_record.diagnostic_should_contain_ratio
        for case_record in engine_cases
        if case_record.diagnostic_should_contain_ratio is not None
    ]
    ratio_avg: float | None = (
        _round6(sum(ratio_vals) / len(ratio_vals)) if ratio_vals else None
    )
    return EngineSummary(
        case_count=case_count,
        attempt_count=attempt_count,
        contract_pass_count=contract_pass_count,
        contract_pass_rate=contract_pass_rate,
        json_case_count=json_case_count,
        json_format_pass_count=json_format_pass_count,
        json_format_pass_rate=json_format_pass_rate,
        min_http_posts_per_attempt=min_posts,
        max_http_posts_per_attempt=max_posts,
        p50_latency_ms=p50,
        p95_latency_ms=p95,
        total_prompt_tokens=accumulator.total_prompt_tokens,
        total_completion_tokens=accumulator.total_completion_tokens,
        total_cache_hit_tokens=accumulator.total_cache_hit_tokens,
        total_cost_usd=_round8(accumulator.total_cost_usd),
        reserved_unpriced_spend_usd=_round8(
            accumulator.reserved_unpriced_spend_usd
        ),
        unpriced_failed_attempts_count=(
            accumulator.unpriced_failed_attempts_count
        ),
        unhandled_5xx_count=accumulator.unhandled_5xx_count,
        diagnostic_min_confidence_pass_rate=confidence_rate,
        diagnostic_should_contain_avg=ratio_avg,
    )


def _summary_value(summary: Any, key: str) -> Any:
    if isinstance(summary, Mapping):
        return summary.get(key)
    return getattr(summary, key)


def evaluate_gate_conditions(
    direct_summary: EngineSummary | Mapping[str, Any],
    dspy_summary: EngineSummary | Mapping[str, Any],
    case_comparisons: Sequence[CaseComparisonRecord | Mapping[str, Any]] | None = None,
) -> tuple[dict[str, bool], bool]:
    """Pure exact gate evaluation: returns ``(gate_checks, gate_passed)``."""
    direct = direct_summary
    dspy = dspy_summary

    if case_comparisons is None:
        c1 = False
    else:
        comparisons = list(case_comparisons)
        direct_ids: list[str] = []
        dspy_ids: list[str] = []
        pair_mismatch = False
        for comparison in comparisons:
            if isinstance(comparison, Mapping):
                direct_case = comparison.get("direct")
                dspy_case = comparison.get("dspy")
            else:
                direct_case = comparison.direct
                dspy_case = comparison.dspy
            direct_id = (
                direct_case.get("case_id")
                if isinstance(direct_case, Mapping)
                else getattr(direct_case, "case_id", None)
            )
            dspy_id = (
                dspy_case.get("case_id")
                if isinstance(dspy_case, Mapping)
                else getattr(dspy_case, "case_id", None)
            )
            if not isinstance(direct_id, str) or not isinstance(dspy_id, str):
                pair_mismatch = True
                continue
            if direct_id != dspy_id:
                pair_mismatch = True
            direct_ids.append(direct_id)
            dspy_ids.append(dspy_id)
        c1 = (
            len(comparisons) == 40
            and not pair_mismatch
            and len(set(direct_ids)) == 40
            and len(set(dspy_ids)) == 40
            and set(direct_ids) == set(dspy_ids)
            and _summary_value(direct, "case_count") == 40
            and _summary_value(dspy, "case_count") == 40
        )

    def _is_exact_int_one(value: Any) -> bool:
        return type(value) is int and value == 1

    c2 = (
        _is_exact_int_one(_summary_value(direct, "min_http_posts_per_attempt"))
        and _is_exact_int_one(_summary_value(direct, "max_http_posts_per_attempt"))
        and _is_exact_int_one(_summary_value(dspy, "min_http_posts_per_attempt"))
        and _is_exact_int_one(_summary_value(dspy, "max_http_posts_per_attempt"))
    )

    direct_case_count = _summary_value(direct, "case_count")
    direct_pass_count = _summary_value(direct, "contract_pass_count")
    dspy_pass_count = _summary_value(dspy, "contract_pass_count")
    c3 = bool(
        isinstance(direct_case_count, int)
        and not isinstance(direct_case_count, bool)
        and isinstance(direct_pass_count, int)
        and not isinstance(direct_pass_count, bool)
        and isinstance(dspy_pass_count, int)
        and not isinstance(dspy_pass_count, bool)
        and direct_pass_count * 40 >= 39 * direct_case_count
        and direct_pass_count >= dspy_pass_count - 1
    )

    direct_json_rate = _summary_value(direct, "json_format_pass_rate")
    c4 = (
        not isinstance(direct_json_rate, bool)
        and isinstance(direct_json_rate, (int, float))
        and float(direct_json_rate) == 1.0
    )

    def _is_number(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    dspy_p95 = _summary_value(dspy, "p95_latency_ms")
    direct_p95 = _summary_value(direct, "p95_latency_ms")
    c5 = False
    if _is_number(dspy_p95) and _is_number(direct_p95) and dspy_p95 > 0:
        direct_dec = Decimal(str(round(float(direct_p95), 3)))
        dspy_dec = Decimal(str(round(float(dspy_p95), 3)))
        c5 = direct_dec <= dspy_dec * Decimal("1.15")

    dspy_cost = _summary_value(dspy, "total_cost_usd")
    direct_cost = _summary_value(direct, "total_cost_usd")
    c6 = False
    if _is_number(dspy_cost) and _is_number(direct_cost) and dspy_cost > 0:
        direct_dec = Decimal(str(round(float(direct_cost), 8)))
        dspy_dec = Decimal(str(round(float(dspy_cost), 8)))
        c6 = direct_dec <= dspy_dec * Decimal("1.25")

    unhandled_5xx = _summary_value(direct, "unhandled_5xx_count")
    c7 = type(unhandled_5xx) is int and unhandled_5xx == 0

    checks = {
        "c1": bool(c1),
        "c2": bool(c2),
        "c3": bool(c3),
        "c4": bool(c4),
        "c5": bool(c5),
        "c6": bool(c6),
        "c7": bool(c7),
    }
    return (checks, all(checks.values()))


def _git_sha() -> str:
    import subprocess

    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(_REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return "unknown"
    if completed.returncode != 0:
        return "unknown"
    return completed.stdout.strip() or "unknown"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _resolve_live_clock() -> Callable[[], float]:
    return time.perf_counter


async def _run_evaluation(
    *,
    mode: str,
    repeats: int,
    max_budget_usd: float | None,
    bundle_path: Path,
    output_path: Path,
    clock: Callable[[], float],
    virtual_clock: _VirtualClock | None,
    settings: Settings,
    loaded_profiles: LoadedProfiles,
    loaded_bundle: LoadedPromptBundle,
    dspy_model: str,
    dspy_api_key: str,
    dspy_api_base: str,
    cases: Sequence[EvalCase],
) -> dict[str, Any]:
    started_at = _utc_now()
    rates = resolve_rates(_PROVIDER, _MODEL)
    if rates is None:
        raise UnknownPricingError("No explicit pricing row for deepseek-flash")
    budget = _RunBudget(
        rates=rates,
        max_budget_usd=max_budget_usd,
        committed_spend_usd=0.0,
        enabled=mode == "live",
        max_tokens=_DEFAULT_MAX_TOKENS,
    )

    if mode == "live":
        inference_breaker = KeyedCircuitBreaker(
            max_failures=settings.INFERENCE_BREAKER_MAX_FAILURES,
            cooldown_seconds=settings.INFERENCE_BREAKER_COOLDOWN_SECONDS,
        )
    else:
        inference_breaker = KeyedCircuitBreaker(
            max_failures=5,
            cooldown_seconds=60.0,
        )
    persistence_breaker = KeyedCircuitBreaker(
        max_failures=5,
        cooldown_seconds=300.0,
    )
    dspy_accumulator = _EngineAccumulator()
    direct_accumulator = _EngineAccumulator()
    engine_cases: dict[str, list[EngineCaseRecord]] = {"dspy": [], "direct": []}
    comparisons: list[CaseComparisonRecord] = []

    dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)

    if output_path.exists() and output_path.is_dir():
        raise UnsupportedEvalAdapterError(
            "Eval report output path is a directory"
        )
    if output_path.parent.exists() and not output_path.parent.is_dir():
        raise UnsupportedEvalAdapterError(
            "Eval report output parent is not a directory"
        )

    profile = (
        _validate_live_default_profile(loaded_profiles)
        if mode == "live"
        else _dry_run_profile()
    )
    fingerprint = build_runtime_config_fingerprint(
        settings,
        profile,
        loaded_bundle,
    )

    for case_index, case in enumerate(cases):
        first_engine = "dspy" if case_index % 2 == 0 else "direct"
        dspy_attempts: list[AttemptRecord] = []
        direct_attempts: list[AttemptRecord] = []
        for repeat_index in range(repeats):
            order = (
                ("dspy", "direct")
                if first_engine == "dspy"
                else ("direct", "dspy")
            )
            for engine in order:
                if engine == "dspy":
                    record, _state, _latency = _run_dspy_attempt(
                        case,
                        dspy_model=dspy_model,
                        dspy_api_key=dspy_api_key,
                        dspy_api_base=dspy_api_base,
                        budget=budget,
                        accumulator=dspy_accumulator,
                        clock=clock,
                        mode=mode,
                        virtual_clock=virtual_clock,
                    )
                    # repeat index is stamped during reduction construction below
                    dspy_attempts.append(
                        AttemptRecord(**{**asdict(record), "repeat_index": repeat_index})
                    )
                else:
                    record, _state, _latency = await _run_direct_attempt(
                        case,
                        loaded_profiles=loaded_profiles,
                        loaded_bundle=loaded_bundle,
                        settings=settings,
                        budget=budget,
                        accumulator=direct_accumulator,
                        inference_breaker=inference_breaker,
                        persistence_breaker=persistence_breaker,
                        clock=clock,
                        mode=mode,
                        virtual_clock=virtual_clock,
                    )
                    direct_attempts.append(
                        AttemptRecord(**{**asdict(record), "repeat_index": repeat_index})
                    )

        dspy_case_record = _reduce_attempts(
            case,
            dspy_attempts,
            run_order_index=0 if first_engine == "dspy" else 1,
        )
        direct_case_record = _reduce_attempts(
            case,
            direct_attempts,
            run_order_index=0 if first_engine == "direct" else 1,
        )
        engine_cases["dspy"].append(dspy_case_record)
        engine_cases["direct"].append(direct_case_record)
        comparisons.append(
            CaseComparisonRecord(
                case_id=case.case_id,
                complexity=case.expected_complexity,
                expect_json=case.expect_json,
                first_engine=first_engine,
                dspy=dspy_case_record,
                direct=direct_case_record,
            )
        )

    dspy_summary = _build_engine_summary(
        engine_cases["dspy"], dspy_accumulator
    )
    direct_summary = _build_engine_summary(
        engine_cases["direct"], direct_accumulator
    )
    if mode == "live":
        if (
            dspy_summary.p95_latency_ms <= 0
            or dspy_summary.total_cost_usd <= 0
        ):
            raise MissingTelemetryError(
                "Live DSPy baseline has zero timing or cost telemetry"
            )
    gate_checks, gate_passed = evaluate_gate_conditions(
        direct_summary,
        dspy_summary,
        comparisons,
    )

    by_complexity = {"simple": 0, "moderate": 0, "complex": 0}
    for case in cases:
        by_complexity[case.expected_complexity] += 1
    finished_at = _utc_now()
    report: dict[str, Any] = {
        "schema_version": "1.0",
        "run_mode": mode,
        "git_sha": _git_sha(),
        "started_at": started_at,
        "finished_at": finished_at,
        "dataset_summary": {
            "total_cases": len(cases),
            "by_complexity": by_complexity,
            "json_cases": sum(1 for case in cases if case.expect_json),
        },
        "runtime_config_fingerprint": fingerprint,
        "eval_run_policy": {
            "interleaved_order": True,
            "repeats": repeats,
            "max_budget_usd": max_budget_usd,
        },
        "engines": {
            "dspy": asdict(dspy_summary),
            "direct": asdict(direct_summary),
        },
        "gate_checks": gate_checks,
        "gate_passed": gate_passed,
        "cases": [asdict(comparison) for comparison in comparisons],
    }
    serialized = (
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )
    tmp_path: Path | None = None
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output_path.parent,
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(serialized)
            tmp_file.flush()
        os.replace(tmp_path, output_path)
        tmp_path = None
    except OSError:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise UnsupportedEvalAdapterError("Unable to write eval report") from None
    return report


def _preflight_budget_minimum(repeats: int) -> Decimal:
    rates = resolve_rates(_PROVIDER, _MODEL)
    if rates is None:
        raise UnknownPricingError("No explicit pricing row for deepseek-flash")
    input_rate = Decimal(str(rates["input"]))
    output_rate = Decimal(str(rates["output"]))
    per_call = (
        Decimal("2500") / Decimal("1000") * input_rate
        + Decimal("2000") / Decimal("1000") * output_rate
    )
    return Decimal(40) * Decimal(repeats) * Decimal(2) * per_call


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the Phase 3 40-case dspy vs direct eval gate."
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=["dry-run", "live"],
    )
    parser.add_argument(
        "--confirm-live-spend",
        action="store_true",
        default=False,
    )
    parser.add_argument(
        "--max-budget-usd",
        type=float,
        default=None,
    )
    parser.add_argument(
        "--bundle",
        default=str(DEFAULT_BUNDLE_PATH),
    )
    parser.add_argument(
        "--output",
        required=True,
    )
    parser.add_argument(
        "--repeats",
        type=int,
        choices=[1, 3],
        default=1,
    )
    return parser


def _load_bundle_for_path(bundle_path: Path) -> LoadedPromptBundle:
    bundle_settings = _IsolatedSettings(
        _env_file=None,
        PROMPT_BUNDLE_PATH=str(bundle_path),
    )
    loaded = load_prompt_bundle(
        bundle_settings,
        expected_instruction_version=INSTRUCTION_VERSION,
    )
    if loaded is None:
        raise PromptBundleError("Prompt bundle path was not configured")
    return loaded


def _run_main(
    args: argparse.Namespace,
    *,
    effective_inherited_env: Mapping[str, str],
) -> int:
    mode = args.mode
    if mode == "live":
        validate_inherited_live_env(effective_inherited_env)
        os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
        os.environ["LITELLM_MODE"] = "PRODUCTION"
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    else:
        os.environ["HEMDOV_DISABLE_DOTENV"] = "1"
        os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
        os.environ["LITELLM_MODE"] = "PRODUCTION"
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"

    output_path = Path(args.output)
    bundle_path = Path(args.bundle)

    if mode == "dry-run":
        if args.confirm_live_spend:
            print(
                "Refusing dry-run: --confirm-live-spend is live-only",
                file=sys.stderr,
            )
            return 2
        if args.max_budget_usd is not None:
            print(
                "Refusing dry-run: --max-budget-usd is live-only",
                file=sys.stderr,
            )
            return 2
        try:
            if output_path.resolve() == LIVE_REPORT_PATH.resolve():
                print(
                    "Refusing dry-run: output path is reserved for live eval",
                    file=sys.stderr,
                )
                return 2
        except OSError:
            pass
        max_budget_usd: float | None = None
    else:
        if not args.confirm_live_spend:
            print(
                "Refusing live eval: --confirm-live-spend is required",
                file=sys.stderr,
            )
            return 2
        if args.max_budget_usd is None:
            max_budget_usd = 0.30
        else:
            max_budget_usd = float(args.max_budget_usd)
        if not math.isfinite(max_budget_usd) or max_budget_usd <= 0.0:
            print(
                "Invalid --max-budget-usd: must be a finite float > 0.0",
                file=sys.stderr,
            )
            return 2
        minimum_budget = _preflight_budget_minimum(args.repeats)
        if Decimal(str(max_budget_usd)) < minimum_budget:
            print(
                "Refusing live eval: --max-budget-usd is below the "
                "minimum preflight budget",
                file=sys.stderr,
            )
            return 2

    loaded_bundle = _load_bundle_for_path(bundle_path)

    if mode == "live":
        settings = load_persisted_dotenv_settings()
        dspy_model, dspy_api_key, dspy_api_base = (
            validate_dspy_baseline_readiness(settings)
        )
        try:
            loaded_profiles = load_profiles(settings)
        except ProfileConfigError:
            raise UnsupportedEvalAdapterError(
                "Live profile configuration is invalid"
            ) from None
        _validate_live_default_profile(loaded_profiles)
    else:
        settings = _dry_run_settings()
        loaded_profiles = LoadedProfiles(
            default_profile_id="deepseek-eval",
            profiles=(_dry_run_profile(),),
        )
        dspy_model = _MODEL
        dspy_api_key = "sk-" + "dryrun-local-mock"
        dspy_api_base = _CANONICAL_DEEPSEEK_BASE_URL

    cases = load_eval_cases()
    _check_leakage(cases, loaded_bundle)

    if mode == "dry-run":
        virtual_clock = _VirtualClock()
        clock: Callable[[], float] = virtual_clock
    else:
        virtual_clock = None
        clock = _resolve_live_clock()

    report = asyncio.run(
        _run_evaluation(
            mode=mode,
            repeats=args.repeats,
            max_budget_usd=max_budget_usd,
            bundle_path=bundle_path,
            output_path=output_path,
            clock=clock,
            virtual_clock=virtual_clock,
            settings=settings,
            loaded_profiles=loaded_profiles,
            loaded_bundle=loaded_bundle,
            dspy_model=dspy_model,
            dspy_api_key=dspy_api_key,
            dspy_api_base=dspy_api_base,
            cases=cases,
        )
    )
    return 0 if report["gate_passed"] is True else 1


def main(
    argv: list[str] | None = None,
    *,
    inherited_env: Mapping[str, str] | None = None,
) -> int:
    """CLI entry point for the Phase 3 comparison eval gate."""
    effective_inherited_env = (
        _PRE_MUTATION_INHERITED_ENV
        if inherited_env is None
        else inherited_env
    )
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if isinstance(code, int):
            return code
        return 2
    try:
        return _run_main(
            args,
            effective_inherited_env=effective_inherited_env,
        )
    except _GLOBAL_ABORT_TYPES as exc:
        print(f"Phase 3 eval aborted: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
