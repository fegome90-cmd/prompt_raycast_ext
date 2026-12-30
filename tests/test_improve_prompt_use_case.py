"""Unit tests for the direct-engine application use case and instructions."""

import asyncio
import json
import logging
import time
from types import SimpleNamespace

import pytest

from hemdov.application import improve_prompt_use_case as use_case_module
from hemdov.application.improve_prompt_use_case import (
    PERSISTENCE_BREAKER_KEY,
    ImprovePromptCommand,
    ImprovePromptResult,
    ImprovePromptUseCase,
)
from hemdov.application.prompt_instructions import (
    DEFAULT_MAX_BUNDLE_DEMOS,
    INSTRUCTION_VERSION,
    SYSTEM_PROMPT_MODERATE,
    SYSTEM_PROMPT_SIMPLE,
    build_user_prompt,
)
from hemdov.domain.errors import (
    InferenceCircuitOpenError,
    LLMAuthenticationError,
    LLMIncompleteResponseError,
    LLMInsufficientBalanceError,
    LLMRateLimitError,
    LLMUpstreamFailureError,
    LLMUpstreamTimeoutError,
    LLMUpstreamUnavailableError,
    PersistenceOperationError,
    ProfileUnavailableError,
    PromptBundleError,
    UnknownProfileError,
)
from hemdov.domain.ports.circuit_breaker_port import CircuitAdmission, CircuitState
from hemdov.domain.ports.structured_llm_port import (
    LLMCallMetadata,
    StructuredLLMResponse,
)
from hemdov.domain.services.complexity_analyzer import ComplexityLevel
from hemdov.domain.services.prompt_response_helpers import generate_stable_prompt_id
from hemdov.domain.value_objects import (
    PROMPT_BUNDLE_SCHEMA_VERSION,
    PromptBundle,
    PromptDemo,
)
from hemdov.domain.value_objects.model_spec import ModelSpec, ProviderProtocol
from hemdov.infrastructure.config import Settings
from hemdov.infrastructure.persistence import sqlite_prompt_repository as sqlite_repo_module
from hemdov.infrastructure.persistence.sqlite_prompt_repository import (
    SQLitePromptRepository,
)

PROFILE_ID = "deepseek-flash"
PROVIDER = "deepseek"
MODEL = "deepseek-flash"


def _default_payload(**overrides):
    payload = {
        "improved_prompt": "Act as a senior reviewer. Provide concise, actionable feedback.",
        "role": "Senior code reviewer",
        "directive": "Review the provided changes",
        "framework": "chain-of-thought",
        "guardrails": [
            "Be concise",
            "Do not invent facts",
            "Ask for missing context",
        ],
        "reasoning": "Clarified role and constraints.",
        "confidence": 0.84,
    }
    payload.update(overrides)
    return payload


def _json_response_text(**overrides):
    return json.dumps(_default_payload(**overrides))


def _make_spec(
    profile_id=PROFILE_ID,
    provider=PROVIDER,
    model=MODEL,
) -> ModelSpec:
    return ModelSpec(
        profile_id=profile_id,
        provider=provider,
        model=model,
        protocol=ProviderProtocol.OPENAI_COMPATIBLE,
    )


class FakeAdapter:
    def __init__(self, model_spec=None, *, raw_text=None, behavior=None):
        self._model_spec = model_spec or _make_spec()
        self.raw_text = raw_text if raw_text is not None else _json_response_text()
        self.behavior = behavior
        self.calls = []

    @property
    def model_spec(self) -> ModelSpec:
        return self._model_spec

    def response(self) -> StructuredLLMResponse:
        return StructuredLLMResponse(
            raw_text=self.raw_text,
            metadata=LLMCallMetadata(
                provider=self._model_spec.provider,
                model=self._model_spec.model,
                profile_id=self._model_spec.profile_id,
            ),
        )

    async def generate_structured(
        self, *, system_prompt, user_prompt, max_tokens=None
    ) -> StructuredLLMResponse:
        self.calls.append(
            SimpleNamespace(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_tokens=max_tokens,
            )
        )
        if self.behavior is not None:
            result = await self.behavior(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_tokens=max_tokens,
            )
            if result is not None:
                return result
        return self.response()

    async def aclose(self) -> None:
        return None


class FakeRegistry:
    def __init__(
        self,
        *,
        default_profile_id=PROFILE_ID,
        adapters=None,
        known_profiles=None,
    ):
        self._default_profile_id = default_profile_id
        self._adapters = dict(adapters or {})
        if known_profiles is None:
            self._known_profiles = set(self._adapters)
        else:
            self._known_profiles = set(known_profiles)
        self.has_profile_calls = []
        self.get_adapter_calls = []
        self.default_profile_id_accesses = 0

    @property
    def default_profile_id(self):
        self.default_profile_id_accesses += 1
        return self._default_profile_id

    def has_profile(self, profile_id):
        self.has_profile_calls.append(profile_id)
        return profile_id in self._known_profiles

    def get_default_summary(self):
        return None

    def get_adapter(self, profile_id):
        self.get_adapter_calls.append(profile_id)
        if profile_id not in self._known_profiles:
            raise KeyError(profile_id)
        return self._adapters.get(profile_id)

    def list_profiles(self):
        return ()

    def is_default_available(self):
        return False

    def is_any_available(self):
        return bool(self._adapters)

    async def aclose(self):
        return None


def _closed_admission(*, generation=1, is_probe=False):
    return CircuitAdmission(
        allowed=True,
        state=CircuitState.HALF_OPEN if is_probe else CircuitState.CLOSED,
        is_probe=is_probe,
        generation=generation,
    )


def _probe_admission(*, generation=2):
    return CircuitAdmission(
        allowed=True,
        state=CircuitState.HALF_OPEN,
        is_probe=True,
        generation=generation,
    )


class FakeCircuitBreaker:
    def __init__(
        self,
        *,
        admissions=None,
        try_acquire_error=None,
        try_acquire_behavior=None,
    ):
        self._admissions = list(admissions) if admissions is not None else [
            _closed_admission()
        ]
        self._admission_index = 0
        self._try_acquire_error = try_acquire_error
        self._try_acquire_behavior = try_acquire_behavior
        self.acquire_calls = []
        self.success_calls = []
        self.failure_calls = []
        self.release_calls = []
        self.get_state_calls = []

    async def try_acquire(self, key):
        self.acquire_calls.append(key)
        if self._try_acquire_behavior is not None:
            return await self._try_acquire_behavior(key)
        if self._try_acquire_error is not None:
            raise self._try_acquire_error
        admission = self._admissions[
            min(self._admission_index, len(self._admissions) - 1)
        ]
        self._admission_index += 1
        return admission

    async def record_success(self, key, *, generation, is_probe=False):
        self.success_calls.append((key, generation, is_probe))

    async def record_failure(self, key, *, generation, is_probe=False):
        self.failure_calls.append((key, generation, is_probe))

    async def release_probe(self, key, *, generation):
        self.release_calls.append((key, generation))

    async def get_state(self, key):
        self.get_state_calls.append(key)
        return CircuitState.CLOSED


