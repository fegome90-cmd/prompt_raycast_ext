"""Application use case for the direct LLM prompt-improvement engine.

Persistence cancellation / no-rollback caveat
---------------------------------------------
``aiosqlite`` executes SQLite calls on a worker thread. Cancelling an awaited
``repo.save()`` call (including when an upper-layer ``asyncio.wait_for``
timeout expires) cancels only the caller's awaitable future and does NOT
guarantee rollback of a queued or in-flight SQLite write in the worker thread.

Worker-thread teardown caveat
-----------------------------
``aiosqlite.Connection.close()`` awaits ``self.stop()`` inside its ``finally:``
block, so a C-level wedged SQLite worker thread cannot be preempted even by
``close_timeout_seconds``. Cancellable ``conn.close()`` cleanup is bounded by
``SQLitePromptRepository._get_connection()``; wedged OS threads remain bounded
client-side by the configured frontend fetch timeout.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from hemdov.application.prompt_instructions import (
    DEFAULT_MAX_BUNDLE_DEMOS,
    INSTRUCTION_VERSION,
    SYSTEM_PROMPT_MODERATE,
    SYSTEM_PROMPT_SIMPLE,
    build_user_prompt,
)
from hemdov.domain.entities.prompt_artifact import PromptArtifact
from hemdov.domain.entities.prompt_history import PromptHistory
from hemdov.domain.errors import PromptBundleError
from hemdov.domain.errors.llm_exceptions import (
    LLMAuthenticationError,
    LLMIncompleteResponseError,
    LLMInsufficientBalanceError,
    LLMRateLimitError,
    LLMUpstreamFailureError,
    LLMUpstreamTimeoutError,
    LLMUpstreamUnavailableError,
)
from hemdov.domain.errors.persistence_exceptions import PersistenceOperationError
from hemdov.domain.errors.profile_exceptions import (
    InferenceCircuitOpenError,
    ProfileUnavailableError,
    UnknownProfileError,
)
from hemdov.domain.ports.circuit_breaker_port import (
    CircuitAdmission,
    CircuitBreakerPort,
)
from hemdov.domain.ports.llm_registry_port import LLMRegistryPort
from hemdov.domain.ports.prompt_metrics_port import PromptMetricsCalculatorPort
from hemdov.domain.repositories.prompt_repository import PromptRepository
from hemdov.domain.services.complexity_analyzer import (
    ComplexityAnalyzer,
    ComplexityLevel,
)
from hemdov.domain.services.prompt_response_helpers import (
    classify_intent,
    generate_stable_prompt_id,
    truncate_improved_prompt,
)
from hemdov.domain.value_objects import PromptBundle

logger = logging.getLogger(__name__)

PERSISTENCE_BREAKER_KEY = "sqlite_prompt_history"
MIN_PERSISTENCE_BUDGET_SECONDS = 0.05


@dataclass(frozen=True)
class ImprovePromptCommand:
    """Input command for the direct prompt-improvement use case."""

    idea: str
    context: str = ""
    mode: str = "legacy"
    profile_id: str | None = None
    request_id: str | None = None


@dataclass(frozen=True)
class ImprovePromptResult:
    """Structured result mapped to API responses and prompt-history persistence."""

    improved_prompt: str
    role: str
    directive: str
    framework: str
    guardrails: list[str]
    reasoning: str | None
    confidence: float | None
    backend: str
    provider: str
    model: str
    latency_ms: int
    prompt_id: str
    strategy: str
    intent: str
    strategy_meta: dict[str, Any]
    metrics_warning: str | None
    degradation_flags: dict[str, bool]


class ImprovePromptUseCase:
    """Coordinate complexity selection, inference, parsing, metrics and persistence."""

    def __init__(
        self,
        registry: LLMRegistryPort,
        inference_breaker: CircuitBreakerPort,
        persistence_breaker: CircuitBreakerPort,
        prompt_repository_getter: Callable[[], Awaitable[PromptRepository | None]],
        complexity_analyzer: ComplexityAnalyzer | None = None,
        metrics_calculator: PromptMetricsCalculatorPort | None = None,
        total_timeout_seconds: float = 119.0,
        inference_timeout_seconds: float = 115.0,
        persistence_timeout_seconds: float = 2.0,
        sqlite_enabled: bool = True,
        prompt_bundle: PromptBundle | None = None,
        max_bundle_demos: int = DEFAULT_MAX_BUNDLE_DEMOS,
    ) -> None:
        if type(max_bundle_demos) is not int or not (0 <= max_bundle_demos <= 5):
            raise PromptBundleError(
                "max_bundle_demos must be an integer between 0 and 5"
            )
        if prompt_bundle is not None and not isinstance(prompt_bundle, PromptBundle):
            raise PromptBundleError("prompt_bundle must be a PromptBundle or None")
        if (
            prompt_bundle is not None
            and prompt_bundle.instruction_version != INSTRUCTION_VERSION
        ):
            raise PromptBundleError("PromptBundle instruction_version mismatch")

        self._registry = registry
        self._inference_breaker = inference_breaker
        self._persistence_breaker = persistence_breaker
        self._prompt_repository_getter = prompt_repository_getter
        self._complexity_analyzer = complexity_analyzer or ComplexityAnalyzer()
        self._metrics_calculator = metrics_calculator
        self._total_timeout_seconds = total_timeout_seconds
        self._inference_timeout_seconds = inference_timeout_seconds
        self._persistence_timeout_seconds = persistence_timeout_seconds
        self._sqlite_enabled = sqlite_enabled
        self._prompt_bundle = prompt_bundle
        self._max_bundle_demos = max_bundle_demos

    async def _acquire_persistence_admission(
        self, timeout: float
    ) -> CircuitAdmission:
        task = asyncio.create_task(
            self._persistence_breaker.try_acquire(PERSISTENCE_BREAKER_KEY)
        )
        try:
            done, _pending = await asyncio.wait({task}, timeout=timeout)
        except asyncio.CancelledError:
            if task.done() and not task.cancelled() and task.exception() is None:
                result = task.result()
                if result.allowed and result.is_probe:
                    await self._persistence_breaker.release_probe(
                        PERSISTENCE_BREAKER_KEY,
                        generation=result.generation,
                    )
            else:
                task.cancel()
                results = await asyncio.gather(task, return_exceptions=True)
                if (
                    results
                    and isinstance(results[0], CircuitAdmission)
                    and results[0].allowed
                    and results[0].is_probe
                ):
                    await self._persistence_breaker.release_probe(
                        PERSISTENCE_BREAKER_KEY,
                        generation=results[0].generation,
                    )
            raise

        if not done:
            task.cancel()
            results = await asyncio.gather(task, return_exceptions=True)
            if (
                results
                and isinstance(results[0], CircuitAdmission)
                and results[0].allowed
                and results[0].is_probe
            ):
                await self._persistence_breaker.release_probe(
                    PERSISTENCE_BREAKER_KEY,
                    generation=results[0].generation,
                )
            raise TimeoutError from None

        return task.result()

    async def execute(self, cmd: ImprovePromptCommand) -> ImprovePromptResult:
        """Run the direct engine pipeline for a single prompt-improvement request.

        Inference uses a bounded ``asyncio.wait_for`` call and a single-probe
        circuit breaker whose failure classification trips the breaker only for
        transport/upstream failures; auth, balance, incomplete-response,
        cancellation and unexpected exceptions release any active probe.

        Persistence is awaited with a cooperative deadline and bounded per-step
        timeouts. Cancelling an awaited SQLite save cannot roll back a queued or
        in-flight worker-thread write, and a wedged aiosqlite worker thread
        cannot be preempted by ``Connection.close()`` because its ``finally:``
        awaits ``self.stop()``.
        """
        deadline = time.monotonic() + self._total_timeout_seconds

        if not cmd.idea or not cmd.idea.strip():
            raise ValueError("idea cannot be empty or whitespace-only")

        if cmd.profile_id is not None and not self._registry.has_profile(
            cmd.profile_id
        ):
            raise UnknownProfileError(cmd.profile_id)

        resolved_profile_id = (
            cmd.profile_id
            if cmd.profile_id is not None
            else self._registry.default_profile_id
        )
        if resolved_profile_id is None:
            raise ProfileUnavailableError(None)

        adapter = self._registry.get_adapter(resolved_profile_id)
        if adapter is None:
            raise ProfileUnavailableError(resolved_profile_id)

        # Pre-admission complexity analysis & prompt construction: runs BEFORE
        # acquiring any inference breaker probe so analyzer failures can never
        # strand a half-open probe.
        complexity = self._complexity_analyzer.analyze(cmd.idea, cmd.context)
        if complexity is ComplexityLevel.SIMPLE:
            strategy = "simple"
            system_prompt = SYSTEM_PROMPT_SIMPLE
            max_length = 800
            add_suffix = True
        else:
            strategy = "moderate"
            system_prompt = SYSTEM_PROMPT_MODERATE
            max_length = 2000
            add_suffix = False

        demos = (
            self._prompt_bundle.select_demos(
                complexity, max_demos=self._max_bundle_demos
            )
            if self._prompt_bundle is not None
            else ()
        )
        user_prompt = build_user_prompt(cmd.idea, cmd.context, demos=demos)
        prompt_id = generate_stable_prompt_id(cmd.idea, cmd.context, cmd.mode)
        request_id = cmd.request_id or prompt_id

        model_spec = adapter.model_spec
        provider = model_spec.provider
        model = model_spec.model

        admission: CircuitAdmission | None = None
        probe_resolved = False
        try:
            admission = await self._inference_breaker.try_acquire(
                resolved_profile_id
            )
            if not admission.allowed:
                raise InferenceCircuitOpenError(
                    resolved_profile_id,
                    retry_after_seconds=admission.retry_after_seconds,
                )

            infer_start = time.monotonic()
            inference_timeout = min(
                self._inference_timeout_seconds,
                max(0.05, deadline - time.monotonic()),
            )
            try:
                llm_response = await asyncio.wait_for(
                    adapter.generate_structured(
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                    ),
                    timeout=inference_timeout,
                )
            except TimeoutError:
                if admission is not None and admission.allowed:
                    await self._inference_breaker.record_failure(
                        resolved_profile_id,
                        generation=admission.generation,
                        is_probe=admission.is_probe,
                    )
                    probe_resolved = True
                raise LLMUpstreamTimeoutError(
                    "LLM provider request timed out. Please try again."
                ) from None

            latency_ms = max(0, int((time.monotonic() - infer_start) * 1000))

            parsed = PromptArtifact.from_json_text(llm_response.raw_text)
            truncated_prompt = truncate_improved_prompt(
                parsed.artifact.improved_prompt,
                max_length,
                add_suffix=add_suffix,
            )
            artifact = parsed.artifact.with_improved_prompt(truncated_prompt)

            if parsed.framework_fallback_used:
                logger.warning(
                    "event=framework_normalization_fallback framework_raw=%r "
                    "framework_normalized=%s",
                    parsed.framework_raw,
                    parsed.artifact.framework,
                )

            await self._inference_breaker.record_success(
                resolved_profile_id,
                generation=admission.generation,
                is_probe=admission.is_probe,
            )
            probe_resolved = True
        except (
            LLMUpstreamUnavailableError,
            LLMUpstreamTimeoutError,
            LLMUpstreamFailureError,
            LLMRateLimitError,
        ):
            if (
                admission is not None
                and admission.allowed
                and not probe_resolved
            ):
                await self._inference_breaker.record_failure(
                    resolved_profile_id,
                    generation=admission.generation,
                    is_probe=admission.is_probe,
                )
                probe_resolved = True
            raise
        except (
            LLMAuthenticationError,
            LLMInsufficientBalanceError,
            LLMIncompleteResponseError,
            asyncio.CancelledError,
        ):
            raise
        finally:
            if (
                admission is not None
                and admission.allowed
                and admission.is_probe
                and not probe_resolved
            ):
                await self._inference_breaker.release_probe(
                    resolved_profile_id,
                    generation=admission.generation,
                )

        # Optional metrics (non-fatal)
        metrics_warning: str | None = None
        metrics_failed = False
        if self._metrics_calculator is not None:
            try:
                self._metrics_calculator.calculate_from_history(
                    original_idea=cmd.idea,
                    context=cmd.context,
                    improved_prompt=artifact.improved_prompt,
                    role=artifact.role,
                    directive=artifact.directive,
                    framework=artifact.framework,
                    guardrails=list(artifact.guardrails),
                    backend=strategy,
                    model=model,
                    provider=provider,
                    latency_ms=latency_ms,
                    confidence=artifact.confidence,
                )
            except (
                ValueError,
                TypeError,
                AttributeError,
                KeyError,
                ZeroDivisionError,
                RuntimeError,
            ) as e:
                metrics_failed = True
                metrics_warning = f"Metrics calculation failed: {type(e).__name__}"
                logger.warning(
                    "event=metrics_failed error_type=%s request_id=%s "
                    "backend=%s mode=%s latency_ms=%s",
                    type(e).__name__,
                    request_id,
                    strategy,
                    cmd.mode,
                    latency_ms,
                )

        # Bounded awaited persistence with cooperative deadline.
        persistence_failed = False
        if self._sqlite_enabled:
            remaining = deadline - time.monotonic()
            if remaining <= MIN_PERSISTENCE_BUDGET_SECONDS:
                persistence_failed = True
                logger.warning(
                    "event=persistence_failed reason=deadline_exceeded "
                    "error_type=DeadlineExceeded request_id=%s backend=%s "
                    "mode=%s latency_ms=%s",
                    request_id,
                    strategy,
                    cmd.mode,
                    latency_ms,
                )
            else:
                p_admission: CircuitAdmission | None = None
                p_probe_resolved = False
                try:
                    history = PromptHistory(
                        original_idea=cmd.idea,
                        context=cmd.context,
                        improved_prompt=artifact.improved_prompt,
                        role=artifact.role,
                        directive=artifact.directive,
                        framework=artifact.framework,
                        guardrails=list(artifact.guardrails),
                        backend=strategy,
                        model=model,
                        provider=provider,
                        reasoning=artifact.reasoning,
                        confidence=artifact.confidence,
                        latency_ms=latency_ms,
                    )

                    remaining = deadline - time.monotonic()
                    if remaining <= MIN_PERSISTENCE_BUDGET_SECONDS:
                        persistence_failed = True
                        logger.warning(
                            "event=persistence_failed reason=deadline_exceeded "
                            "error_type=DeadlineExceeded request_id=%s backend=%s "
                            "mode=%s latency_ms=%s",
                            request_id,
                            strategy,
                            cmd.mode,
                            latency_ms,
                        )
                    else:
                        p_admission = await self._acquire_persistence_admission(
                            timeout=min(
                                self._persistence_timeout_seconds, remaining
                            ),
                        )

                        if not p_admission.allowed:
                            persistence_failed = True
                            logger.warning(
                                "event=persistence_failed "
                                "reason=circuit_breaker_open "
                                "error_type=CircuitOpen request_id=%s "
                                "backend=%s mode=%s latency_ms=%s",
                                request_id,
                                strategy,
                                cmd.mode,
                                latency_ms,
                            )
                        else:
                            remaining = deadline - time.monotonic()
                            if remaining <= MIN_PERSISTENCE_BUDGET_SECONDS:
                                persistence_failed = True
                                logger.warning(
                                    "event=persistence_failed "
                                    "reason=deadline_exceeded "
                                    "error_type=DeadlineExceeded request_id=%s "
                                    "backend=%s mode=%s latency_ms=%s",
                                    request_id,
                                    strategy,
                                    cmd.mode,
                                    latency_ms,
                                )
                            else:
                                repo = await asyncio.wait_for(
                                    self._prompt_repository_getter(),
                                    timeout=min(
                                        self._persistence_timeout_seconds,
                                        remaining,
                                    ),
                                )
                                if repo is None:
                                    await self._persistence_breaker.record_failure(
                                        PERSISTENCE_BREAKER_KEY,
                                        generation=p_admission.generation,
                                        is_probe=p_admission.is_probe,
                                    )
                                    p_probe_resolved = True
                                    persistence_failed = True
                                    logger.warning(
                                        "event=persistence_failed "
                                        "reason=repository_unavailable "
                                        "error_type=NoneType request_id=%s "
                                        "backend=%s mode=%s latency_ms=%s",
                                        request_id,
                                        strategy,
                                        cmd.mode,
                                        latency_ms,
                                    )
                                else:
                                    remaining = deadline - time.monotonic()
                                    if (
                                        remaining
                                        <= MIN_PERSISTENCE_BUDGET_SECONDS
                                    ):
                                        persistence_failed = True
                                        logger.warning(
                                            "event=persistence_failed "
                                            "reason=deadline_exceeded "
                                            "error_type=DeadlineExceeded "
                                            "request_id=%s backend=%s mode=%s "
                                            "latency_ms=%s",
                                            request_id,
                                            strategy,
                                            cmd.mode,
                                            latency_ms,
                                        )
                                    else:
                                        await asyncio.wait_for(
                                            repo.save(history),
                                            timeout=min(
                                                self._persistence_timeout_seconds,
                                                remaining,
                                            ),
                                        )
                                        await self._persistence_breaker.record_success(
                                            PERSISTENCE_BREAKER_KEY,
                                            generation=p_admission.generation,
                                            is_probe=p_admission.is_probe,
                                        )
                                        p_probe_resolved = True
                except TimeoutError:
                    if p_admission is None:
                        persistence_failed = True
                        logger.warning(
                            "event=persistence_failed "
                            "reason=deadline_exceeded "
                            "error_type=TimeoutError request_id=%s "
                            "backend=%s mode=%s latency_ms=%s",
                            request_id,
                            strategy,
                            cmd.mode,
                            latency_ms,
                        )
                    elif p_admission.allowed:
                        await self._persistence_breaker.record_failure(
                            PERSISTENCE_BREAKER_KEY,
                            generation=p_admission.generation,
                            is_probe=p_admission.is_probe,
                        )
                        p_probe_resolved = True
                        persistence_failed = True
                        logger.warning(
                            "event=persistence_failed reason=timeout "
                            "error_type=TimeoutError request_id=%s "
                            "backend=%s mode=%s latency_ms=%s",
                            request_id,
                            strategy,
                            cmd.mode,
                            latency_ms,
                        )
                except (
                    ConnectionError,
                    OSError,
                    PersistenceOperationError,
                    ValueError,
                ) as e:
                    if p_admission is not None and p_admission.allowed:
                        await self._persistence_breaker.record_failure(
                            PERSISTENCE_BREAKER_KEY,
                            generation=p_admission.generation,
                            is_probe=p_admission.is_probe,
                        )
                        p_probe_resolved = True
                    persistence_failed = True
                    logger.warning(
                        "event=persistence_failed reason=driver_error "
                        "error_type=%s request_id=%s backend=%s mode=%s "
                        "latency_ms=%s",
                        type(e).__name__,
                        request_id,
                        strategy,
                        cmd.mode,
                        latency_ms,
                    )
                except Exception as e:
                    # Boundary-level catch for unexpected getter/save errors;
                    # never catches CancelledError/KeyboardInterrupt/SystemExit.
                    if p_admission is not None and p_admission.allowed:
                        await self._persistence_breaker.record_failure(
                            PERSISTENCE_BREAKER_KEY,
                            generation=p_admission.generation,
                            is_probe=p_admission.is_probe,
                        )
                        p_probe_resolved = True
                    persistence_failed = True
                    logger.warning(
                        "event=persistence_failed reason=driver_error "
                        "error_type=%s request_id=%s backend=%s mode=%s "
                        "latency_ms=%s",
                        type(e).__name__,
                        request_id,
                        strategy,
                        cmd.mode,
                        latency_ms,
                    )
                finally:
                    if (
                        p_admission is not None
                        and p_admission.allowed
                        and p_admission.is_probe
                        and not p_probe_resolved
                    ):
                        await self._persistence_breaker.release_probe(
                            PERSISTENCE_BREAKER_KEY,
                            generation=p_admission.generation,
                        )

        return ImprovePromptResult(
            improved_prompt=artifact.improved_prompt,
            role=artifact.role,
            directive=artifact.directive,
            framework=artifact.framework,
            guardrails=list(artifact.guardrails),
            reasoning=artifact.reasoning,
            confidence=artifact.confidence,
            backend=strategy,
            provider=provider,
            model=model,
            latency_ms=latency_ms,
            prompt_id=prompt_id,
            strategy=strategy,
            intent=classify_intent(cmd.idea, cmd.context),
            strategy_meta={
                "complexity": complexity.value,
                "mode": cmd.mode,
                "strategy": strategy,
                "engine": "direct",
                "profile": resolved_profile_id,
                "instruction_version": INSTRUCTION_VERSION,
                **(
                    {"bundle_id": self._prompt_bundle.bundle_id}
                    if self._prompt_bundle is not None
                    else {}
                ),
            },
            metrics_warning=metrics_warning,
            degradation_flags={
                "metrics_failed": metrics_failed,
                "knn_disabled": True,
                "complex_strategy_disabled": True,
                "persistence_failed": persistence_failed,
            },
        )