class FakeRepository:
    def __init__(self, save_behavior=None):
        self._save_behavior = save_behavior
        self.saved = []
        self.save_calls = 0

    async def save(self, history):
        self.save_calls += 1
        if self._save_behavior is not None:
            result = await self._save_behavior(history)
            if result is not None:
                return result
        self.saved.append(history)
        return len(self.saved)


class RepositoryGetter:
    def __init__(self, repo=None, *, behavior=None):
        self.repo = repo
        self.behavior = behavior
        self.calls = 0

    async def __call__(self):
        self.calls += 1
        if self.behavior is not None:
            return await self.behavior()
        return self.repo


class FakeMetricsCalculator:
    def __init__(self, behavior=None):
        self.behavior = behavior
        self.calls = []

    def calculate_from_history(self, **kwargs):
        self.calls.append(kwargs)
        if self.behavior is not None:
            return self.behavior(**kwargs)
        return SimpleNamespace(overall_score=1.0)


class StubComplexityAnalyzer:
    def __init__(self, result=ComplexityLevel.SIMPLE, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def analyze(self, original_idea, context):
        self.calls.append((original_idea, context))
        if self.error is not None:
            raise self.error
        return self.result


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def monotonic(self):
        return self.now


def _demo_dict(
    demo_id: str,
    complexity: str,
    *,
    original_idea: str | None = None,
    context: str = "",
    **overrides,
):
    data = {
        "demo_id": demo_id,
        "complexity": complexity,
        "original_idea": original_idea or f"{complexity} idea {demo_id}",
        "context": context,
        "improved_prompt": f"Improved prompt for {demo_id}.",
        "role": "Demo role",
        "directive": "Demo directive",
        "framework": "chain-of-thought",
        "guardrails": ["Be concise", "Stay factual", "Ask for context"],
        "reasoning": f"Reasoning for {demo_id}",
        "confidence": 0.75,
    }
    data.update(overrides)
    return data


def _make_bundle(
    *,
    bundle_id: str = "bundle.v1",
    instruction_version: str = INSTRUCTION_VERSION,
    demos: list[dict] | None = None,
) -> PromptBundle:
    if demos is None:
        demos = [
            _demo_dict("simple-1", "simple"),
            _demo_dict("simple-2", "simple"),
            _demo_dict("moderate-1", "moderate", context="  ctx one  "),
            _demo_dict("moderate-2", "moderate"),
        ]
    demo_objects = tuple(PromptDemo.from_dict(item) for item in demos)
    content_sha256 = PromptBundle.compute_content_sha256(
        schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
        bundle_id=bundle_id,
        instruction_version=instruction_version,
        source_dataset="eval/datasets/bundle_seed_demos.json",
        created_at="2026-12-30T00:00:00Z",
        demos=demo_objects,
    )
    return PromptBundle(
        schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
        bundle_id=bundle_id,
        instruction_version=instruction_version,
        source_dataset="eval/datasets/bundle_seed_demos.json",
        created_at="2026-12-30T00:00:00Z",
        demos=demo_objects,
        content_sha256=content_sha256,
    )


def _build_use_case(
    *,
    adapter=None,
    registry=None,
    inference_breaker=None,
    persistence_breaker=None,
    repository=None,
    getter=None,
    complexity_analyzer=None,
    metrics_calculator=None,
    total_timeout_seconds=119.0,
    inference_timeout_seconds=115.0,
    persistence_timeout_seconds=2.0,
    sqlite_enabled=True,
    prompt_bundle=None,
    max_bundle_demos=DEFAULT_MAX_BUNDLE_DEMOS,
):
    if adapter is None:
        adapter = FakeAdapter()
    if registry is None:
        registry = FakeRegistry(adapters={adapter.model_spec.profile_id: adapter})
    if inference_breaker is None:
        inference_breaker = FakeCircuitBreaker(
            admissions=[_closed_admission(generation=1)]
        )
    if persistence_breaker is None:
        persistence_breaker = FakeCircuitBreaker(
            admissions=[_closed_admission(generation=5)]
        )
    if repository is None:
        repository = FakeRepository()
    if getter is None:
        getter = RepositoryGetter(repository)
    if complexity_analyzer is None:
        complexity_analyzer = StubComplexityAnalyzer(ComplexityLevel.SIMPLE)

    use_case = ImprovePromptUseCase(
        registry,
        inference_breaker,
        persistence_breaker,
        getter,
        complexity_analyzer=complexity_analyzer,
        metrics_calculator=metrics_calculator,
        total_timeout_seconds=total_timeout_seconds,
        inference_timeout_seconds=inference_timeout_seconds,
        persistence_timeout_seconds=persistence_timeout_seconds,
        sqlite_enabled=sqlite_enabled,
        prompt_bundle=prompt_bundle,
        max_bundle_demos=max_bundle_demos,
    )
    return SimpleNamespace(
        use_case=use_case,
        adapter=adapter,
        registry=registry,
        inference_breaker=inference_breaker,
        persistence_breaker=persistence_breaker,
        repository=repository,
        getter=getter,
        metrics_calculator=metrics_calculator,
    )


# ---------------------------------------------------------------------------
# prompt_instructions
# ---------------------------------------------------------------------------


def test_prompt_instruction_constants_are_verbatim():
    assert INSTRUCTION_VERSION == "direct-v1"
    assert SYSTEM_PROMPT_SIMPLE == (
        "You transform a user's raw idea into a concise, high-quality structured "
        "prompt following the Architect pattern: Role + Directive + Framework + "
        "Guardrails.\n\n"
        "Keep `improved_prompt` concise and actionable (target <= 800 characters).\n"
        "Return ONLY a single valid JSON object with no markdown fences and no "
        "surrounding prose, containing these exact keys:\n"
        '- "improved_prompt": string (non-empty complete structured prompt '
        "including role, directive, framework, and guardrails)\n"
        '- "role": string (non-empty AI role description extracted from the '
        "improved prompt)\n"
        '- "directive": string (non-empty core directive or mission extracted '
        "from the improved prompt)\n"
        '- "framework": string (one of: "chain-of-thought", '
        '"tree-of-thoughts", "decomposition", "role-playing", "general")\n'
        '- "guardrails": array of 3 to 5 non-empty constraint strings\n'
        '- "reasoning": string (brief explanation of why these improvements '
        "were made)\n"
        '- "confidence": number between 0.0 and 1.0 representing confidence in '
        "prompt quality"
    )
    assert SYSTEM_PROMPT_MODERATE == (
        "You transform a user's raw idea into a thorough, State-of-the-Art (SOTA) "
        "structured prompt following the Architect pattern: Role + Directive + "
        "Framework + Guardrails.\n\n"
        "Provide detailed structure, explicit reasoning steps, and clear "
        "constraints (target <= 2000 characters for `improved_prompt`).\n"
        "Return ONLY a single valid JSON object with no markdown fences and no "
        "surrounding prose, containing these exact keys:\n"
        '- "improved_prompt": string (non-empty complete structured prompt '
        "including role, directive, framework, and guardrails)\n"
        '- "role": string (non-empty AI role description extracted from the '
        "improved prompt)\n"
        '- "directive": string (non-empty core directive or mission extracted '
        "from the improved prompt)\n"
        '- "framework": string (one of: "chain-of-thought", '
        '"tree-of-thoughts", "decomposition", "role-playing", "general")\n'
        '- "guardrails": array of 3 to 5 non-empty constraint strings\n'
        '- "reasoning": string (explanation of why these improvements were made)\n'
        '- "confidence": number between 0.0 and 1.0 representing confidence in '
        "prompt quality"
    )


def test_build_user_prompt_includes_context_only_when_non_blank():
    assert build_user_prompt("idea", "") == (
        "Original Idea:\nidea\n\nRespond with a single JSON object."
    )
    assert build_user_prompt("idea", "   ") == (
        "Original Idea:\nidea\n\nRespond with a single JSON object."
    )
    assert build_user_prompt("idea", "ctx") == (
        "Original Idea:\nidea\n\nAdditional Context:\nctx\n\n"
        "Respond with a single JSON object."
    )


# ---------------------------------------------------------------------------
# Input / profile / pre-admission validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("idea", ["", "   ", "\n\t "])
@pytest.mark.asyncio
async def test_blank_idea_rejected_before_profile_lookup(idea):
    h = _build_use_case()
    with pytest.raises(ValueError, match="idea cannot be empty or whitespace-only"):
        await h.use_case.execute(ImprovePromptCommand(idea=idea))

    assert h.registry.has_profile_calls == []
    assert h.registry.get_adapter_calls == []
    assert h.registry.default_profile_id_accesses == 0
    assert h.inference_breaker.acquire_calls == []
    assert h.persistence_breaker.acquire_calls == []
    assert h.adapter.calls == []


@pytest.mark.parametrize(
    "error",
    [ValueError("bad input"), TypeError("not a string")],
    ids=["value-error", "type-error"],
)
@pytest.mark.asyncio
async def test_complexity_analyzer_failure_occurs_before_try_acquire(error):
    analyzer = StubComplexityAnalyzer(error=error)
    h = _build_use_case(complexity_analyzer=analyzer)

    with pytest.raises(type(error)) as exc_info:
        await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert exc_info.value is error
    assert analyzer.calls == [("valid idea", "")]
    assert h.inference_breaker.acquire_calls == []
    assert h.inference_breaker.failure_calls == []
    assert h.inference_breaker.release_calls == []
    assert h.adapter.calls == []


@pytest.mark.asyncio
async def test_missing_default_profile_raises_profile_unavailable_none():
    registry = FakeRegistry(default_profile_id=None, adapters={})
    h = _build_use_case(registry=registry)

    with pytest.raises(ProfileUnavailableError) as exc_info:
        await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert exc_info.value.profile_id is None
    assert not isinstance(exc_info.value, KeyError)
    assert registry.default_profile_id_accesses == 1
    assert registry.get_adapter_calls == []
    assert h.inference_breaker.acquire_calls == []


@pytest.mark.asyncio
async def test_unknown_profile_precedes_unavailable_default_profile():
    registry = FakeRegistry(default_profile_id=None, adapters={})
    h = _build_use_case(registry=registry)

    with pytest.raises(UnknownProfileError) as exc_info:
        await h.use_case.execute(
            ImprovePromptCommand(idea="valid idea", profile_id="missing-profile")
        )

    assert exc_info.value.profile_id == "missing-profile"
    assert registry.has_profile_calls == ["missing-profile"]
    assert registry.get_adapter_calls == []
    assert h.inference_breaker.acquire_calls == []


@pytest.mark.asyncio
async def test_known_but_unavailable_profile_raises_profile_unavailable():
    registry = FakeRegistry(
        default_profile_id=PROFILE_ID,
        adapters={},
        known_profiles={PROFILE_ID, "known-unavailable"},
    )
    h = _build_use_case(registry=registry)

    with pytest.raises(ProfileUnavailableError) as exc_info:
        await h.use_case.execute(
            ImprovePromptCommand(
                idea="valid idea", profile_id="known-unavailable"
            )
        )

    assert exc_info.value.profile_id == "known-unavailable"
    assert registry.has_profile_calls == ["known-unavailable"]
    assert registry.get_adapter_calls == ["known-unavailable"]
    assert h.inference_breaker.acquire_calls == []


@pytest.mark.asyncio
async def test_explicit_profile_uses_that_profiles_adapter_and_history_identity():
    default_adapter = FakeAdapter()
    secondary_spec = _make_spec("secondary", "openrouter", "model-x")
    secondary_adapter = FakeAdapter(secondary_spec)
    registry = FakeRegistry(
        default_profile_id=PROFILE_ID,
        adapters={
            PROFILE_ID: default_adapter,
            "secondary": secondary_adapter,
        },
    )
    h = _build_use_case(registry=registry, adapter=default_adapter)

    result = await h.use_case.execute(
        ImprovePromptCommand(idea="valid idea", profile_id="secondary")
    )

    assert default_adapter.calls == []
    assert len(secondary_adapter.calls) == 1
    assert result.provider == "openrouter"
    assert result.model == "model-x"
    assert result.strategy_meta["profile"] == "secondary"
    assert len(h.repository.saved) == 1
    assert h.repository.saved[0].provider == "openrouter"
    assert h.repository.saved[0].model == "model-x"


# ---------------------------------------------------------------------------
# Complexity routing, truncation, result mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    (
        "complexity",
        "expected_strategy",
        "expected_system_prompt",
        "expected_complexity_value",
    ),
    [
        (
            ComplexityLevel.SIMPLE,
            "simple",
            SYSTEM_PROMPT_SIMPLE,
            "simple",
        ),
        (
            ComplexityLevel.MODERATE,
            "moderate",
            SYSTEM_PROMPT_MODERATE,
            "moderate",
        ),
        (
            ComplexityLevel.COMPLEX,
            "moderate",
            SYSTEM_PROMPT_MODERATE,
            "complex",
        ),
    ],
    ids=["simple", "moderate", "complex"],
)
@pytest.mark.asyncio
async def test_complexity_routing(
    complexity,
    expected_strategy,
    expected_system_prompt,
    expected_complexity_value,
):
    analyzer = StubComplexityAnalyzer(complexity)
    adapter = FakeAdapter()
    h = _build_use_case(adapter=adapter, complexity_analyzer=analyzer)

    result = await h.use_case.execute(
        ImprovePromptCommand(idea="idea text", context="ctx")
    )

    assert result.strategy == expected_strategy
    assert result.backend == expected_strategy
    assert analyzer.calls == [("idea text", "ctx")]
    assert adapter.calls[0].system_prompt == expected_system_prompt
    assert adapter.calls[0].user_prompt == build_user_prompt("idea text", "ctx")
    assert result.strategy_meta["complexity"] == expected_complexity_value
    assert result.strategy_meta["strategy"] == expected_strategy


@pytest.mark.asyncio
async def test_simple_strategy_truncation_suffix_limit():
    long_prompt = "x" * 900
    adapter = FakeAdapter(raw_text=_json_response_text(improved_prompt=long_prompt))
    h = _build_use_case(
        adapter=adapter,
        complexity_analyzer=StubComplexityAnalyzer(ComplexityLevel.SIMPLE),
    )

    result = await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert result.improved_prompt == "x" * 800 + "..."
    assert len(result.improved_prompt) <= 803
    assert result.improved_prompt.endswith("...")


@pytest.mark.asyncio
async def test_moderate_strategy_truncation_no_suffix_limit():
    long_prompt = "y" * 2100
    adapter = FakeAdapter(raw_text=_json_response_text(improved_prompt=long_prompt))
    h = _build_use_case(
        adapter=adapter,
        complexity_analyzer=StubComplexityAnalyzer(ComplexityLevel.COMPLEX),
    )

    result = await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert result.improved_prompt == "y" * 2000
    assert len(result.improved_prompt) <= 2000
    assert not result.improved_prompt.endswith("...")


@pytest.mark.asyncio
async def test_result_mapping_and_strategy_meta():
    adapter = FakeAdapter(
        raw_text=_json_response_text(reasoning="Because yes", confidence=0.75)
    )
    metrics = FakeMetricsCalculator()
    h = _build_use_case(adapter=adapter, metrics_calculator=metrics)

    cmd = ImprovePromptCommand(
        idea="fix bug in parser",
        context="context text",
        mode="legacy",
        request_id="req-123",
    )
    result = await h.use_case.execute(cmd)

    assert isinstance(result, ImprovePromptResult)
    assert result.role == "Senior code reviewer"
    assert result.directive == "Review the provided changes"
    assert result.framework == "chain-of-thought"
    assert result.guardrails == [
        "Be concise",
        "Do not invent facts",
        "Ask for missing context",
    ]
    assert result.reasoning == "Because yes"
    assert result.confidence == pytest.approx(0.75)
    assert result.backend == "simple"
    assert result.provider == PROVIDER
    assert result.model == MODEL
    assert result.latency_ms >= 0
    assert result.prompt_id == generate_stable_prompt_id(
        "fix bug in parser", "context text", "legacy"
    )
    assert result.strategy == "simple"
    assert result.intent == "DEBUG"
    assert result.strategy_meta == {
        "complexity": "simple",
        "mode": "legacy",
        "strategy": "simple",
        "engine": "direct",
        "profile": PROFILE_ID,
        "instruction_version": INSTRUCTION_VERSION,
    }
    assert result.strategy_meta["instruction_version"] == "direct-v1"
    assert result.metrics_warning is None
    assert result.degradation_flags == {
        "metrics_failed": False,
        "knn_disabled": True,
        "complex_strategy_disabled": True,
        "persistence_failed": False,
    }
    assert len(metrics.calls) == 1
    assert metrics.calls[0]["original_idea"] == "fix bug in parser"
    assert metrics.calls[0]["context"] == "context text"
    assert metrics.calls[0]["backend"] == "simple"
    assert metrics.calls[0]["provider"] == PROVIDER
    assert metrics.calls[0]["model"] == MODEL


# ---------------------------------------------------------------------------
# Inference breaker classification & cancellation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inference_breaker_denial_raises_inference_circuit_open_error():
    admission = CircuitAdmission(
        allowed=False,
        state=CircuitState.OPEN,
        generation=4,
        retry_after_seconds=12.5,
    )
    breaker = FakeCircuitBreaker(admissions=[admission])
    h = _build_use_case(inference_breaker=breaker)

    with pytest.raises(InferenceCircuitOpenError) as exc_info:
        await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert exc_info.value.profile_id == PROFILE_ID
    assert exc_info.value.retry_after_seconds == 12.5
    assert exc_info.value.http_status == 503
    assert exc_info.value.error_code == "llm_unavailable"
    assert h.adapter.calls == []
    assert breaker.failure_calls == []
    assert breaker.success_calls == []
    assert breaker.release_calls == []
    assert h.persistence_breaker.acquire_calls == []


@pytest.mark.parametrize(
    "error_factory",
    [
        pytest.param(lambda: LLMUpstreamUnavailableError(), id="unavailable"),
        pytest.param(lambda: LLMUpstreamTimeoutError(), id="timeout"),
        pytest.param(lambda: LLMUpstreamFailureError(), id="failure"),
        pytest.param(lambda: LLMRateLimitError(), id="rate-limit"),
    ],
)
@pytest.mark.parametrize("is_probe", [False, True], ids=["closed", "probe"])
@pytest.mark.asyncio
async def test_inference_trip_errors_call_record_failure(error_factory, is_probe):
    error = error_factory()

    async def behavior(**kwargs):
        raise error

    adapter = FakeAdapter(behavior=behavior)
    admission = (
        _probe_admission(generation=3)
        if is_probe
        else _closed_admission(generation=3)
    )
    breaker = FakeCircuitBreaker(admissions=[admission])
    h = _build_use_case(adapter=adapter, inference_breaker=breaker)

    with pytest.raises(type(error)) as exc_info:
        await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert exc_info.value is error
    assert breaker.acquire_calls == [PROFILE_ID]
    assert breaker.failure_calls == [(PROFILE_ID, 3, is_probe)]
    assert breaker.success_calls == []
    assert breaker.release_calls == []
    assert h.persistence_breaker.acquire_calls == []
    assert h.repository.save_calls == 0


@pytest.mark.asyncio
async def test_inference_wait_for_timeout_trips_breaker_and_maps_exception():
    async def behavior(**kwargs):
        await asyncio.sleep(2.0)

    adapter = FakeAdapter(behavior=behavior)
    breaker = FakeCircuitBreaker(admissions=[_probe_admission(generation=3)])
    h = _build_use_case(
        adapter=adapter,
        inference_breaker=breaker,
        inference_timeout_seconds=0.05,
    )

    with pytest.raises(LLMUpstreamTimeoutError) as exc_info:
        await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert str(exc_info.value) == LLMUpstreamTimeoutError.public_detail
    assert exc_info.value.__cause__ is None
    assert breaker.failure_calls == [(PROFILE_ID, 3, True)]
    assert breaker.success_calls == []
    assert breaker.release_calls == []
    assert h.persistence_breaker.acquire_calls == []


@pytest.mark.parametrize(
    "error_factory",
    [
        pytest.param(lambda: LLMAuthenticationError(), id="auth"),
        pytest.param(lambda: LLMInsufficientBalanceError(), id="balance"),
        pytest.param(lambda: LLMIncompleteResponseError(), id="incomplete-adapter"),
        pytest.param(lambda: asyncio.CancelledError(), id="cancelled"),
        pytest.param(lambda: RuntimeError("unexpected"), id="unexpected-runtime"),
    ],
)
@pytest.mark.parametrize("is_probe", [False, True], ids=["closed", "probe"])
@pytest.mark.asyncio
async def test_inference_non_trip_errors_release_probe_without_record_failure(
    error_factory, is_probe
):
    error = error_factory()

    async def behavior(**kwargs):
        raise error

    adapter = FakeAdapter(behavior=behavior)
    admission = (
        _probe_admission(generation=4)
        if is_probe
        else _closed_admission(generation=4)
    )
    breaker = FakeCircuitBreaker(admissions=[admission])
    h = _build_use_case(adapter=adapter, inference_breaker=breaker)

    with pytest.raises(type(error)) as exc_info:
        await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert exc_info.value is error
    assert breaker.failure_calls == []
    assert breaker.success_calls == []
    assert breaker.release_calls == ([(PROFILE_ID, 4)] if is_probe else [])
    assert h.persistence_breaker.acquire_calls == []


@pytest.mark.asyncio
async def test_invalid_json_from_artifact_releases_probe_without_trip():
    adapter = FakeAdapter(raw_text="not valid json")
    breaker = FakeCircuitBreaker(admissions=[_probe_admission(generation=6)])
    h = _build_use_case(adapter=adapter, inference_breaker=breaker)

    with pytest.raises(LLMIncompleteResponseError):
        await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert breaker.failure_calls == []
    assert breaker.success_calls == []
    assert breaker.release_calls == [(PROFILE_ID, 6)]
    assert h.persistence_breaker.acquire_calls == []


@pytest.mark.asyncio
async def test_cancelled_error_during_acquisition_propagates_without_breaker_calls():
    async def behavior(key):
        raise asyncio.CancelledError()

    breaker = FakeCircuitBreaker(try_acquire_behavior=behavior)
    h = _build_use_case(inference_breaker=breaker)

    with pytest.raises(asyncio.CancelledError):
        await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert breaker.acquire_calls == [PROFILE_ID]
    assert breaker.failure_calls == []
    assert breaker.success_calls == []
    assert breaker.release_calls == []
    assert h.adapter.calls == []


@pytest.mark.asyncio
async def test_framework_fallback_logs_raw_value(caplog):
    adapter = FakeAdapter(
        raw_text=_json_response_text(framework="hyper-mystery-framework")
    )
    h = _build_use_case(adapter=adapter)

    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert result.framework == "decomposition"
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "event=framework_normalization_fallback" in message
        and "framework_raw='hyper-mystery-framework'" in message
        and "framework_normalized=decomposition" in message
        for message in messages
    )


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error_factory",
    [
        pytest.param(lambda: KeyError("missing"), id="key-error"),
        pytest.param(lambda: ZeroDivisionError("divide"), id="zero-division"),
    ],
)
@pytest.mark.asyncio
async def test_metrics_failures_are_non_fatal(error_factory):
    error = error_factory()

    def behavior(**kwargs):
        raise error

    metrics = FakeMetricsCalculator(behavior=behavior)
    h = _build_use_case(metrics_calculator=metrics)

    result = await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert result.metrics_warning is not None
    assert type(error).__name__ in result.metrics_warning
    assert result.degradation_flags["metrics_failed"] is True
    assert result.degradation_flags["persistence_failed"] is False
    assert h.inference_breaker.failure_calls == []
    assert h.inference_breaker.success_calls == [(PROFILE_ID, 1, False)]
    assert h.inference_breaker.release_calls == []
    assert h.repository.save_calls == 1


# ---------------------------------------------------------------------------
# Persistence success / skip / breaker denial / deadline / errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persistence_success_saves_history_and_records_success():
    adapter = FakeAdapter(
        _make_spec(profile_id="secondary", provider="openrouter", model="model-x")
    )
    p_breaker = FakeCircuitBreaker(admissions=[_closed_admission(generation=8)])
    repo = FakeRepository()
    getter = RepositoryGetter(repo)
    registry = FakeRegistry(
        default_profile_id="secondary",
        adapters={"secondary": adapter},
    )
    h = _build_use_case(
        registry=registry,
        adapter=adapter,
        persistence_breaker=p_breaker,
        getter=getter,
        repository=repo,
    )

    result = await h.use_case.execute(
        ImprovePromptCommand(
            idea="valid idea", context="ctx", request_id="req-1"
        )
    )

    assert result.degradation_flags["persistence_failed"] is False
    assert p_breaker.acquire_calls == [PERSISTENCE_BREAKER_KEY]
    assert p_breaker.success_calls == [(PERSISTENCE_BREAKER_KEY, 8, False)]
    assert p_breaker.failure_calls == []
    assert p_breaker.release_calls == []
    assert getter.calls == 1
    assert len(repo.saved) == 1

    history = repo.saved[0]
    assert history.original_idea == "valid idea"
    assert history.context == "ctx"
    assert history.improved_prompt == result.improved_prompt
    assert history.role == result.role
    assert history.directive == result.directive
    assert history.framework == result.framework
    assert history.guardrails == result.guardrails
    assert history.reasoning == result.reasoning
    assert history.confidence == result.confidence
    assert history.backend == "simple"
    assert history.model == "model-x"
    assert history.provider == "openrouter"
    assert history.latency_ms == result.latency_ms


@pytest.mark.asyncio
async def test_sqlite_disabled_skips_persistence_entirely():
    repo = FakeRepository()
    getter = RepositoryGetter(repo)
    h = _build_use_case(
        sqlite_enabled=False, repository=repo, getter=getter
    )

    result = await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert result.degradation_flags["persistence_failed"] is False
    assert getter.calls == 0
    assert repo.save_calls == 0
    assert h.persistence_breaker.acquire_calls == []
    assert h.persistence_breaker.failure_calls == []


@pytest.mark.asyncio
async def test_persistence_breaker_denial_skips_getter_and_save(caplog):
    denied = CircuitAdmission(
        allowed=False,
        state=CircuitState.OPEN,
        generation=9,
        retry_after_seconds=45.0,
    )
    p_breaker = FakeCircuitBreaker(admissions=[denied])
    repo = FakeRepository()
    getter = RepositoryGetter(repo)
    h = _build_use_case(
        persistence_breaker=p_breaker,
        repository=repo,
        getter=getter,
    )

    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(
            ImprovePromptCommand(idea="valid idea", request_id="req-open")
        )

    assert isinstance(result, ImprovePromptResult)
    assert result.improved_prompt
    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.acquire_calls == [PERSISTENCE_BREAKER_KEY]
    assert p_breaker.failure_calls == []
    assert p_breaker.success_calls == []
    assert p_breaker.release_calls == []
    assert getter.calls == 0
    assert repo.save_calls == 0
    assert h.inference_breaker.acquire_calls == [PROFILE_ID]
    assert h.inference_breaker.success_calls == [(PROFILE_ID, 1, False)]
    assert h.inference_breaker.failure_calls == []
    assert h.inference_breaker.release_calls == []
    assert any(
        "event=persistence_failed reason=circuit_breaker_open "
        "error_type=CircuitOpen request_id=req-open backend=simple "
        "mode=legacy latency_ms=" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_deadline_exceeded_before_admission_skips_breaker_and_persistence(
    caplog,
):
    repo = FakeRepository()
    getter = RepositoryGetter(repo)
    p_breaker = FakeCircuitBreaker()
    h = _build_use_case(
        total_timeout_seconds=0.01,
        persistence_breaker=p_breaker,
        repository=repo,
        getter=getter,
    )

    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(
            ImprovePromptCommand(idea="valid idea", request_id="req-deadline")
        )

    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.acquire_calls == []
    assert p_breaker.failure_calls == []
    assert p_breaker.release_calls == []
    assert getter.calls == 0
    assert repo.save_calls == 0
    assert any(
        "event=persistence_failed reason=deadline_exceeded "
        "error_type=DeadlineExceeded request_id=req-deadline backend=simple "
        "mode=legacy latency_ms=" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_deadline_crossed_during_history_construction_skips_try_acquire(
    monkeypatch, caplog
):
    clock = FakeClock(1000.0)
    monkeypatch.setattr(
        use_case_module, "time", SimpleNamespace(monotonic=clock.monotonic)
    )

    class AdvancingPromptHistory:
        def __init__(self, *args, **kwargs):
            clock.now += 20.0

    monkeypatch.setattr(use_case_module, "PromptHistory", AdvancingPromptHistory)

    p_breaker = FakeCircuitBreaker()
    repo = FakeRepository()
    getter = RepositoryGetter(repo)
    h = _build_use_case(
        total_timeout_seconds=10.0,
        persistence_breaker=p_breaker,
        repository=repo,
        getter=getter,
    )

    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(
            ImprovePromptCommand(
                idea="valid idea", request_id="req-history-deadline"
            )
        )

    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.acquire_calls == []
    assert p_breaker.failure_calls == []
    assert p_breaker.release_calls == []
    assert getter.calls == 0
    assert repo.save_calls == 0
    assert any(
        "event=persistence_failed reason=deadline_exceeded "
        "error_type=DeadlineExceeded request_id=req-history-deadline" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_cancellation_at_persistence_admission_boundary_releases_probe(
    monkeypatch,
):
    repo = FakeRepository()
    getter = RepositoryGetter(repo)
    p_breaker = FakeCircuitBreaker(admissions=[_probe_admission(generation=21)])
    h = _build_use_case(
        persistence_breaker=p_breaker,
        repository=repo,
        getter=getter,
    )

    real_create_task = asyncio.create_task
    created_tasks = []
    outer_ref = {}

    def tracking_create_task(coro, *args, **kwargs):
        task = real_create_task(coro, *args, **kwargs)
        created_tasks.append(task)

        def _cancel_outer(_done_task):
            outer = outer_ref.get("task")
            if outer is not None and not outer.done():
                outer.cancel()

        task.add_done_callback(_cancel_outer)
        return task

    monkeypatch.setattr(
        use_case_module.asyncio, "create_task", tracking_create_task
    )

    outer_task = real_create_task(
        h.use_case.execute(ImprovePromptCommand(idea="valid idea"))
    )
    outer_ref["task"] = outer_task

    with pytest.raises(asyncio.CancelledError):
        await outer_task

    assert len(created_tasks) == 1
    assert p_breaker.acquire_calls == [PERSISTENCE_BREAKER_KEY]
    assert p_breaker.release_calls == [(PERSISTENCE_BREAKER_KEY, 21)]
    assert p_breaker.failure_calls == []
    assert p_breaker.success_calls == []
    assert getter.calls == 0
    assert repo.save_calls == 0


@pytest.mark.asyncio
async def test_deadline_exceeded_after_admission_skips_getter_and_releases_probe(
    monkeypatch, caplog
):
    clock = FakeClock(1000.0)
    monkeypatch.setattr(
        use_case_module, "time", SimpleNamespace(monotonic=clock.monotonic)
    )

    async def acquire_behavior(key):
        clock.now += 200.0
        return _probe_admission(generation=11)

    p_breaker = FakeCircuitBreaker(try_acquire_behavior=acquire_behavior)
    repo = FakeRepository()
    getter = RepositoryGetter(repo)
    h = _build_use_case(
        total_timeout_seconds=10.0,
        persistence_breaker=p_breaker,
        repository=repo,
        getter=getter,
    )

    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.acquire_calls == [PERSISTENCE_BREAKER_KEY]
    assert p_breaker.failure_calls == []
    assert p_breaker.success_calls == []
    assert p_breaker.release_calls == [(PERSISTENCE_BREAKER_KEY, 11)]
    assert getter.calls == 0
    assert repo.save_calls == 0
    assert any(
        "reason=deadline_exceeded error_type=DeadlineExceeded" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_deadline_exceeded_after_repository_resolution_skips_save_and_releases_probe(
    monkeypatch, caplog
):
    clock = FakeClock(1000.0)
    monkeypatch.setattr(
        use_case_module, "time", SimpleNamespace(monotonic=clock.monotonic)
    )
    repo = FakeRepository()

    async def getter_behavior():
        clock.now += 20.0
        return repo

    getter = RepositoryGetter(behavior=getter_behavior)
    p_breaker = FakeCircuitBreaker(admissions=[_probe_admission(generation=12)])
    h = _build_use_case(
        total_timeout_seconds=10.0,
        persistence_breaker=p_breaker,
        getter=getter,
        repository=repo,
    )

    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert result.degradation_flags["persistence_failed"] is True
    assert getter.calls == 1
    assert repo.save_calls == 0
    assert p_breaker.acquire_calls == [PERSISTENCE_BREAKER_KEY]
    assert p_breaker.failure_calls == []
    assert p_breaker.success_calls == []
    assert p_breaker.release_calls == [(PERSISTENCE_BREAKER_KEY, 12)]
    assert any(
        "reason=deadline_exceeded error_type=DeadlineExceeded" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_persistence_try_acquire_timeout_while_admission_none_does_not_record_failure(
    caplog,
):
    async def slow_acquire(key):
        await asyncio.sleep(2.0)

    p_breaker = FakeCircuitBreaker(try_acquire_behavior=slow_acquire)
    repo = FakeRepository()
    getter = RepositoryGetter(repo)
    h = _build_use_case(
        persistence_breaker=p_breaker,
        repository=repo,
        getter=getter,
        persistence_timeout_seconds=0.05,
    )

    started = time.perf_counter()
    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(
            ImprovePromptCommand(idea="valid idea", request_id="req-acq-tmo")
        )
    elapsed = time.perf_counter() - started

    assert elapsed < 0.5
    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.acquire_calls == [PERSISTENCE_BREAKER_KEY]
    assert p_breaker.failure_calls == []
    assert p_breaker.success_calls == []
    assert p_breaker.release_calls == []
    assert getter.calls == 0
    assert repo.save_calls == 0
    assert h.inference_breaker.failure_calls == []
    assert any(
        "event=persistence_failed reason=deadline_exceeded "
        "error_type=TimeoutError request_id=req-acq-tmo" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_repo_none_marks_persistence_failed_and_records_failure(caplog):
    p_breaker = FakeCircuitBreaker(admissions=[_probe_admission(generation=13)])
    getter = RepositoryGetter(None)
    h = _build_use_case(persistence_breaker=p_breaker, getter=getter)

    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.failure_calls == [(PERSISTENCE_BREAKER_KEY, 13, True)]
    assert p_breaker.success_calls == []
    assert p_breaker.release_calls == []
    assert getter.calls == 1
    assert h.repository.save_calls == 0
    assert h.inference_breaker.failure_calls == []
    assert any(
        "reason=repository_unavailable error_type=NoneType" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_persistence_save_timeout_records_failure_and_degrades(caplog):
    async def slow_save(history):
        await asyncio.sleep(2.0)

    repo = FakeRepository(save_behavior=slow_save)
    p_breaker = FakeCircuitBreaker(admissions=[_probe_admission(generation=14)])
    h = _build_use_case(
        persistence_breaker=p_breaker,
        repository=repo,
        persistence_timeout_seconds=0.05,
    )

    started = time.perf_counter()
    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(
            ImprovePromptCommand(idea="valid idea", request_id="req-save-tmo")
        )
    elapsed = time.perf_counter() - started

    assert elapsed < 0.5
    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.failure_calls == [(PERSISTENCE_BREAKER_KEY, 14, True)]
    assert p_breaker.success_calls == []
    assert p_breaker.release_calls == []
    assert repo.save_calls == 1
    assert any(
        "event=persistence_failed reason=timeout error_type=TimeoutError "
        "request_id=req-save-tmo" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize(
    "error_factory",
    [
        pytest.param(lambda: ConnectionError("conn"), id="connection-error"),
        pytest.param(lambda: OSError("io"), id="os-error"),
        pytest.param(
            lambda: PersistenceOperationError("sqlite"),
            id="persistence-operation-error",
        ),
        pytest.param(lambda: ValueError("bad"), id="value-error"),
    ],
)
@pytest.mark.asyncio
async def test_persistence_driver_errors_record_failure_and_return_degraded_result(
    error_factory,
):
    error = error_factory()

    async def failing_save(history):
        raise error

    repo = FakeRepository(save_behavior=failing_save)
    p_breaker = FakeCircuitBreaker(admissions=[_probe_admission(generation=15)])
    h = _build_use_case(persistence_breaker=p_breaker, repository=repo)

    result = await h.use_case.execute(
        ImprovePromptCommand(idea="valid idea", request_id="req-driver")
    )

    assert isinstance(result, ImprovePromptResult)
    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.failure_calls == [(PERSISTENCE_BREAKER_KEY, 15, True)]
    assert p_breaker.success_calls == []
    assert p_breaker.release_calls == []
    assert repo.save_calls == 1
    assert h.inference_breaker.failure_calls == []
    assert h.inference_breaker.release_calls == []


@pytest.mark.asyncio
async def test_unexpected_getter_exception_records_failure_and_resolves_probe():
    async def failing_getter():
        raise RuntimeError("boom getter")

    getter = RepositoryGetter(behavior=failing_getter)
    p_breaker = FakeCircuitBreaker(admissions=[_probe_admission(generation=16)])
    repo = FakeRepository()
    h = _build_use_case(
        persistence_breaker=p_breaker,
        getter=getter,
        repository=repo,
    )

    result = await h.use_case.execute(ImprovePromptCommand(idea="valid idea"))

    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.failure_calls == [(PERSISTENCE_BREAKER_KEY, 16, True)]
    assert p_breaker.success_calls == []
    assert p_breaker.release_calls == []
    assert getter.calls == 1
    assert repo.save_calls == 0
    assert h.inference_breaker.failure_calls == []
    assert h.inference_breaker.release_calls == []


@pytest.mark.asyncio
async def test_persistence_timeout_cancellation_cleanup_is_bounded_and_degrades(
    monkeypatch, caplog
):
    repo = SQLitePromptRepository(
        Settings(SQLITE_DB_PATH=":memory:"),
        close_timeout_seconds=0.05,
    )
    close_started = False

    class SlowCloseConnection:
        def __init__(self):
            self.row_factory = None

        async def close(self):
            nonlocal close_started
            close_started = True
            await asyncio.sleep(2.0)

    fake_conn = SlowCloseConnection()
    stalled = asyncio.Event()

    async def fake_connect(db_path):
        return fake_conn

    async def stalled_configure(conn):
        await stalled.wait()

    monkeypatch.setattr(sqlite_repo_module.aiosqlite, "connect", fake_connect)
    monkeypatch.setattr(repo, "_configure_connection", stalled_configure)

    async def getter():
        return repo

    p_breaker = FakeCircuitBreaker(admissions=[_probe_admission(generation=17)])
    h = _build_use_case(
        persistence_breaker=p_breaker,
        getter=getter,
        persistence_timeout_seconds=0.05,
    )

    started = time.perf_counter()
    with caplog.at_level(logging.WARNING):
        result = await h.use_case.execute(
            ImprovePromptCommand(idea="valid idea", request_id="req-delayed")
        )
    elapsed = time.perf_counter() - started

    assert elapsed < 0.5
    assert close_started is True
    assert repo._connection is None
    assert isinstance(result, ImprovePromptResult)
    assert result.degradation_flags["persistence_failed"] is True
    assert p_breaker.failure_calls == [(PERSISTENCE_BREAKER_KEY, 17, True)]
    assert p_breaker.success_calls == []
    assert p_breaker.release_calls == []
    assert h.inference_breaker.acquire_calls == [PROFILE_ID]
    assert h.inference_breaker.success_calls == [(PROFILE_ID, 1, False)]
    assert h.inference_breaker.failure_calls == []
    assert h.inference_breaker.release_calls == []


# ---------------------------------------------------------------------------
# Prompt bundle injection
# ---------------------------------------------------------------------------


def test_build_user_prompt_with_injected_demos_matches_exact_bytes():
    demo_one = PromptDemo.from_dict(
        _demo_dict("demo-a", "simple", original_idea="idea one")
    )
    demo_two = PromptDemo.from_dict(
        _demo_dict(
            "demo-b",
            "moderate",
            original_idea="idea two",
            context="  ctx two  ",
        )
    )
    payload_one = json.dumps(
        demo_one.to_example_payload(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    payload_two = json.dumps(
        demo_two.to_example_payload(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    expected = (
        "Reference Examples (follow the exact JSON schema and field constraints):\n\n"
        "Example 1:\n"
        "Original Idea:\n"
        "idea one\n\n"
        "Expected JSON:\n"
        f"{payload_one}\n\n"
        "Example 2:\n"
        "Original Idea:\n"
        "idea two\n\n"
        "Additional Context:\n"
        "ctx two\n\n"
        "Expected JSON:\n"
        f"{payload_two}\n\n"
        "---\n\n"
        "Original Idea:\n"
        "current idea\n\n"
        "Respond with a single JSON object."
    )

    assert (
        build_user_prompt("current idea", "", demos=(demo_one, demo_two))
        == expected
    )


def test_build_user_prompt_demo_with_blank_context_omits_context_section():
    demo = PromptDemo.from_dict(
        _demo_dict("demo-a", "simple", original_idea="idea one", context="   ")
    )
    rendered = build_user_prompt("current", "", demos=(demo,))

    assert "Additional Context:" not in rendered
    payload = json.dumps(
        demo.to_example_payload(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert rendered.startswith(
        "Reference Examples (follow the exact JSON schema and field constraints):\n\n"
        "Example 1:\n"
        "Original Idea:\n"
        "idea one\n\n"
        "Expected JSON:\n"
        f"{payload}\n\n---\n\n"
    )


@pytest.mark.parametrize("context", ["", "context text"])
@pytest.mark.asyncio
async def test_use_case_without_bundle_is_byte_identical_and_omits_bundle_id(
    context,
):
    adapter = FakeAdapter()
    h = _build_use_case(adapter=adapter)

    result = await h.use_case.execute(
        ImprovePromptCommand(idea="raw idea", context=context)
    )

    if context:
        expected_prompt = (
            "Original Idea:\nraw idea\n\n"
            "Additional Context:\ncontext text\n\n"
            "Respond with a single JSON object."
        )
    else:
        expected_prompt = (
            "Original Idea:\nraw idea\n\n"
            "Respond with a single JSON object."
        )
    assert adapter.calls[0].user_prompt == expected_prompt
    assert adapter.calls[0].user_prompt == build_user_prompt("raw idea", context)
    assert "bundle_id" not in result.strategy_meta
    assert result.strategy_meta == {
        "complexity": "simple",
        "mode": "legacy",
        "strategy": "simple",
        "engine": "direct",
        "profile": PROFILE_ID,
        "instruction_version": INSTRUCTION_VERSION,
    }
    assert result.degradation_flags == {
        "metrics_failed": False,
        "knn_disabled": True,
        "complex_strategy_disabled": True,
        "persistence_failed": False,
    }


@pytest.mark.asyncio
async def test_use_case_with_bundle_injects_deterministic_demos_and_bundle_id():
    bundle = _make_bundle(bundle_id="bundle.simple")
    analyzer = StubComplexityAnalyzer(ComplexityLevel.SIMPLE)
    adapter = FakeAdapter()
    h = _build_use_case(
        adapter=adapter,
        complexity_analyzer=analyzer,
        prompt_bundle=bundle,
    )

    first = await h.use_case.execute(
        ImprovePromptCommand(idea="idea text", context="ctx")
    )
    second = await h.use_case.execute(
        ImprovePromptCommand(idea="idea text", context="ctx")
    )

    expected_demos = bundle.select_demos(ComplexityLevel.SIMPLE, max_demos=2)
    assert [demo.demo_id for demo in expected_demos] == ["simple-1", "simple-2"]
    expected_prompt = build_user_prompt(
        "idea text", "ctx", demos=expected_demos
    )
    assert adapter.calls[0].user_prompt == expected_prompt
    assert adapter.calls[1].user_prompt == expected_prompt
    assert adapter.calls[0].user_prompt == adapter.calls[1].user_prompt
    assert adapter.calls[0].user_prompt.startswith(
        "Reference Examples (follow the exact JSON schema and field constraints):\n\n"
    )
    assert "Improved prompt for simple-1." in adapter.calls[0].user_prompt
    assert "Improved prompt for simple-2." in adapter.calls[0].user_prompt
    assert "Improved prompt for moderate-1." not in adapter.calls[0].user_prompt
    assert first.strategy_meta["bundle_id"] == "bundle.simple"
    assert second.strategy_meta["bundle_id"] == "bundle.simple"
    assert first.strategy_meta["complexity"] == "simple"
    assert first.degradation_flags == {
        "metrics_failed": False,
        "knn_disabled": True,
        "complex_strategy_disabled": True,
        "persistence_failed": False,
    }


@pytest.mark.asyncio
async def test_use_case_complex_falls_back_to_moderate_demos():
    bundle = _make_bundle()
    analyzer = StubComplexityAnalyzer(ComplexityLevel.COMPLEX)
    adapter = FakeAdapter()
    h = _build_use_case(
        adapter=adapter,
        complexity_analyzer=analyzer,
        prompt_bundle=bundle,
    )

    result = await h.use_case.execute(ImprovePromptCommand(idea="complex idea"))

    selected = bundle.select_demos(ComplexityLevel.COMPLEX, max_demos=2)
    assert [demo.demo_id for demo in selected] == ["moderate-1", "moderate-2"]
    assert adapter.calls[0].user_prompt == build_user_prompt(
        "complex idea", "", demos=selected
    )
    prompt = adapter.calls[0].user_prompt
    assert "Improved prompt for moderate-1." in prompt
    assert "Improved prompt for moderate-2." in prompt
    assert "Improved prompt for simple-1." not in prompt
    assert result.strategy == "moderate"
    assert result.strategy_meta["complexity"] == "complex"
    assert result.strategy_meta["bundle_id"] == "bundle.v1"
    assert result.degradation_flags == {
        "metrics_failed": False,
        "knn_disabled": True,
        "complex_strategy_disabled": True,
        "persistence_failed": False,
    }


@pytest.mark.asyncio
async def test_use_case_max_bundle_demos_zero_uses_base_prompt_with_bundle_id():
    bundle = _make_bundle()
    adapter = FakeAdapter()
    h = _build_use_case(
        adapter=adapter,
        prompt_bundle=bundle,
        max_bundle_demos=0,
    )

    result = await h.use_case.execute(
        ImprovePromptCommand(idea="raw idea", context="ctx")
    )

    assert adapter.calls[0].user_prompt == build_user_prompt("raw idea", "ctx")
    assert adapter.calls[0].user_prompt == (
        "Original Idea:\nraw idea\n\n"
        "Additional Context:\nctx\n\n"
        "Respond with a single JSON object."
    )
    assert result.strategy_meta["bundle_id"] == "bundle.v1"
    assert result.degradation_flags == {
        "metrics_failed": False,
        "knn_disabled": True,
        "complex_strategy_disabled": True,
        "persistence_failed": False,
    }


@pytest.mark.asyncio
async def test_use_case_max_bundle_demos_limits_selection():
    bundle = _make_bundle()
    adapter = FakeAdapter()
    h = _build_use_case(
        adapter=adapter,
        prompt_bundle=bundle,
        max_bundle_demos=1,
    )

    await h.use_case.execute(ImprovePromptCommand(idea="raw idea"))

    prompt = adapter.calls[0].user_prompt
    assert "Improved prompt for simple-1." in prompt
    assert "Improved prompt for simple-2." not in prompt


def test_use_case_rejects_prompt_bundle_instruction_version_mismatch():
    bundle = _make_bundle(instruction_version="direct-v0")
    adapter = FakeAdapter()
    with pytest.raises(
        PromptBundleError, match="PromptBundle instruction_version mismatch"
    ):
        _build_use_case(adapter=adapter, prompt_bundle=bundle)


def test_use_case_rejects_invalid_prompt_bundle_type():
    with pytest.raises(PromptBundleError, match="prompt_bundle must be a PromptBundle"):
        _build_use_case(prompt_bundle=object())


@pytest.mark.parametrize("max_bundle_demos", [-1, 6, True, "2", 1.5])
def test_use_case_rejects_invalid_max_bundle_demos(max_bundle_demos):
    with pytest.raises(
        PromptBundleError, match="max_bundle_demos must be an integer between 0 and 5"
    ):
        _build_use_case(max_bundle_demos=max_bundle_demos)


def test_default_max_bundle_demos_constant_is_pinned():
    assert DEFAULT_MAX_BUNDLE_DEMOS == 2
