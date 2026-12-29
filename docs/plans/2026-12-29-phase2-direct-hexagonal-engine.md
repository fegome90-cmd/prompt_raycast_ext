# Phase 2 Specification: Hexagonal `direct` LLM Engine Side-by-Side (v6)

- **Date:** 2026-12-29
- **Repository baseline:** `main @ 351ab7b4d22d817db035998dae08b94c73111538`
- **Certified v6 spec baseline:** Certified APPROVED by Codex Astra 6.3 High on `f5fc25690c787f42f56b308f26375f5b43668ed6` (SHA-256 `92363a4a63d0023e96370ee06c05db4d4f535511d8962757f553fe9a8afa07b3`); lockfile baseline rebased to `351ab7b4d22d817db035998dae08b94c73111538` (PR `#31`) per user approval.
- **Parent roadmap anchor:** [2026-12-29-hexagonal-llm-decoupling-and-legacy-hardening.md](file:///Users/felipe_gonzalez/Developer/raycast_ext/docs/plans/2026-12-29-hexagonal-llm-decoupling-and-legacy-hardening.md) (§2, §6 Phase 2 Anchor, §7.2)
- **Status:** Draft v6 — Remediated After Codex Astra 6.3 High v5 Audit (2 Final Minors: Configurable Frontend Fetch-Timeout Wording & Explicit Delayed-Cleanup Test Timeout); Pending Final Certification
- **Execution authorization scope:** **Phase 2 ONLY.** Default `EXECUTION_ENGINE` stays `"dspy"`. No `.env`, default provider, or live runtime routing change happens in Phase 2 (`AGENTS.md:41-45`). Phases 3 and 4 remain separate future plans.

---

## Terminology

| Term | Definition |
|---|---|
| `EXECUTION_ENGINE` | Server config setting (`"dspy"` or `"direct"`, default `"dspy"`) selecting which runtime handles `POST /api/v1/improve-prompt` when `mode == "legacy"`. Never affects `mode == "nlac"`. |
| `dspy` engine | Existing DSPy runtime (`StrategySelector` + `SimpleStrategy`/`ModerateStrategy` + global `dspy.settings.configure`). Kept intact as the default path during Phase 2. |
| `direct` engine | Phase 2 hexagonal runtime (`ImprovePromptUseCase` -> `LLMRegistryPort` -> `CircuitBreakerPort` -> `StructuredLLMPort` on raw `httpx.AsyncClient`). Uses no global mutable LM state and no DSPy runtime calls. |
| `profile` / `profile_id` | Named configuration entry selecting a provider, protocol, model, endpoint, credential env var, and transport/generation settings (`^[a-z0-9][a-z0-9_-]{0,63}$`). |
| `ModelSpec` | Immutable domain value object carrying non-secret model and generation parameters (`profile_id`, `provider`, `model`, `protocol`, `temperature`, `max_tokens`, `supports_json_mode`). |
| `ProviderProfileConfig` | Infrastructure configuration object combining `ModelSpec` with `base_url`, `api_key_env`, internal `api_key_env_fallbacks: tuple[str, ...]`, wrapped `SecretStr`, `available: bool`, `TransportPolicy`, `extra_body`, `proxy_url`, and computed `strict_deepseek_policy: bool`. |
| `PromptArtifact` | Immutable domain entity that owns structural output validation for the `direct` engine (`improved_prompt`, `role`, `directive`, canonical `framework`, trimmed non-empty `guardrails`, `reasoning: str \| None`, `confidence: float \| None` in `[0.0, 1.0]` when present). |
| `KeyedCircuitBreaker` | Infrastructure implementation of `CircuitBreakerPort` with per-key monotonic cooldowns and a single-probe half-open lock. Used in separate instances for per-profile inference and SQLite persistence. |
| `PersistenceOperationError` | Domain runtime exception (`hemdov/domain/errors/persistence_exceptions.py`) raised by repository adapters when SQLite or filesystem driver calls fail, keeping `hemdov/application/` free of `sqlite3`/`aiosqlite` imports. |

---

## 1. Problem Statement, Goals & Non-Goals

### Problem Statement

On `main @ f5fc256`, `mode: "legacy"` requests are coupled to both provider branching and the DSPy runtime:

1. `api/main.py:90-171` switches on `settings.LLM_PROVIDER` inside `lifespan` and writes a process-global `dspy.settings.configure(lm=lm, ...)` singleton.
2. Changing models or adding a second provider requires editing `.env` and restarting the process; there is no profile registry and no `GET /api/v1/capabilities` endpoint.
3. Non-DeepSeek providers on the `dspy` engine lack single-shot HTTP transport control (`max_retries=0`, `follow_redirects=False`, `trust_env=False`), and `asyncio.to_thread` cannot cancel an in-flight synchronous socket call on timeout.
4. Input and persistence boundaries have three verified gaps:
   - `ImprovePromptRequest.idea` (`api/prompt_improver_api.py:198`) enforces `min_length=5` without rejecting whitespace-only strings (`"     "` reaches inference and then trips the SQLite persistence breaker in `_save_history_async`).
   - `SQLitePromptRepository.save()` (`hemdov/infrastructure/persistence/sqlite_prompt_repository.py:83-124`) does not catch `aiosqlite.Error`/`sqlite3.Error`/`OSError`, and `_save_history_async` (`api/prompt_improver_api.py:849-874`) omits `sqlite3.Error`, leaving driver failures uncaught on fire-and-forget tasks.
   - `api/circuit_breaker.py:24-39` protects persistence only, resets state to closed after cooldown without a single-probe lock, and admits every concurrent caller on expiry.
5. `httpx` is used transitively (`uv.lock:939-940`, version `0.28.1`) but is not declared in `pyproject.toml:7-19` or `requirements.txt:1-13`.

### Goals

1. Add a complete hexagonal `direct` engine behind `EXECUTION_ENGINE=dspy|direct` (default `"dspy"`) with zero changes to `.env` or default production traffic.
2. Introduce domain ports (`StructuredLLMPort`, `LLMRegistryPort`, `CircuitBreakerPort`), domain objects (`ModelSpec`, `PromptArtifact`), pure domain helpers (`prompt_response_helpers.py`), and `hemdov/application/` (`ImprovePromptUseCase`, `ImprovePromptResult`, `prompt_instructions.py`) while keeping `hemdov/domain/` and `hemdov/application/` free of infrastructure/framework imports.
3. Ship `OpenAICompatibleAdapter` and `OllamaAdapter` on raw `httpx.AsyncClient` enforcing `TransportPolicy(max_retries=0, follow_redirects=False, trust_env=False)` and the exact 7-class `UpstreamLLMError` HTTP contract.
4. Preserve all Phase 1 and `282aa6a` security controls (`API_HOST="127.0.0.1"`, `ALLOW_NON_LOOPBACK_BIND=False`, `TrustedHostMiddleware`, `CORS allow_credentials=False`, `SecretStr`, `HEMDOV_DISABLE_DOTENV=1`, `api/launcher.py` bind validation and `--print-resolved-config` JSON shape).
5. Close all six Phase 2 prerequisites from the parent roadmap anchor:
   - DeepSeek transport parity vs JSON-mode `response_format` policy.
   - Whitespace-only `idea` rejection, SQLite driver exception translation, bounded awaited persistence (`direct` mode), and documented cancellation/no-rollback behavior.
   - Multi-profile readiness, separate inference and persistence single-probe breakers, deterministic `400`/`503` precedence, `/health` compatibility, and `GET /api/v1/capabilities`.
   - Direct `httpx>=0.27.0` declaration in `pyproject.toml` and `requirements.txt` with strict `uv lock --check`.
   - Verbatim built-in prompt instructions, `PromptArtifact` invariants, and `ImprovePromptResult` -> `ImprovePromptResponse` / `PromptHistory` parity mapping.
   - `LLM_BASE_URL` precedence via `settings.model_fields_set` and engine-specific startup validation.

### Non-Goals

- Switching `.env` or the default `EXECUTION_ENGINE` value from `"dspy"` to `"direct"` (Phase 3 after 40-case eval gate and explicit user approval).
- Exporting or loading offline DSPy `PromptBundle` few-shot demos (Phase 3).
- Building native `AnthropicAdapter` or `GeminiAdapter` transports (deferred until a configured native profile requires them; OpenAI-compatible gateways are supported via `LLM_PROFILES_PATH`).
- Modifying `dashboard/` runtime UI components to render `/api/v1/capabilities` or profile selectors (Phase 4; Phase 2 maintains full backward compatibility with the Phase 1D dashboard).
- Removing `dspy`, `eval/src/strategies/`, `DeepSeekAdapter`, or `LiteLLMDSPyAdapter` (Phase 4).
- Modifying `mode: "nlac"` pipeline logic or NLaC templates.

---

## 2. Target Hexagonal Architecture (Phase 2 Side-by-Side)

```text
POST /api/v1/improve-prompt ──► api/prompt_improver_api.py
  │  1. Pydantic field validation (idea non-blank, mode, optional profile)
  │  2. mode == "nlac" & profile != None ──► 400 (profile_not_allowed)
  │  3. mode == "nlac" ────────────────────► existing NLaC StrategySelector (unchanged)
  │  4. EXECUTION_ENGINE == "dspy" ────────► unknown profile -> 400; legacy guard -> 503;
  │                                          existing DSPy StrategySelector (unchanged)
  │  5. EXECUTION_ENGINE == "direct" ──────► ImprovePromptUseCase (hemdov/application/)
  │                                            ├─ LLMRegistryPort (profile lookup & availability)
  │                                            ├─ CircuitBreakerPort [inference, keyed by profile_id]
  │                                            ├─ ComplexityAnalyzer + prompt_instructions.py
  │                                            ├─ StructuredLLMPort (OpenAICompatibleAdapter | OllamaAdapter)
  │                                            ├─ PromptArtifact (structural JSON validation)
  │                                            ├─ PromptMetricsCalculator (non-fatal)
  │                                            └─ PromptRepository + CircuitBreakerPort [persistence]
  │                                               (bounded await, PERSISTENCE_TIMEOUT_SECONDS = 2.0)

GET /health ──────────────────► api/main.py (exact 7 keys preserved; default-profile readiness)
GET /api/v1/capabilities ─────► api/capabilities_api.py (engine, default vs any-profile, per-profile circuit_state)
```

### Layer & Purity Rules

1. **`hemdov/domain/`:** New files (`value_objects/model_spec.py`, `entities/prompt_artifact.py`, `ports/structured_llm_port.py`, `ports/llm_registry_port.py`, `ports/circuit_breaker_port.py`, `ports/prompt_metrics_port.py`, `services/prompt_response_helpers.py`, `errors/persistence_exceptions.py`, `errors/profile_exceptions.py`) import stdlib and `hemdov.domain.*` only. Zero new entries in `tests/test_domain_purity.py:EXEMPT_IMPORTS`.
2. **`hemdov/application/`:** New package (`improve_prompt_use_case.py`, `prompt_instructions.py`) is enforced by a **strict allowlist** AST purity test in `tests/test_domain_purity.py` with zero exemptions: permitted top-level roots are `(sys.stdlib_module_names - {"sqlite3", "os", "pathlib", "io"})` plus `hemdov.domain.*` and `hemdov.application.*`. Direct imports of `api`, `eval`, `hemdov.infrastructure`, `hemdov.interfaces`, `dspy`, `httpx`, `openai`, `anthropic`, `litellm`, `fastapi`, `aiosqlite`, `sqlite3`, `os`, `pathlib`, and `io` are all rejected. *Transitive-import honesty note:* `ImprovePromptUseCase` injects `PromptMetricsCalculatorPort` (never importing `hemdov.domain.metrics.evaluators` directly, which imports `hemdov.infrastructure.pricing`); the pre-existing transitive import of `dspy` and `catalog_repository` via `hemdov/domain/services/__init__.py:15` (`knn_provider.py`) remains deferred to Phase 4 per parent roadmap §6 Phase 4 prerequisite #1.
3. **`hemdov/infrastructure/llm/`:** Owns `transport.py` (shared single-shot `httpx.AsyncClient` transport and 7-class error mapper), `ProviderProfileConfig`, `profile_loader.py`, `ProviderRegistry`, `OpenAICompatibleAdapter`, `OllamaAdapter`, and `KeyedCircuitBreaker`.
4. **Validator ownership (three distinct boundaries, no fourth validator):**
   - `PromptArtifact` (`hemdov/domain/entities/prompt_artifact.py`) validates structural JSON output in `direct` mode and raises `LLMIncompleteResponseError` (`502 llm_incomplete_response`) on failure.
   - `api/quality_gates.py` (`evaluate_output`, `GateSeverity`) remains content-quality evaluation for `POST /api/v1/evaluate-quality` and offline eval; `/api/v1/improve-prompt` does not invoke it.
   - `hemdov/domain/services/prompt_validator.py` remains scoped to NLaC `PromptObject`.

---

## 3. Prerequisite Resolutions & Contracts

### 3.0 Normative Domain, Application & Adapter Contracts

All sub-phases implement these exact types, fields, and sync/async signatures (no implicit contract choices remain):

#### Exceptions
- **Existing (`hemdov/domain/errors/llm_exceptions.py:12-80`, unchanged):** `UpstreamLLMError(RuntimeError)` with class attributes `http_status: int`, `error_code: str`, `public_detail: str` and `__init__(self, message: str | None = None)` defaulting `message` to `public_detail`. Seven subclasses: `LLMAuthenticationError` (`502`, `llm_authentication_failed`), `LLMInsufficientBalanceError` (`502`, `llm_insufficient_balance`), `LLMRateLimitError` (`429`, `llm_rate_limited`), `LLMUpstreamUnavailableError` (`503`, `llm_unavailable`), `LLMUpstreamTimeoutError` (`504`, `llm_timeout`), `LLMUpstreamFailureError` (`502`, `llm_upstream_error`), `LLMIncompleteResponseError` (`502`, `llm_incomplete_response`).
- **New (`hemdov/domain/errors/persistence_exceptions.py`):** `class PersistenceOperationError(RuntimeError): pass`.
- **New (`hemdov/domain/errors/profile_exceptions.py`):**
  - `class ProfileConfigError(ValueError): pass`
  - `class UnknownProfileError(ValueError):` `__init__(self, profile_id: str)` storing `self.profile_id = profile_id`.
  - `class ProfileUnavailableError(RuntimeError):` `__init__(self, profile_id: str | None)` storing `self.profile_id = profile_id`.
  - `class InferenceCircuitOpenError(LLMUpstreamUnavailableError):` `__init__(self, profile_id: str, retry_after_seconds: float | None = None)` storing `self.profile_id` and `self.retry_after_seconds`; inherits `http_status = 503`, `error_code = "llm_unavailable"`, `public_detail = "LLM provider is temporarily unavailable. Please try again."`.

#### Domain Value Object & Ports
- **`hemdov/domain/value_objects/model_spec.py`:**
  ```python
  class ProviderProtocol(str, Enum):
      OPENAI_COMPATIBLE = "openai_compatible"
      OLLAMA = "ollama"

  @dataclass(frozen=True)
  class ModelSpec:
      profile_id: str            # ^[a-z0-9][a-z0-9_-]{0,63}$
      provider: str              # non-empty stripped lowercase
      model: str                 # non-empty stripped
      protocol: ProviderProtocol
      temperature: float = 0.0   # 0.0 <= temperature <= 2.0 (reject bool)
      max_tokens: int = 2000     # strict type(max_tokens) is int; 1 <= max_tokens <= 384000
      supports_json_mode: bool = True
  ```
- **`hemdov/domain/ports/structured_llm_port.py`:**
  ```python
  @dataclass(frozen=True)
  class LLMCallMetadata:
      provider: str
      model: str
      profile_id: str
      input_tokens: int | None = None
      output_tokens: int | None = None
      http_requests: int = 1

  @dataclass(frozen=True)
  class StructuredLLMResponse:
      raw_text: str
      metadata: LLMCallMetadata

  class StructuredLLMPort(Protocol):
      @property
      def model_spec(self) -> ModelSpec: ...
      async def generate_structured(
          self,
          *,
          system_prompt: str,
          user_prompt: str,
          max_tokens: int | None = None,
      ) -> StructuredLLMResponse: ...
      async def aclose(self) -> None: ...
  ```
- **`hemdov/domain/ports/llm_registry_port.py`:**
  ```python
  @dataclass(frozen=True)
  class ProfileSummary:
      profile_id: str
      provider: str
      model: str
      protocol: ProviderProtocol
      available: bool
      is_default: bool

  class LLMRegistryPort(Protocol):
      @property
      def default_profile_id(self) -> str | None: ...
      def has_profile(self, profile_id: str) -> bool: ...          # True for ALL configured profiles (incl. available=False)
      def get_default_summary(self) -> ProfileSummary | None: ...  # sync; includes metadata even when unavailable
      def get_adapter(self, profile_id: str) -> StructuredLLMPort | None: ...  # sync; KeyError if unknown, None if unavailable
      def list_profiles(self) -> tuple[ProfileSummary, ...]: ...   # sync; configured order, includes unavailable profiles
      def is_default_available(self) -> bool: ...                  # sync
      def is_any_available(self) -> bool: ...                      # sync
      async def aclose(self) -> None: ...
  ```
- **`hemdov/domain/ports/circuit_breaker_port.py`:**
  ```python
  class CircuitState(str, Enum):
      CLOSED = "closed"
      OPEN = "open"
      HALF_OPEN = "half_open"

  @dataclass(frozen=True)
  class CircuitAdmission:
      allowed: bool
      state: CircuitState
      is_probe: bool = False
      generation: int = 0
      retry_after_seconds: float | None = None

  class CircuitBreakerPort(Protocol):
      async def try_acquire(self, key: str) -> CircuitAdmission: ...
      async def record_success(self, key: str, *, generation: int, is_probe: bool = False) -> None: ...
      async def record_failure(self, key: str, *, generation: int, is_probe: bool = False) -> None: ...
      async def release_probe(self, key: str, *, generation: int) -> None: ...
      async def get_state(self, key: str) -> CircuitState: ...
  ```
- **`hemdov/domain/ports/prompt_metrics_port.py`:**
  ```python
  class PromptMetricsCalculatorPort(Protocol):
      def calculate_from_history(
          self,
          original_idea: str,
          context: str,
          improved_prompt: str,
          role: str,
          directive: str,
          framework: str,
          guardrails: list[str],
          backend: str,
          model: str,
          provider: str,
          latency_ms: int | None = None,
          confidence: float | None = None,
      ) -> Any: ...
  ```
  Structurally satisfied by existing `hemdov/domain/metrics/evaluators.py:536-551` (`PromptMetricsCalculator.calculate_from_history`).

#### Application DTO, Entrypoint & Existing Domain Contracts
- **`hemdov/application/improve_prompt_use_case.py`:**
  ```python
  @dataclass(frozen=True)
  class ImprovePromptCommand:
      idea: str
      context: str = ""
      mode: str = "legacy"
      profile_id: str | None = None
      request_id: str | None = None
  ```
  Entrypoint: `async def execute(self, cmd: ImprovePromptCommand) -> ImprovePromptResult`.
- **Existing domain contracts reused unchanged:**
  - `ComplexityAnalyzer` (`hemdov/domain/services/complexity_analyzer.py`): `analyze(original_idea: str, context: str) -> ComplexityLevel` (`SIMPLE`, `MODERATE`, `COMPLEX`).
  - `PromptRepository` (`hemdov/domain/repositories/prompt_repository.py`): `async def save(self, history: PromptHistory) -> int`.
  - `PromptHistory` (`hemdov/domain/entities/prompt_history.py:17-80`): required `(original_idea, context, improved_prompt, role, directive, framework, guardrails, backend, model, provider)` + optional `(reasoning=None, confidence=None, latency_ms=None, created_at=None)`.

#### Adapter Wire Contracts (`hemdov/infrastructure/llm/`)
- **Shared transport helper (`transport.py`):** exposes `build_httpx_client(policy, *, proxy_url: str | None = None, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient` where `transport` and `proxy_url` are **mutually exclusive** (because `httpx 0.28.1` gives explicit `proxy=` mounts precedence over injected `transport=` at `httpx/_client.py:1399-1425,1474-1481`):
  - When `transport is not None` (test seam): `httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=timeout, transport=transport)` (never pass `proxy=`).
  - When `transport is None` (production): `httpx.AsyncClient(follow_redirects=False, trust_env=False, proxy=proxy_url, timeout=timeout)`.
  Executes exactly one `await client.post(...)`, translates statuses/exceptions strictly per §3.1 (`from None`), and returns parsed JSON `dict` (non-JSON or non-`dict` HTTP `200` -> `LLMIncompleteResponseError`).
- **Shared `effective_max_tokens` selection & pre-HTTP validation (both adapters):**
  1. `effective_max_tokens = self._spec.max_tokens if max_tokens is None else max_tokens`.
  2. Require `type(effective_max_tokens) is int` (rejecting `bool`) else raise `ValueError("max_tokens must be an integer")` before any HTTP call.
  3. If `self._profile.strict_deepseek_policy`: require `1 <= effective_max_tokens <= 2000`, else raise `ValueError`.
  4. Otherwise: require `1 <= effective_max_tokens <= 384000`, else raise `ValueError`.
- **`OpenAICompatibleAdapter` (`openai_compatible_adapter.py`):**
  - URL: `f"{profile.base_url.rstrip('/')}/chat/completions"`.
  - Headers: `{"Content-Type": "application/json"}` plus `{"Authorization": f"Bearer {secret}"}` when `profile.api_key` is non-`None` (no `Authorization` header for keyless loopback profiles).
  - JSON body: `{"model": spec.model, "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}], "temperature": spec.temperature, "max_tokens": effective_max_tokens, "n": 1, "stream": False}`, adding `"response_format": {"type": "json_object"}` iff `spec.supports_json_mode` is True, `"thinking": {"type": "disabled"}` iff `profile.strict_deepseek_policy` is True, then `payload.update(profile.extra_body)`.
  - Response parsing: require `choices` to be a `list` of length `1`; `choices[0].get("finish_reason") == "stop"`; `choices[0]["message"]["content"]` to be a non-empty stripped `str`. Token extraction into `LLMCallMetadata`: `usage.prompt_tokens` -> `input_tokens`, `usage.completion_tokens` -> `output_tokens` (strict `int`, not `bool`, else `None`).
- **`OllamaAdapter` (`ollama_adapter.py`):**
  - URL: `f"{profile.base_url.rstrip('/')}/api/chat"`.
  - Headers: `{"Content-Type": "application/json"}` (Phase 2 `OllamaAdapter` never sends `Authorization`; authenticated Ollama proxies must use an `openai_compatible` profile).
  - JSON body: `{"model": spec.model, "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}], "stream": False, "options": {"temperature": spec.temperature, "num_predict": effective_max_tokens}}`, adding `"format": "json"` iff `spec.supports_json_mode` is True, then `payload.update(profile.extra_body)`.
  - Response parsing: require `done is True`, `done_reason in ("stop", None)`, and `message["content"]` to be a non-empty stripped `str`. Token extraction: `prompt_eval_count` -> `input_tokens`, `eval_count` -> `output_tokens` (strict `int`, not `bool`, else `None`).

---

### 3.1 Prerequisite #1 — DeepSeek Transport Parity vs JSON-Mode `response_format`

When `EXECUTION_ENGINE == "dspy"`, `hemdov/infrastructure/adapters/deepseek_adapter.py` and `tests/test_deepseek_strict_route.py` stay untouched (preserving DSPy `ChatAdapter` marker behavior and `assertNotIn("response_format", body)` at `tests/test_deepseek_strict_route.py:56`).

When `EXECUTION_ENGINE == "direct"`, `OpenAICompatibleAdapter` uses raw `httpx.AsyncClient` and applies `strict_deepseek_policy`, which is **computed strictly as `profile.provider == "deepseek"`** (it is NOT a user-configurable JSON key; `extra="forbid"` rejects it in profile JSON). Non-DeepSeek profiles always run with `strict_deepseek_policy = False`.

| Aspect | `dspy` Engine (`deepseek_adapter.py`) | `direct` Engine (`OpenAICompatibleAdapter`, `strict_deepseek_policy=True`) | Parity Classification |
|---|---|---|---|
| Canonical endpoint | `https://api.deepseek.com` (trailing `/` allowed) | Same; POST to `https://api.deepseek.com/chat/completions` | **Preserved** |
| Non-canonical URL/model error timing | Runtime `DeepSeekRouteConfigError` caught in `lifespan` (`lm=None`) | Startup `ProfileConfigError` (fail-closed before binding port) | **Intentional divergence** |
| Canonical model | `"deepseek-flash"` only | `"deepseek-flash"` only | **Preserved** |
| Dedicated key | `DEEPSEEK_API_KEY` only, non-empty, no whitespace, `"sk-"` prefix | Same (`api_key_env="DEEPSEEK_API_KEY"`, never falls back to `LLM_API_KEY`) | **Preserved** |
| Retries / redirects / proxy | `max_retries=0`, `follow_redirects=False`, `trust_env=False` | Same via `TransportPolicy` in `transport.py:build_httpx_client(...)` (mutually exclusive `proxy_url` vs injected `transport`) | **Preserved** |
| Timeouts | `connect=10.0`, `read=60.0`, `write=10.0`, `pool=5.0` | Same via `httpx.Timeout(60.0, connect=10.0, write=10.0, pool=5.0)` | **Preserved** |
| Generation bounds | `1 <= max_tokens <= 2000` (strict `int`, not `bool`), `n == 1` | Same; validated before any HTTP POST | **Preserved** |
| Thinking / tools | `thinking: {"type": "disabled"}`; no `tools` | Same; `"thinking"` and `"tools"` banned from user `extra_body` | **Preserved** |
| Reserved `extra_body` denylist | None previously | Rejects `{"model", "messages", "n", "max_tokens", "temperature", "stream", "tools", "tool_choice", "response_format"}` for all profiles, plus `"thinking"` when `strict_deepseek_policy=True`, plus `{"format", "options"}` when `protocol == "ollama"` | **Strengthened** |
| Single POST count | `len(calls) == 1` on success and all errors | `len(calls) == 1` on success and all errors | **Preserved** |
| Error mapping | 7 `UpstreamLLMError` classes (`from None`) | Exact same 7 `UpstreamLLMError` classes (`from None`) | **Preserved** |
| Wire `response_format` | Omitted (`ChatAdapter` markers) | Sends `"response_format": {"type": "json_object"}` (required `supports_json_mode=True` for DeepSeek) | **Superseded by `direct` JSON mode** |
| Response parsing | `[[ ## field ## ]]` DSPy markers | Strict `json.loads` -> `PromptArtifact` (in `ImprovePromptUseCase`) | **Superseded by `direct` JSON mode** |

#### Exact `httpx` Exception & HTTP Status Translation (`transport.py` + `PromptArtifact`)

| Trigger | Owner | Exception Class | HTTP Status | `error_code` | `public_detail` |
|---|---|---|---:|---|---|
| HTTP `401` | `transport.py` | `LLMAuthenticationError` | `502` | `llm_authentication_failed` | `"LLM provider authentication failed."` |
| HTTP `402` | `transport.py` | `LLMInsufficientBalanceError` | `502` | `llm_insufficient_balance` | `"LLM provider account has insufficient balance."` |
| HTTP `429` | `transport.py` | `LLMRateLimitError` | `429` | `llm_rate_limited` | `"LLM provider rate limit exceeded. Please try again later."` |
| HTTP `503`, `httpx.ConnectError`, `httpx.NetworkError` | `transport.py` | `LLMUpstreamUnavailableError` | `503` | `llm_unavailable` | `"LLM provider is temporarily unavailable. Please try again."` |
| `httpx.TimeoutException` | `transport.py` | `LLMUpstreamTimeoutError` | `504` | `llm_timeout` | `"LLM provider request timed out. Please try again."` |
| HTTP `3xx` redirect (`follow_redirects=False`), other non-`200` status, or other `httpx.HTTPError` | `transport.py` | `LLMUpstreamFailureError` | `502` | `llm_upstream_error` | `"LLM provider returned an error."` |
| Non-JSON HTTP `200` body, wrong choices count (`!= 1`), `finish_reason != "stop"`, Ollama `done != True` or `done_reason not in ("stop", None)`, empty/non-string content | Adapters | `LLMIncompleteResponseError` | `502` | `llm_incomplete_response` | `"LLM provider returned an incomplete response."` |
| Inner structured JSON / `PromptArtifact` schema defect | `ImprovePromptUseCase` (`PromptArtifact.from_json_text`) | `LLMIncompleteResponseError` | `502` | `llm_incomplete_response` | `"LLM provider returned an incomplete response."` |

Production calls pass `proxy=profile.proxy_url` (compatible with installed `httpx 0.28.1`, which removed `proxies=`); test calls pass `transport=...` without `proxy=` per §3.0. No broad `except Exception:` handlers exist in either adapter.

### 3.2 Prerequisite #2 — Input Validation, SQLite Exception Boundary & Cancellation Semantics

1. **Whitespace-only `idea` rejected before routing/inference:**
   - `ImprovePromptRequest` (`api/prompt_improver_api.py:197-211`) adds `@field_validator("idea")` rejecting `not v.strip()` with `ValueError("idea cannot be empty or whitespace-only")` (returning `v` unchanged when valid so non-blank formatting stays identical).
   - `ImprovePromptUseCase.execute()` also rejects `not cmd.idea.strip()` with `ValueError("idea cannot be empty or whitespace-only")` before profile lookup, breaker checks, or inference so direct programmatic callers cannot reach `PromptHistory` with a blank `original_idea`.
   - `{"idea": "     ", "context": ""}` returns HTTP `400` (`Validation error in 'body.idea': Value error, idea cannot be empty or whitespace-only`) before readiness checks, inference, or persistence.
2. **SQLite driver exception boundary:**
   - Add `PersistenceOperationError(RuntimeError)` in `hemdov/domain/errors/persistence_exceptions.py` (re-exported in `hemdov/domain/errors/__init__.py`).
   - In `hemdov/infrastructure/persistence/sqlite_prompt_repository.py`:
     - Add keyword-only `close_timeout_seconds: float = 0.25` (validated `> 0.0`) to `SQLitePromptRepository.__init__(self, settings: Settings, *, close_timeout_seconds: float = 0.25)` so existing `SQLitePromptRepository(settings)` callers stay unchanged.
     - `_get_connection()` creates `conn = await aiosqlite.connect(self.db_path); self._connection = conn`, then wraps `row_factory` assignment and `_configure_connection(conn)` with `except BaseException:` cleanup that clears `self._connection = None` first, bounds cleanup via `await asyncio.wait_for(conn.close(), timeout=self._close_timeout_seconds)` (catching `(asyncio.TimeoutError, aiosqlite.Error, OSError, RuntimeError)` with a warning log), and **re-raises the original exception untouched** (preserving `tests/test_sqlite_prompt_repository.py:539-561`, `tests/test_sqlite_repository_exception_handling.py:22-41`, and the existing `(aiosqlite.Error, ConnectionError, TimeoutError)` fallback handlers in `get_cached_prompt` -> `None`, `delete_cached_prompt` -> `False`, `get_cache_stats` -> `{}`, and `clear_cache` -> `0`).
     - Only `save()` wraps `_get_connection()`, `conn.execute(...)`, and `conn.commit()` in `except (aiosqlite.Error, OSError) as e:` and raises `PersistenceOperationError(f"SQLite save failed: {type(e).__name__}") from e` (remembering `aiosqlite.Error is sqlite3.Error`).
   - In `api/prompt_improver_api.py:_save_history_async` (`dspy` engine): keep non-blocking `asyncio.create_task` (preserving `tests/test_api_integration.py::TestNonBlockingSave`), and expand the I/O catch at `:849` to `(ConnectionError, OSError, TimeoutError, sqlite3.Error, PersistenceOperationError)` so SQLite lock/IO errors trip the persistence breaker cleanly instead of escaping onto unreferenced tasks.
3. **Bounded awaited persistence (`direct` engine), dedicated async resolver, cooperative deadline & cancellation caveat:**
   - Add a dedicated **`async def resolve_direct_prompt_repository(settings: Settings) -> PromptRepository | None`** helper in `api/prompt_improver_api.py` that checks ONLY `settings.SQLITE_ENABLED` and `container.get(PromptRepository)` (lazily registering `SQLitePromptRepository(settings)` + async cleanup hook when missing). It NEVER calls legacy `get_repository()` or `_circuit_breaker.should_attempt()`, eliminating double-breaker coupling.
   - `ImprovePromptUseCase.execute()` establishes a **cooperative execution deadline** `deadline = time.monotonic() + self._total_timeout_seconds` (`total_timeout_seconds=119.0`, reserving a `1.0s` margin inside the **default configured `120.0s` frontend fetch timeout** at `dashboard/src/core/config/defaults.ts:58-80`, overridable via client config / Raycast preferences at `dspyPromptImprover.ts:253-265,403-413` and `promptify-quick.tsx:379,441`, where `fetchWrapper.ts:31-53` clears its timer once `fetch()` resolves before `response.json()` so it bounds fetch header arrival rather than response-body consumption; `inference_timeout_seconds=115.0`, `persistence_timeout_seconds=2.0`) — not a hard wall-clock kill switch. Three residual overrun sources outside `asyncio.wait_for` are explicitly accepted: (a) synchronous CPU/serialization overhead (e.g., metrics calculation or Pydantic JSON encoding); (b) bounded asynchronous cancellation cleanup (`SQLitePromptRepository._get_connection()` caps cancellable `conn.close()` to `close_timeout_seconds=0.25s`, fitting inside the `1.0s` margin); and (c) uncancellable `aiosqlite` worker-thread teardown (because `aiosqlite.Connection.close()` awaits `self.stop()` inside its `finally:` block, a C-level wedged SQLite thread cannot be preempted and may overrun `close_timeout_seconds`; client-side `AbortController` enforcement uses the frontend's configured fetch timeout — `120.0s` default — rather than an unconditional hard `120.0s` end-to-end deadline). Inference uses `timeout=min(self._inference_timeout_seconds, max(0.05, deadline - time.monotonic()))` (normal stalled sockets still hit the `60.0`s `httpx` read timeout first).
   - Output invariants are enforced by `PromptArtifact` (`non-blank improved_prompt`, `role`, `directive`, canonical `FrameworkType`, non-empty trimmed `guardrails`, `confidence in [0.0, 1.0]` when present), while `non-blank original_idea` is enforced by `ImprovePromptRequest` and `ImprovePromptUseCase.execute()`, and `latency_ms >= 0` by `max(0, ...)`. Therefore validation errors cannot trip the persistence breaker in `direct` mode.
   - If `self._sqlite_enabled` is `False`, persistence is skipped and `persistence_failed` stays `False`. When `self._sqlite_enabled` is `True`, **`remaining = deadline - time.monotonic()` is recomputed before each awaited persistence operation** (never reused across awaits):
     - Before admission: if `remaining <= 0.05`, skip persistence, set `persistence_failed=True`, log `event=persistence_failed reason=deadline_exceeded error_type=DeadlineExceeded request_id=<id> backend=<strategy> mode=legacy latency_ms=<ms>`, and do NOT acquire or trip the persistence breaker.
     - Otherwise initialize `p_admission: CircuitAdmission | None = None` and `p_probe_resolved = False` **before** `try:` so cancellation or timeout during `try_acquire()` cannot raise `UnboundLocalError` in `finally:` or call `record_failure` with `None`:
       - Bound admission: `p_admission = await asyncio.wait_for(self._persistence_breaker.try_acquire("sqlite_prompt_history"), timeout=min(self._persistence_timeout_seconds, remaining))`.
       - If `not p_admission.allowed`: set `persistence_failed=True`, log `event=persistence_failed reason=circuit_breaker_open error_type=CircuitOpen request_id=<id> backend=<strategy> mode=legacy latency_ms=<ms>`, and **terminate persistence immediately (skip all subsequent persistence steps; do NOT call `prompt_repository_getter()` or `repo.save()`)**.
       - `else:` (executed only when `p_admission.allowed` is `True`):
         - Recompute `remaining = deadline - time.monotonic()`. If `remaining <= 0.05`: skip repository resolution and save, set `persistence_failed=True`, log `event=persistence_failed reason=deadline_exceeded error_type=DeadlineExceeded request_id=<id> backend=<strategy> mode=legacy latency_ms=<ms>`, and do NOT call `record_failure` (letting `finally:` release any active probe without tripping the breaker).
         - Bound repository resolution: `repo = await asyncio.wait_for(self._prompt_repository_getter(), timeout=min(self._persistence_timeout_seconds, remaining))`. If `repo is None`: record persistence failure (`generation=p_admission.generation, is_probe=p_admission.is_probe`), mark `p_probe_resolved=True`, set `persistence_failed=True`, log `event=persistence_failed reason=repository_unavailable error_type=NoneType request_id=<id> backend=<strategy> mode=legacy latency_ms=<ms>`, and do NOT call `repo.save()`.
         - Recompute `remaining = deadline - time.monotonic()`. If `remaining <= 0.05`: skip `repo.save()`, set `persistence_failed=True`, log `event=persistence_failed reason=deadline_exceeded error_type=DeadlineExceeded request_id=<id> backend=<strategy> mode=legacy latency_ms=<ms>`, and do NOT call `record_failure` (letting `finally:` release any active probe without tripping the breaker).
         - Bound save: `await asyncio.wait_for(repo.save(history), timeout=min(self._persistence_timeout_seconds, remaining))`. On success: call `record_success(..., generation=p_admission.generation, is_probe=p_admission.is_probe)`, mark `p_probe_resolved=True`.
       - On `asyncio.TimeoutError`: if `p_admission is None`, set `persistence_failed=True` and log `event=persistence_failed reason=deadline_exceeded error_type=TimeoutError request_id=<id> backend=<strategy> mode=legacy latency_ms=<ms>` without calling `record_failure`; if `p_admission is not None and p_admission.allowed`, call `record_failure(..., generation=p_admission.generation, is_probe=p_admission.is_probe)`, mark `p_probe_resolved=True`, set `persistence_failed=True`, and log `event=persistence_failed reason=timeout error_type=TimeoutError request_id=<id> backend=<strategy> mode=legacy latency_ms=<ms>`.
       - On `(ConnectionError, OSError, PersistenceOperationError, ValueError)` or unexpected getter/save `Exception` (never catching `CancelledError`/`KeyboardInterrupt`/`SystemExit`): if `p_admission is not None and p_admission.allowed`, call `record_failure(..., generation=p_admission.generation, is_probe=p_admission.is_probe)`, mark `p_probe_resolved=True`; set `persistence_failed=True`, log `event=persistence_failed reason=driver_error error_type=<type> request_id=<id> backend=<strategy> mode=legacy latency_ms=<ms>`, and keep returning HTTP `200`.
       - In `finally`: `if p_admission is not None and p_admission.allowed and p_admission.is_probe and not p_probe_resolved: await self._persistence_breaker.release_probe("sqlite_prompt_history", generation=p_admission.generation)`. The inference breaker is NEVER touched by persistence failures.
   - **Documented cancellation/no-rollback & worker-thread teardown limitation:** `aiosqlite` executes SQLite calls on a worker thread. Cancelling an awaited `repo.save()` call (including on `asyncio.wait_for` timeout) cancels only the caller's awaitable future and does NOT guarantee rollback of a queued or in-flight SQLite write in the worker thread; identically, `aiosqlite.Connection.close()` awaits `self.stop()` inside its `finally:` block, so a C-level wedged SQLite worker thread cannot be preempted even by `close_timeout_seconds=0.25s`. Both limitations are explicitly documented in `SQLitePromptRepository.save()` and `ImprovePromptUseCase`.

### 3.3 Prerequisite #3 — Multi-Profile Readiness, Split Single-Probe Breakers, Error Precedence & Frontend Compatibility

#### Request Validation & Routing Precedence (`POST /api/v1/improve-prompt`)

Add optional `profile: str | None = Field(default=None, max_length=64)` to `ImprovePromptRequest` with a `@field_validator("profile")` that rejects non-None blank/whitespace-only strings (`not v.strip()` -> `ValueError("profile cannot be empty or whitespace-only")`) and strips surrounding whitespace.

Exact precedence order (identical across `"dspy"` and `"direct"` engines):

| Order | Condition | HTTP Status | Exact JSON Body | Headers |
|---:|---|---:|---|---|
| 1 | Pydantic field validation fails (`idea`, `context`, `mode`, `profile`) | `400` | `{"detail": "Validation error in 'body.<field>': ..."}` (via existing `validation_error_handler`) | — |
| 2 | `req.mode == "nlac"` and `req.profile is not None` | `400` | `{"detail": "Validation error in 'body.profile': profile is not allowed with mode 'nlac'", "error_code": "profile_not_allowed"}` | — |
| 3 | `req.mode == "nlac"` and `req.profile is None` | `200` | Existing NLaC response (ignores all profiles, `legacy_available`, and inference breakers) | — |
| 4 | `req.mode == "legacy"` and `req.profile is not None` and profile ID is unknown (in `dspy` mode: `req.profile != "default"`; in `direct` mode: `registry is not None and not registry.has_profile(req.profile)`) | `400` | `{"detail": "Validation error in 'body.profile': unknown profile", "error_code": "unknown_profile"}` | — |
| 5 | `req.mode == "legacy"` and resolved profile (explicit or default) is unavailable (`legacy_available is not True` in `dspy` mode; `registry is None` or `registry.get_adapter(profile_id) is None` in `direct` mode) | `503` | `{"detail": "Legacy model configuration unavailable. Local NLaC remains available."}` | — |
| 6 | `req.mode == "legacy"` (`direct` mode) and per-profile inference breaker is `OPEN` or `HALF_OPEN` with probe already in flight (probe contention) | `503` | `{"detail": "LLM provider is temporarily unavailable. Please try again.", "error_code": "llm_unavailable"}` | `Retry-After: <ceil seconds, min 1>` |

*Why step 4 precedes step 5:* An invalid `profile` ID returns `400` even when every configured profile is unavailable (assuming a loaded registry), preventing typos from masquerading as a `503` outage. When `direct` mode is invoked without `lifespan` (`registry is None`), **both** omitted and explicit `profile` requests fail closed at step 5 with HTTP `503`.

#### Split Single-Probe Circuit Breakers (`KeyedCircuitBreaker`)

`hemdov/infrastructure/llm/circuit_breaker.py` implements `CircuitBreakerPort` using `asyncio.Lock` and an injectable monotonic clock (`clock: Callable[[], float] = time.monotonic`). Two separate instances are wired in `direct` mode:
- `inference_breaker = KeyedCircuitBreaker(max_failures=settings.INFERENCE_BREAKER_MAX_FAILURES, cooldown_seconds=settings.INFERENCE_BREAKER_COOLDOWN_SECONDS)` — keyed by `profile_id` (default `5` failures, `60.0`s cooldown).
- `persistence_breaker = KeyedCircuitBreaker(max_failures=5, cooldown_seconds=300.0)` — keyed by `"sqlite_prompt_history"`.

Each key entry tracks `(state: CircuitState, failure_count: int, opened_until: float | None, probe_in_flight: bool, generation: int)`. Exact state transitions:
- **`CLOSED`**: `try_acquire` returns `CircuitAdmission(allowed=True, state=CLOSED, is_probe=False, generation=entry.generation)`. `record_failure` (only when `entry.state is CLOSED` and `generation == entry.generation`) increments `failure_count`; at `>= max_failures`, increments `entry.generation`, transitions to `OPEN`, and sets `opened_until = clock() + cooldown_seconds`. `record_success` (only when `entry.state is CLOSED` and `generation == entry.generation`) resets `failure_count = 0`.
- **`OPEN`**: while `clock() < opened_until`, `try_acquire` returns `CircuitAdmission(allowed=False, state=OPEN, generation=entry.generation, retry_after_seconds=max(0.0, opened_until - now))`. When `clock() >= opened_until`, increments `entry.generation`, transitions to `HALF_OPEN`, sets `probe_in_flight = True`, and returns `CircuitAdmission(allowed=True, state=HALF_OPEN, is_probe=True, generation=entry.generation)` to that single caller.
- **`HALF_OPEN`**:
  - While `probe_in_flight is True`, every other concurrent caller receives `CircuitAdmission(allowed=False, state=HALF_OPEN, generation=entry.generation, retry_after_seconds=1.0)` (same HTTP `503` `llm_unavailable` denial, zero concurrent probes).
  - When `probe_in_flight is False` (e.g., after a prior probe called `release_probe`), the next `try_acquire` atomically increments `entry.generation`, sets `probe_in_flight = True`, and returns `CircuitAdmission(allowed=True, state=HALF_OPEN, is_probe=True, generation=entry.generation)`.
  - `record_success(key, generation=g, is_probe=True)`: if `entry.state is HALF_OPEN and entry.probe_in_flight and g == entry.generation`, clears `probe_in_flight = False`, `failure_count = 0`, `opened_until = None`, increments `entry.generation`, transitions -> `CLOSED`. Otherwise ignored (no-op).
  - `record_failure(key, generation=g, is_probe=True)`: if `entry.state is HALF_OPEN and entry.probe_in_flight and g == entry.generation`, clears `probe_in_flight = False`, sets `failure_count = max_failures`, `opened_until = clock() + cooldown_seconds`, increments `entry.generation`, transitions -> `OPEN` immediately. Otherwise ignored (no-op).
  - `release_probe(key, generation=g)`: if `entry.state is HALF_OPEN and entry.probe_in_flight and g == entry.generation`, sets `probe_in_flight = False` while staying `HALF_OPEN` (allowing the next caller to become the single probe). Otherwise ignored (no-op).
- **Stale non-probe rule:** Any `record_success`/`record_failure` with `is_probe=False` whose `generation != entry.generation` or arriving while `entry.state in (OPEN, HALF_OPEN)` is strictly ignored, so pre-open in-flight requests can never corrupt `OPEN` or `HALF_OPEN` state.

**Exact inference-breaker failure classification:**
- **Trips / reopens breaker (`record_failure`):** `LLMUpstreamUnavailableError`, `LLMUpstreamTimeoutError`, `asyncio.TimeoutError` (re-raised as `LLMUpstreamTimeoutError`), `LLMUpstreamFailureError`, `LLMRateLimitError`.
- **Does NOT trip breaker (calls `release_probe` if `is_probe`, then re-raises):** `LLMAuthenticationError`, `LLMInsufficientBalanceError`, `LLMIncompleteResponseError`, `asyncio.CancelledError`, and any unexpected adapter exception.
- **Never touches inference breaker:** metrics failures, persistence timeouts/failures, persistence breaker denials, and request validation errors.

#### `/health` vs `/api/v1/capabilities` & Frontend Compatibility

- **`GET /health` (normal response keeps exact 7 keys; `?simulate=degraded` keeps its existing 8th key `degradation_flags`):**
  - Preserves exact dict equality pinned by `tests/test_legacy_readiness_guard.py:104-115` and `dashboard/src/core/llm/dspyPromptImprover.ts:183-191`.
  - Keys: `status` (`"healthy"` normally; never flipped to `"degraded"` by profile unavailability or inference breaker open), `provider` / `model` (in `dspy` mode: verbatim `settings.LLM_PROVIDER` / `settings.LLM_MODEL`; in `direct` mode: `registry.get_default_summary()` fields even when that default profile is unavailable, else `settings.LLM_PROVIDER` / `settings.LLM_MODEL`), `dspy_configured` (alias equal to `legacy_available`), `legacy_available` (**default-profile static config readiness ONLY**, NEVER overloaded with "any profile available" and NEVER flipped to `False` on transient breaker open), `nlac_available` (`True`), `provider_auth_status` (`"not_verified"`).
- **`GET /api/v1/capabilities` (new, additive, non-secret):**
  ```json
  {
    "engine": "direct",
    "default_profile": "deepseek-flash",
    "default_profile_available": true,
    "any_profile_available": true,
    "modes": {
      "legacy": {"available": true},
      "nlac": {"available": true}
    },
    "profiles": [
      {
        "id": "deepseek-flash",
        "provider": "deepseek",
        "model": "deepseek-flash",
        "protocol": "openai_compatible",
        "available": true,
        "is_default": true,
        "circuit_state": "closed"
      }
    ],
    "provider_auth_status": "not_verified"
  }
  ```
  - **Exact resolution table across all runtime states:**

    | Runtime State | `engine` | `default_profile` | `profiles` | `default_profile_available` / `any_profile_available` | `circuit_state` |
    |---|---|---|---|---|---|
    | `dspy` mode (all providers: `ollama`, `deepseek`, `openai`, `anthropic`, `gemini`) | `"dspy"` | `"default"` | Single entry `{id: "default", provider: settings.LLM_PROVIDER, model: settings.LLM_MODEL, protocol: "dspy_legacy", available: legacy_ready, is_default: true, circuit_state: "closed"}` | Both `legacy_ready` (`app.state.legacy_available is True`) | `"closed"` (no inference breaker in `dspy` mode) |
    | `direct` mode, `registry is None` (no lifespan run) | `"direct"` | `None` | `[]` | Both `False` | N/A |
    | `direct` mode, `registry` loaded | `"direct"` | `registry.default_profile_id` | All `registry.list_profiles()` entries (including `available=False`), serialized with `protocol.value` | `registry.is_default_available()` / `registry.is_any_available()` | Live `await inference_breaker.get_state(p.profile_id)` (`"closed"\|"open"\|"half_open"`), else `"closed"` |

  - Consistency invariant: `default_profile_available == modes["legacy"]["available"] == /health.legacy_available`. `any_profile_available` may be `True` when `default_profile_available` is `False` (e.g., default profile key missing while a secondary profile is ready).
  - Security invariant: never emits API keys, `api_key_env` values, `base_url` credentials, or `proxy_url`.
- **Dashboard compatibility (zero Phase 2 frontend runtime edits needed):**
  - `DSPyHealthSchema` receives the exact 7 required/optional `/health` fields with non-null strings and literal `"not_verified"`.
  - Inference breaker `503` reuses allowlisted `error_code: "llm_unavailable"`: `dashboard/src/core/llm/dspyPromptImprover.ts:51` maps it to `"LLM provider is temporarily unavailable. Please try again."`, and `dashboard/src/core/errors/hints.ts:65-66` provides a compatible availability/retry hint.
  - Unknown-profile and `nlac` + `profile` `400` responses match `/^Validation error in '(?:body\.)?(idea|context|mode|profile)':/` (`dspyPromptImprover.ts:98`), mapping safely to `"Invalid request field: profile"` without leaking input content.
  - `ImprovePromptResponse` keeps all required fields, `strategy_meta.mode = "legacy"`, and only the 4 `DegradationFlag` keys (`metrics_failed`, `knn_disabled`, `complex_strategy_disabled`, `persistence_failed`); extra keys inside `strategy_meta` (`engine`, `profile`, `instruction_version`) are stripped harmlessly by non-strict Zod (`dashboard/src/core/llm/dspyPromptImprover.ts:160-166`).

### 3.4 Prerequisite #4 — Dependency Hygiene (`httpx`)

- Add `"httpx>=0.27.0"` to `pyproject.toml` `[project].dependencies` and `httpx>=0.27.0` to `requirements.txt`.
- Run `uv lock` (without `--upgrade`, so already-resolved `httpx==0.28.1` is promoted to a direct dependency without bumping `litellm`, `openai`, or `pydantic-settings`).
- Verify strictly with `uv lock --check` (must exit `0`, never `|| true`).

### 3.5 Prerequisite #5 — Built-in Instructions, `PromptArtifact` & DTO Parity Mapping

#### Verbatim Instructions (`hemdov/application/prompt_instructions.py`)

`INSTRUCTION_VERSION = "direct-v1"`.

- `SYSTEM_PROMPT_SIMPLE`:
  ```text
  You transform a user's raw idea into a concise, high-quality structured prompt following the Architect pattern: Role + Directive + Framework + Guardrails.

  Keep `improved_prompt` concise and actionable (target <= 800 characters).
  Return ONLY a single valid JSON object with no markdown fences and no surrounding prose, containing these exact keys:
  - "improved_prompt": string (non-empty complete structured prompt including role, directive, framework, and guardrails)
  - "role": string (non-empty AI role description extracted from the improved prompt)
  - "directive": string (non-empty core directive or mission extracted from the improved prompt)
  - "framework": string (one of: "chain-of-thought", "tree-of-thoughts", "decomposition", "role-playing", "general")
  - "guardrails": array of 3 to 5 non-empty constraint strings
  - "reasoning": string (brief explanation of why these improvements were made)
  - "confidence": number between 0.0 and 1.0 representing confidence in prompt quality
  ```
- `SYSTEM_PROMPT_MODERATE`:
  ```text
  You transform a user's raw idea into a thorough, State-of-the-Art (SOTA) structured prompt following the Architect pattern: Role + Directive + Framework + Guardrails.

  Provide detailed structure, explicit reasoning steps, and clear constraints (target <= 2000 characters for `improved_prompt`).
  Return ONLY a single valid JSON object with no markdown fences and no surrounding prose, containing these exact keys:
  - "improved_prompt": string (non-empty complete structured prompt including role, directive, framework, and guardrails)
  - "role": string (non-empty AI role description extracted from the improved prompt)
  - "directive": string (non-empty core directive or mission extracted from the improved prompt)
  - "framework": string (one of: "chain-of-thought", "tree-of-thoughts", "decomposition", "role-playing", "general")
  - "guardrails": array of 3 to 5 non-empty constraint strings
  - "reasoning": string (explanation of why these improvements were made)
  - "confidence": number between 0.0 and 1.0 representing confidence in prompt quality
  ```
- `build_user_prompt(original_idea: str, context: str) -> str`:
  - When `context.strip()` is non-empty: `f"Original Idea:\n{original_idea}\n\nAdditional Context:\n{context}\n\nRespond with a single JSON object."`
  - Otherwise: `f"Original Idea:\n{original_idea}\n\nRespond with a single JSON object."`

#### Normative Pure Helpers (`hemdov/domain/services/prompt_response_helpers.py`)

All four helpers are pure stdlib with zero external dependencies (shared by `api/prompt_improver_api.py` and `hemdov/application/`):
1. **`normalize_framework(framework_raw: str) -> tuple[str, bool]`** *(canonical normalizer for `direct` and history paths; supersedes `FrameworkType._missing_` fuzzy fallback to `chain-of-thought` for those paths)*:
   - Valid canonical values: `{"chain-of-thought", "tree-of-thoughts", "decomposition", "role-playing", "general"}`.
   - `normalized = framework_raw.strip().lower()`. Exact match -> `(normalized, False)`.
   - Ordered substring checks (returning `used_fallback=False`): `"decomp" -> "decomposition"`, `"chain" | "cot" -> "chain-of-thought"`, `"tree" | "tot" -> "tree-of-thoughts"`, `"role" -> "role-playing"`, `"general" -> "general"`.
   - Otherwise -> `("decomposition", True)`.
2. **`classify_intent(idea: str, context: str) -> str`:** `combined = f"{idea} {context}".lower()`; ordered checks: `["bug", "fix", "debug", "error", "issue", "fail"] -> "DEBUG"`, `["refactor", "rewrite", "clean", "improve code"] -> "REFACTOR"`, `["explain", "how does", "describe", "what is"] -> "EXPLAIN"`, else `"GENERATE"`.
3. **`generate_stable_prompt_id(idea: str, context: str, mode: str) -> str`:** `hashlib.sha256(f"{idea}|{context}|{mode}".encode()).digest()[:16]` -> `str(uuid.UUID(bytes=...))`.
4. **`truncate_improved_prompt(text: str, max_length: int, *, add_suffix: bool) -> str`:** `TRUNCATION_THRESHOLD_RATIO = 0.7`. If `len(text) <= max_length`, return `text` *(provides caller-level parity with `eval/src/strategies/base.py:74-101`, whose callers check length before calling `_truncate_at_sentence`)*. Else `truncated = text[:max_length]`, find `last_period = truncated.rfind(".")`; if `last_period > int(max_length * 0.7)`, return `truncated[:last_period + 1]`. Else find `last_newline = truncated.rfind("\n")`; if `last_newline > int(max_length * 0.7)`, return `truncated[:last_newline]`. Else return `truncated + ("..." if add_suffix else "")` (up to `max_length + 3` chars when `add_suffix=True`).

#### `PromptArtifact` Validation Rules (`hemdov/domain/entities/prompt_artifact.py`)

Define frozen `PromptArtifactParseResult(artifact: PromptArtifact, framework_raw: str, framework_fallback_used: bool)`.
`PromptArtifact.from_json_text(raw_text: str) -> PromptArtifactParseResult`:
1. Strip outer whitespace only; call `json.loads`. Reject non-JSON or non-`dict` roots with `LLMIncompleteResponseError` (do not strip markdown code fences or regex-scrape prose). Unknown extra JSON keys are ignored.
2. `improved_prompt`, `role`, `directive`: must be `str` and non-empty after `.strip()`. Stored stripped.
3. `framework`: must be `str` and non-empty after `.strip()`; retain `framework_raw = raw_framework.strip()`, normalize via `normalize_framework(framework_raw)` returning `(canonical_framework, used_fallback)`, and return both inside `PromptArtifactParseResult`. When `parsed.framework_fallback_used` is `True`, `ImprovePromptUseCase` logs `event=framework_normalization_fallback framework_raw=%r framework_normalized=%s` with `parsed.framework_raw` and `parsed.artifact.framework`.
4. `guardrails`: if `str`, split on `"\n"`, strip each line, drop empty lines; if `list`, require every element to be `str`, strip each element, drop empty strings; reject other types. Must contain at least 1 non-empty string (`tuple[str, ...]`), else raise `LLMIncompleteResponseError` *(the `3 to 5` prompt instruction is soft guidance, not a hard validator rejection)*.
5. `reasoning`: optional; if `None` or omitted, store `None`; if `str`, store stripped value or `None` if blank; reject non-`str` values.
6. `confidence`: optional; if `None` or omitted, store `None`; reject `bool`; accept `int | float` or stripped numeric `str`; convert via `float()`; reject `ValueError`, `NaN`, `Inf`, `< 0.0`, or `> 1.0` with `LLMIncompleteResponseError`.
7. `with_improved_prompt(self, text: str) -> PromptArtifact`: strips `text`, rejects non-`str` or blank strings with `ValueError`, and returns a new frozen `PromptArtifact` with the updated `improved_prompt` and all other fields preserved.

#### Complexity Routing, Truncation & `ImprovePromptResult` -> DTO Mapping

- Complexity routing reuses `hemdov/domain/services/complexity_analyzer.py:ComplexityAnalyzer`:
  - `SIMPLE` -> `strategy="simple"`, `SYSTEM_PROMPT_SIMPLE`, `truncate_improved_prompt(..., max_length=800, add_suffix=True)` (max `803` chars with `"..."`).
  - `MODERATE` or `COMPLEX` -> `strategy="moderate"`, `SYSTEM_PROMPT_MODERATE`, `truncate_improved_prompt(..., max_length=2000, add_suffix=False)` (max `2000` chars; complex stays frozen until Phase 3 `PromptBundle`, matching Phase 1C).
- `ImprovePromptResult` (frozen dataclass in `hemdov/application/improve_prompt_use_case.py`) maps to `ImprovePromptResponse` and `PromptHistory`:

| Field | `ImprovePromptResult` Source | `ImprovePromptResponse` Field | `PromptHistory` Field |
|---|---|---|---|
| `improved_prompt` | `artifact.improved_prompt` (post-truncation) | `improved_prompt` | `improved_prompt` |
| `role` | `artifact.role` | `role` | `role` |
| `directive` | `artifact.directive` | `directive` | `directive` |
| `framework` | `artifact.framework` (canonical `FrameworkType` value) | `framework` | `framework` |
| `guardrails` | `list(artifact.guardrails)` | `guardrails` | `guardrails` |
| `reasoning` | `artifact.reasoning` | `reasoning` | `reasoning` |
| `confidence` | `artifact.confidence` | `confidence` | `confidence` |
| `backend` | `strategy` (`"simple"` or `"moderate"`) | `backend` | `backend` |
| `provider` / `model` | `adapter.model_spec.provider` / `.model` | *(via `/health` & `/capabilities`)* | `provider` / `model` (profile-accurate, not stale `settings`) |
| `latency_ms` | `max(0, int((time.monotonic() - infer_start) * 1000))` (adapter call only, excl. metrics/persistence) | *(logged/metrics)* | `latency_ms` |
| `prompt_id` | `generate_stable_prompt_id(idea, context, "legacy")` | `prompt_id` | — |
| `strategy` | `"simple"` or `"moderate"` | `strategy` | — |
| `intent` | `classify_intent(idea, context)` | `intent` | — |
| `strategy_meta` | `{"complexity": complexity.value, "mode": "legacy", "strategy": strategy, "engine": "direct", "profile": profile_id, "instruction_version": INSTRUCTION_VERSION}` | `strategy_meta` | — |
| `metrics_warning` | First metrics warning string or `None` | `metrics_warning` | — |
| `degradation_flags` | `{"metrics_failed": ..., "knn_disabled": True, "complex_strategy_disabled": True, "persistence_failed": ...}` | `degradation_flags` | — |

### 3.6 Prerequisite #6 — `LLM_BASE_URL` Precedence, Profile Loader Security & Engine-Specific Startup Validation

#### `Settings` Additions (`hemdov/infrastructure/config/__init__.py`)

- `EXECUTION_ENGINE: Literal["dspy", "direct"] = "dspy"`
- `LLM_PROFILES_PATH: str | None = None`
- `LLM_DEFAULT_PROFILE: str | None = None`
- `PERSISTENCE_TIMEOUT_SECONDS: float = 2.0` (`> 0.0`)
- `INFERENCE_BREAKER_MAX_FAILURES: int = 5` (`>= 1`)
- `INFERENCE_BREAKER_COOLDOWN_SECONDS: float = 60.0` (`> 0.0`)

All existing `282aa6a` controls (`API_HOST="127.0.0.1"`, `ALLOW_NON_LOOPBACK_BIND=False`, `CORS_ORIGINS`, `SecretStr`, `HEMDOV_DISABLE_DOTENV=1`) remain unchanged.

#### `LLM_BASE_URL` Precedence & Single-Profile Synthesis (When `LLM_PROFILES_PATH` Is Unset)

Common synthesized defaults for all providers: `profile_id = settings.LLM_DEFAULT_PROFILE or "default"` (validated against `^[a-z0-9][a-z0-9_-]{0,63}$`), `model = settings.LLM_MODEL`, `max_tokens = 2000`, `supports_json_mode = True`, `extra_body = {}`, `proxy_url = None`, `transport_policy = TransportPolicy()`, `api_key_env_fallbacks = ()`.

Because `LLM_BASE_URL` defaults to `"http://localhost:11434"` (`hemdov/infrastructure/config/__init__.py:32`), `profile_loader.py` checks `"LLM_BASE_URL" in settings.model_fields_set` so non-Ollama providers never inherit the Ollama default URL:
- `provider == "ollama"`: `base_url = settings.LLM_BASE_URL or "http://localhost:11434"`, `protocol = OLLAMA`, `api_key_env = None`, `temperature = 0.1`, `strict_deepseek_policy = False`.
- `provider == "deepseek"`: `base_url = settings.DEEPSEEK_API_BASE` if non-empty, else `settings.LLM_BASE_URL` ONLY IF `"LLM_BASE_URL" in settings.model_fields_set` and non-empty, else `"https://api.deepseek.com"`; `protocol = OPENAI_COMPATIBLE`, `api_key_env = "DEEPSEEK_API_KEY"`, `strict_deepseek_policy = True`, `temperature = 0.0`. Non-canonical `base_url` or `model != "deepseek-flash"` raises `ProfileConfigError` at startup (intentional fail-closed divergence from `dspy`; see §3.1).
- `provider == "openai"`: `base_url = settings.LLM_BASE_URL` ONLY IF `"LLM_BASE_URL" in settings.model_fields_set` and non-empty, else `"https://api.openai.com/v1"`; `protocol = OPENAI_COMPATIBLE`, `api_key_env = "OPENAI_API_KEY"`, `api_key_env_fallbacks = ("LLM_API_KEY",)` (internal single-profile synthesis field only, matching `api/main.py:135`), `strict_deepseek_policy = False`, `temperature = 0.0`.
- `provider in ("anthropic", "gemini")` (with `LLM_PROFILES_PATH` unset): raises `ProfileConfigError` instructing the operator to configure an OpenAI-compatible gateway profile in `LLM_PROFILES_PATH` or stay on `EXECUTION_ENGINE=dspy`.
- Any other `provider` value: raises `ProfileConfigError`.

#### `LLM_PROFILES_PATH` JSON Validation & Secret Resolution (`hemdov/infrastructure/llm/profile_loader.py`)

JSON schema (`extra="forbid"` on root and profile models; `strict_deepseek_policy` and `api_key_env_fallbacks` are NOT JSON fields and are rejected if supplied):
- Required fields per profile: `id`, `provider`, `protocol`, `model`, `base_url`.
- Optional fields with defaults: `api_key_env: str | None = None`, `temperature: float` (`0.1` for `ollama` else `0.0`), `max_tokens: int = 2000`, `supports_json_mode: bool = True`, `extra_body: dict[str, Any] = {}`, `proxy_url: str | None = None`.

```json
{
  "default_profile": "deepseek-flash",
  "profiles": [
    {
      "id": "deepseek-flash",
      "provider": "deepseek",
      "protocol": "openai_compatible",
      "model": "deepseek-flash",
      "base_url": "https://api.deepseek.com",
      "api_key_env": "DEEPSEEK_API_KEY",
      "temperature": 0.0,
      "max_tokens": 2000,
      "supports_json_mode": true,
      "extra_body": {},
      "proxy_url": null
    }
  ]
}
```

Hard fail-closed config checks (raise `ProfileConfigError` on violation; when catching `pydantic.ValidationError`, format messages **strictly** from `(loc, type)` — NEVER include `input_value`, raw JSON, or `str(exc)`):
1. Missing file, unreadable file, or invalid JSON when `LLM_PROFILES_PATH` is explicitly set.
2. Any unknown or inline secret key (`api_key`, `secret`, `token`, `password`, `authorization`, `headers`, `strict_deepseek_policy`) via Pydantic `extra="forbid"`.
3. Duplicate profile `id`, empty `profiles` list, invalid `id` (`^[a-z0-9][a-z0-9_-]{0,63}$`), or `default_profile` (overridden by `settings.LLM_DEFAULT_PROFILE` if set) not present in `profiles`.
4. Provider/protocol consistency & Ollama auth policy: `protocol == "ollama"` requires `provider == "ollama"` AND **`api_key_env is None`** (authenticated Ollama proxies must use `protocol == "openai_compatible"`); `provider == "ollama"` requires `protocol == "ollama"`; all other providers (`deepseek`, `openai`, `openrouter`, `groq`, `vllm`, `custom`, plus OpenAI-compatible gateway profiles named `anthropic`/`gemini` pointing to a gateway URL) must use `protocol == "openai_compatible"`.
5. `api_key_env` not matching `^[A-Z][A-Z0-9_]{1,63}$`, or `api_key_env is None` on any non-loopback `openai_compatible` profile.
6. `base_url` validation: allow `https://` for any host; allow `http://` ONLY when hostname is in `{"127.0.0.1", "localhost", "::1"}`; reject embedded credentials (`parsed.username` / `parsed.password`), query strings, or fragments.
7. `proxy_url` validation (when set): `http://` or `https://` scheme only, and **reject embedded credentials** (`parsed.username` or `parsed.password`). `ProviderProfileConfig.__repr__` masks `api_key`, `proxy_url`, and `extra_body` values.
8. `extra_body` reserved-key & **recursive inline-secret** denylist:
   - Top-level reserved keys rejected: `{"model", "messages", "n", "max_tokens", "temperature", "stream", "tools", "tool_choice", "response_format"}`, plus `"thinking"` when `strict_deepseek_policy=True`, plus `{"format", "options"}` when `protocol == "ollama"`.
   - Recursive scan over all nested `dict`s and `list`s inside `extra_body`: reject any key (case-insensitive) in `{"api_key", "apikey", "secret", "token", "password", "authorization", "headers", "x-api-key", "bearer"}`, and reject any string value containing secret markers (`"sk-"`, `"lsv2_"`, or `"bearer "` case-insensitive). Errors report safe path/type only — NEVER the rejected value.
9. When `provider == "deepseek"`: enforce computed `strict_deepseek_policy = True`, `supports_json_mode is True`, canonical `model == "deepseek-flash"`, canonical `base_url.rstrip("/") == "https://api.deepseek.com"`, `api_key_env == "DEEPSEEK_API_KEY"`, and `1 <= max_tokens <= 2000`.

Secret resolution & deterministic availability rule (`load_profiles(settings)` is pure/idempotent — it never mutates `os.environ` and opens `.env` at most once per call only when `HEMDOV_DISABLE_DOTENV != "1"`):
1. **Credentials NOT required (`profile.api_key_env is None`, valid only for `protocol == "ollama"` or loopback `protocol == "openai_compatible"`):** set `api_key = None` and **`available = True`**.
2. **Credentials required (`profile.api_key_env is not None`):** build ordered candidate env names `(profile.api_key_env, *profile.api_key_env_fallbacks)`. For each candidate, check `settings.get_secret(name)` -> `os.environ.get(name)` -> single read-only `dotenv_values(".env")` snapshot (only when `HEMDOV_DISABLE_DOTENV != "1"` and `Path(".env").is_file()`; unreadable `.env` logs warning and treats snapshot as empty). First non-empty string wins.
3. For required credentials: if present and locally valid (non-blank, no whitespace, and `"sk-"` prefix under `strict_deepseek_policy=True`), set `api_key = SecretStr(val)` and `available = True`; if missing or malformed, do **NOT** abort startup — set `api_key = None`, `available = False`, and emit structured warning `event=profile_unavailable profile_id=<id> provider=<provider> reason=<missing_secret|malformed_secret>` (never logging any secret or env value).

#### Startup Validation Split (`api/launcher.py` & `api/main.py`)

- `api/launcher.py`:
  - `validate_server_binding(settings)` stays unchanged (host/port/loopback guard).
  - `--print-resolved-config` JSON keys stay exact (`host`, `port`, `reload`, `provider`, `model`) to preserve `tests/test_security_config.py:222-235,280-306`.
  - Add `validate_engine_startup(settings)` called in `launcher.main()` after `validate_server_binding(settings)`: no-op for `"dspy"`; calls `load_profiles(settings)` for `"direct"` so invalid profile files fail closed before uvicorn binds a port.
- `api/main.py:lifespan`:
  - **Shared across both engines (factored outside the `EXECUTION_ENGINE` branch):** register `SQLiteMetricsRepository("data/metrics.db")` via `await metrics_repo.initialize()` + `container.register(SQLiteMetricsRepository, metrics_repo)` with existing `(ConnectionError, OSError, RuntimeError)` warning handling.
  - **If `settings.EXECUTION_ENGINE == "dspy"`:** preserves exact Phase 1 DSPy initialization and `app.state.legacy_available = lm is not None`; sets `app.state.execution_engine = "dspy"`, `app.state.provider_registry = None`, `app.state.inference_circuit_breaker = None`, `app.state.persistence_circuit_breaker = None`, `app.state.improve_prompt_use_case = None`.
  - **If `settings.EXECUTION_ENGINE == "direct"`:** skips `dspy.settings.configure(...)` completely (`lm = None`); calls `load_profiles(settings)` -> `ProviderRegistry(loaded, transport_factory=getattr(app.state, "direct_transport_factory", None))` -> creates `inference_breaker = KeyedCircuitBreaker(max_failures=settings.INFERENCE_BREAKER_MAX_FAILURES, cooldown_seconds=settings.INFERENCE_BREAKER_COOLDOWN_SECONDS)` and `persistence_breaker = KeyedCircuitBreaker(max_failures=5, cooldown_seconds=300.0)` -> wires `ImprovePromptUseCase(..., prompt_repository_getter=lambda: resolve_direct_prompt_repository(settings), metrics_calculator=_metrics_calculator, total_timeout_seconds=119.0, inference_timeout_seconds=115.0, persistence_timeout_seconds=settings.PERSISTENCE_TIMEOUT_SECONDS, sqlite_enabled=settings.SQLITE_ENABLED)` *(shared 119.0s cooperative deadline reserves a 1.0s margin inside the default configured 120.0s frontend fetch timeout at `dashboard/src/core/config/defaults.ts:58-80` and `dspyPromptImprover.ts:253-265,403-413`)* -> sets `app.state.execution_engine = "direct"`, `app.state.provider_registry = registry`, `app.state.inference_circuit_breaker = inference_breaker`, `app.state.persistence_circuit_breaker = persistence_breaker`, `app.state.improve_prompt_use_case = use_case`, `app.state.legacy_available = registry.is_default_available()`.
  - Wrap `yield` with nested cleanup so `container.shutdown()` ALWAYS runs even if `registry.aclose()` raises:
    ```python
    try:
        yield
    finally:
        try:
            if registry is not None:
                await registry.aclose()
        finally:
            await container.shutdown()
    ```

---

## 4. Alternatives Considered

| Option | Decision | Tradeoff |
|---|---|---|
| Mutate `/health` with per-profile fields vs separate `GET /api/v1/capabilities` | Selected: keep `/health` 7-key schema + add `/api/v1/capabilities` | Preserves `tests/test_legacy_readiness_guard.py:104-115` exact equality and Phase 1D `DSPyHealthSchema` with zero frontend churn. |
| New `inference_circuit_open` error code vs reusing `503 llm_unavailable` + `Retry-After` | Selected: `503 llm_unavailable` + `Retry-After` header + `circuit_state` in `/capabilities` | Reuses the existing frontend allowlist (`dspyPromptImprover.ts:51`, `hints.ts:65`) so Phase 2 requires zero dashboard runtime edits while preserving exact provider outage messaging. |
| Raw `httpx.AsyncClient` vs `openai.AsyncOpenAI` | Selected: raw `httpx.AsyncClient` | One transport stack for OpenAI-compatible and Ollama profiles, direct `follow_redirects`/`trust_env`/`proxy` control, no dual SDK exception mapping. |
| Strip markdown fences in `PromptArtifact.from_json_text` vs strict JSON object | Selected: strict JSON object only | Both OpenAI-compatible `response_format={"type":"json_object"}` and Ollama `format="json"` guarantee JSON output; rejecting malformed text avoids fragile regex extraction and surfaces real provider regressions as `502 llm_incomplete_response`. |
| Fire-and-forget persistence vs bounded awaited persistence (`2.0`s) in `direct` mode | Selected: bounded awaited persistence in `direct` mode; fire-and-forget preserved in `dspy` mode | Gives accurate `persistence_failed` degradation flags in `direct` mode without breaking `tests/test_api_integration.py::TestNonBlockingSave` on the `dspy` path. |

---

## 5. Risks, Security & Rollback

1. **Dependabot PR `#20` (`litellm 1.101.3`) interference:** Running `uv lock` without `--upgrade` promotes `httpx==0.28.1` without upgrading `litellm`, `openai`, or `pydantic-settings`. Verification checks `uv.lock` diff explicitly to confirm no unintended package upgrades.
2. **Half-open probe deadlock on cancellation or 401/402:** Handled by `try/finally` calling `release_probe(key)` whenever a half-open probe exits without calling `record_success` or `record_failure`.
3. **Secret leakage boundary across profile configs & logs:** top-level `extra="forbid"` rejects undeclared/inline secret fields; recursive `extra_body` inspection rejects secret keys and known token markers (`"sk-"`, `"lsv2_"`, `"bearer "`); `base_url` and `proxy_url` reject embedded credentials; resolved secrets are stored as `SecretStr`; `ProviderProfileConfig.__repr__` masks `api_key`, `proxy_url`, and `extra_body`; `HEMDOV_DISABLE_DOTENV=1` prevents `.env` reads.
4. **Awaited SQLite timeout does not roll back or preempt worker-thread work:** Cancelling `repo.save()` cannot roll back queued/in-flight writes, and `aiosqlite.Connection.close()` awaits `self.stop()` inside its `finally:` block so a C-level wedged SQLite thread cannot be preempted during teardown. Cancellable `conn.close()` cleanup is bounded by `close_timeout_seconds=0.25s` inside the `1.0s` cooperative margin; wedged OS threads remain bounded client-side up to fetch resolution by the frontend's configured `AbortController` fetch timeout (`120.0s` default, overridable via client config/preferences; timer clears once `fetch()` resolves before `response.json()`).
5. **Rollback:** Because default `EXECUTION_ENGINE` stays `"dspy"`, setting `EXECUTION_ENGINE=dspy` (or reverting Phase 2 commits in reverse sub-phase order `2D -> 2C -> 2B -> 2A`) immediately restores Phase 1 behavior with zero `.env` or schema migrations.

---

## Detailed Implementation Plan

> **Scope:** Execute sub-phases strictly in order **`2A -> 2B -> 2C -> 2D`**. Default `EXECUTION_ENGINE` remains `"dspy"` throughout; do NOT edit `.env` or any file under `dashboard/src/`.

### Phase 2 File Allowlist

**Create (21 files):**
- `hemdov/domain/value_objects/__init__.py`
- `hemdov/domain/value_objects/model_spec.py`
- `hemdov/domain/entities/prompt_artifact.py`
- `hemdov/domain/errors/persistence_exceptions.py`
- `hemdov/domain/errors/profile_exceptions.py`
- `hemdov/domain/ports/structured_llm_port.py`
- `hemdov/domain/ports/llm_registry_port.py`
- `hemdov/domain/ports/circuit_breaker_port.py`
- `hemdov/domain/ports/prompt_metrics_port.py`
- `hemdov/domain/services/prompt_response_helpers.py`
- `hemdov/application/__init__.py`
- `hemdov/application/prompt_instructions.py`
- `hemdov/application/improve_prompt_use_case.py`
- `hemdov/infrastructure/llm/__init__.py`
- `hemdov/infrastructure/llm/transport.py`
- `hemdov/infrastructure/llm/circuit_breaker.py`
- `hemdov/infrastructure/llm/profile_loader.py`
- `hemdov/infrastructure/llm/openai_compatible_adapter.py`
- `hemdov/infrastructure/llm/ollama_adapter.py`
- `hemdov/infrastructure/llm/provider_registry.py`
- `api/capabilities_api.py`

**Create Tests (8 files):**
- `tests/test_prompt_artifact.py`
- `tests/test_prompt_response_helpers.py`
- `tests/test_keyed_circuit_breaker.py`
- `tests/test_profile_loader.py`
- `tests/test_openai_compatible_adapter.py`
- `tests/test_ollama_adapter.py`
- `tests/test_improve_prompt_use_case.py`
- `tests/test_direct_engine_api.py`

**Modify (13 files):**
- `pyproject.toml`
- `requirements.txt`
- `uv.lock`
- `hemdov/domain/errors/__init__.py`
- `hemdov/domain/ports/__init__.py`
- `hemdov/infrastructure/config/__init__.py`
- `hemdov/infrastructure/persistence/sqlite_prompt_repository.py`
- `api/launcher.py`
- `api/main.py`
- `api/prompt_improver_api.py`
- `tests/test_domain_purity.py`
- `tests/test_sqlite_repository_exception_handling.py`
- `tests/test_api_integration.py`

*(Read-only check only on `dashboard/`: run existing `dashboard` Vitest/tsc/lint untouched to verify zero regressions; zero edits under `dashboard/`.)*

---

### Sub-Phase 2A — Dependencies, Domain Primitives, Ports & Purity Guard

1. **Dependencies (`pyproject.toml`, `requirements.txt`, `uv.lock`):**
   - Add `"httpx>=0.27.0",` to `pyproject.toml` `[project].dependencies` (next to `fastapi`).
   - Add `httpx>=0.27.0` to `requirements.txt`.
   - Run `uv lock` (no `--upgrade`) and `uv lock --check`. Inspect `git diff 351ab7b4d22d817db035998dae08b94c73111538 -- uv.lock` to verify `litellm`, `openai`, and `pydantic-settings` versions did not change.
2. **Domain value objects & entities (pure stdlib only):**
   - `hemdov/domain/value_objects/model_spec.py`: implement `ProviderProtocol(str, Enum)` (`OPENAI_COMPATIBLE = "openai_compatible"`, `OLLAMA = "ollama"`) and frozen `ModelSpec` with `__post_init__` checks (`profile_id` regex `^[a-z0-9][a-z0-9_-]{0,63}$`, non-empty `provider`/`model`, `0.0 <= temperature <= 2.0`, strict `type(max_tokens) is int` and `1 <= max_tokens <= 384000`). Re-export in `hemdov/domain/value_objects/__init__.py`.
   - `hemdov/domain/services/prompt_response_helpers.py`: implement `normalize_framework(framework_raw: str) -> tuple[str, bool]`, `classify_intent(idea: str, context: str) -> str`, `generate_stable_prompt_id(idea: str, context: str, mode: str) -> str`, and `truncate_improved_prompt(text: str, max_length: int, *, add_suffix: bool) -> str` matching `api/prompt_improver_api.py:96-165` and `eval/src/strategies/base.py:74-101`.
   - `hemdov/domain/entities/prompt_artifact.py`: implement frozen `PromptArtifact` (`improved_prompt`, `role`, `directive`, `framework`, `guardrails: tuple[str, ...]`, `reasoning: str | None = None`, `confidence: float | None = None`) and frozen `PromptArtifactParseResult(artifact, framework_raw, framework_fallback_used)` with `from_json_text(cls, raw_text: str) -> PromptArtifactParseResult` and `with_improved_prompt(self, text: str) -> PromptArtifact` following §3.5 exact rules.
3. **Domain errors (`persistence_exceptions.py`, `profile_exceptions.py`, `hemdov/domain/errors/__init__.py`):**
   - `PersistenceOperationError(RuntimeError)`.
   - `ProfileConfigError(ValueError)`, `UnknownProfileError(ValueError)` (stores `profile_id: str`), `ProfileUnavailableError(RuntimeError)` (stores `profile_id: str | None`), and `InferenceCircuitOpenError(LLMUpstreamUnavailableError)` (stores `profile_id: str`, `retry_after_seconds: float | None = None`, inherits `http_status=503`, `error_code="llm_unavailable"`, `public_detail="LLM provider is temporarily unavailable. Please try again."`).
   - Re-export all new exceptions in `hemdov/domain/errors/__init__.py` (`__all__`).
4. **Domain ports (`structured_llm_port.py`, `llm_registry_port.py`, `circuit_breaker_port.py`, `prompt_metrics_port.py`, `hemdov/domain/ports/__init__.py`):**
   - Implement exact normative dataclasses and `Protocol`s from §3.0 (`LLMCallMetadata`, `StructuredLLMResponse`, `StructuredLLMPort`, `ProfileSummary`, `LLMRegistryPort`, `CircuitState`, `CircuitAdmission` with `generation: int`, `CircuitBreakerPort` with `generation`/`is_probe`, and `PromptMetricsCalculatorPort`) and re-export from `hemdov/domain/ports/__init__.py`.
5. **Purity guard (`tests/test_domain_purity.py`) & unit tests (`tests/test_prompt_artifact.py`, `tests/test_prompt_response_helpers.py`):**
   - Keep `EXEMPT_IMPORTS` unchanged (zero new exemptions).
   - Add `test_application_layer_has_zero_forbidden_imports` scanning `hemdov/application/` with a **strict allowlist**: top-level imported root must be in `(sys.stdlib_module_names - {"sqlite3", "os", "pathlib", "io"})` or start with `"hemdov.domain"` / `"hemdov.application"` (zero exemptions; rejects `api`, `eval`, `hemdov.infrastructure`, `hemdov.interfaces`, `dspy`, `httpx`, `openai`, `anthropic`, `litellm`, `fastapi`, `aiosqlite`, `sqlite3`, `os`, `pathlib`, `io`).
   - `tests/test_prompt_artifact.py`: cover valid JSON, extra keys ignored, fenced/prose JSON rejected, missing/blank `improved_prompt`/`role`/`directive`/`framework`, framework normalization + fallback flag, list and newline-string `guardrails` trimming + empty/all-blank rejection (plus 1-element accepted as soft guidance), `confidence` valid/whitespace-string/`0`/`1` vs out-of-range (`75`, `-0.1`, `NaN`, `Inf`, `True`, `"bad"`), non-string `reasoning` rejection, `with_improved_prompt` strip & blank `ValueError`.
   - `tests/test_prompt_response_helpers.py`: cover all 5 canonical frameworks + substring heuristics + `("decomposition", True)` fallback, `classify_intent` priority ordering, `generate_stable_prompt_id` determinism, and `truncate_improved_prompt` period/newline/`70%` threshold and `803`-char suffix vs `2000`-char no-suffix bounds.

---

### Sub-Phase 2B — Application Layer (`hemdov/application/`) & Persistence Boundary Hardening

1. **Built-in instructions (`hemdov/application/prompt_instructions.py`):**
   - Define `INSTRUCTION_VERSION = "direct-v1"`, `SYSTEM_PROMPT_SIMPLE`, `SYSTEM_PROMPT_MODERATE`, and `build_user_prompt(original_idea: str, context: str) -> str` verbatim per §3.5.
2. **Use case (`hemdov/application/improve_prompt_use_case.py`):**
   - Define frozen `ImprovePromptCommand` (§3.0) and `ImprovePromptResult` (§3.5).
   - Implement `ImprovePromptUseCase`:
     - Constructor takes `registry: LLMRegistryPort`, `inference_breaker: CircuitBreakerPort`, `persistence_breaker: CircuitBreakerPort`, `prompt_repository_getter: Callable[[], Awaitable[PromptRepository | None]]`, `complexity_analyzer: ComplexityAnalyzer | None = None`, `metrics_calculator: PromptMetricsCalculatorPort | None = None`, `total_timeout_seconds: float = 119.0`, `inference_timeout_seconds: float = 115.0`, `persistence_timeout_seconds: float = 2.0`, `sqlite_enabled: bool = True`.
     - Execution steps (`async def execute(self, cmd: ImprovePromptCommand) -> ImprovePromptResult`):
       1. Start shared deadline `deadline = time.monotonic() + self._total_timeout_seconds`; validate input: if `not cmd.idea or not cmd.idea.strip()` -> raise `ValueError("idea cannot be empty or whitespace-only")`.
       2. Profile lookup (strict `None` check BEFORE `get_adapter`):
          - If `cmd.profile_id is not None and not self._registry.has_profile(cmd.profile_id)` -> raise `UnknownProfileError(cmd.profile_id)`.
          - `resolved_profile_id = cmd.profile_id if cmd.profile_id is not None else self._registry.default_profile_id`.
          - If `resolved_profile_id is None` -> raise `ProfileUnavailableError(None)`.
          - `adapter = self._registry.get_adapter(resolved_profile_id)`.
          - If `adapter is None` -> raise `ProfileUnavailableError(resolved_profile_id)`.
       3. Pre-admission complexity analysis & prompt construction (**BEFORE** acquiring any breaker probe so `ComplexityAnalyzer` `ValueError`/`TypeError` can never strand a probe): run `complexity = analyzer.analyze(cmd.idea, cmd.context)`, select `("simple", SYSTEM_PROMPT_SIMPLE, 800, True)` for `SIMPLE` or `("moderate", SYSTEM_PROMPT_MODERATE, 2000, False)` for `MODERATE|COMPLEX`, and build `user_prompt = build_user_prompt(cmd.idea, cmd.context)`.
       4. Initialize `admission: CircuitAdmission | None = None` and `probe_resolved = False` **before** `try:`, then acquire admission and run ALL post-admission inference work inside one probe-safe `try/except/finally`:
          - `admission = await self._inference_breaker.try_acquire(resolved_profile_id)`; if `not admission.allowed` -> raise `InferenceCircuitOpenError(resolved_profile_id, retry_after_seconds=admission.retry_after_seconds)`.
          - Measure `infer_start = time.monotonic()` around `await asyncio.wait_for(adapter.generate_structured(system_prompt=..., user_prompt=...), timeout=min(self._inference_timeout_seconds, max(0.05, deadline - time.monotonic())))`; compute `latency_ms = max(0, int((time.monotonic() - infer_start) * 1000))`.
          - Parse `parsed = PromptArtifact.from_json_text(llm_resp.raw_text)` and apply `truncate_improved_prompt(...)` inside the same `try:` block.
          - On `asyncio.TimeoutError`: `record_failure(resolved_profile_id, generation=admission.generation, is_probe=admission.is_probe)`, `probe_resolved=True`, raise `LLMUpstreamTimeoutError("LLM provider request timed out. Please try again.") from None`.
          - On `(LLMUpstreamUnavailableError, LLMUpstreamTimeoutError, LLMUpstreamFailureError, LLMRateLimitError)`: `record_failure(..., generation=admission.generation, is_probe=admission.is_probe)`, `probe_resolved=True`, re-raise.
          - On `(LLMAuthenticationError, LLMInsufficientBalanceError, LLMIncompleteResponseError, asyncio.CancelledError)` or any unexpected exception: re-raise (`finally` calls `release_probe(resolved_profile_id, generation=admission.generation)` whenever `admission is not None and admission.allowed and admission.is_probe and not probe_resolved`).
          - On valid artifact: if `parsed.framework_fallback_used`, log `event=framework_normalization_fallback framework_raw=%r framework_normalized=%s` (`parsed.framework_raw`, `parsed.artifact.framework`); call `record_success(resolved_profile_id, generation=admission.generation, is_probe=admission.is_probe)`, `probe_resolved=True`.
       5. Optional metrics (catching `(ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError, RuntimeError)` -> `metrics_warning` + `metrics_failed=True`).
       6. Bounded awaited persistence per §3.2 step 3 (cooperative `deadline` with `remaining = deadline - time.monotonic()` recomputed before `try_acquire`, before `prompt_repository_getter`, and before `repo.save`; explicit terminal `if not p_admission.allowed:` branch skipping getter and save; `else:` runs remaining steps; `remaining <= 0.05` skips remaining steps with `reason=deadline_exceeded`, `persistence_failed=True`, and releases any active probe without tripping the breaker; `p_admission: CircuitAdmission | None = None` initialized before `try:`; `TimeoutError` while `p_admission is None` does NOT call `record_failure`; `repo is None` -> `persistence_failed=True` + `reason=repository_unavailable`; bounded cancellation cleanup + documented `aiosqlite` worker-thread teardown caveat; full `finally` `release_probe` guard; never fails HTTP `200`; never touches inference breaker).
       7. Return `ImprovePromptResult` with `strategy_meta` including `"instruction_version": INSTRUCTION_VERSION`.
3. **SQLite persistence boundary (`hemdov/infrastructure/persistence/sqlite_prompt_repository.py`, `tests/test_sqlite_repository_exception_handling.py`):**
   - Add keyword-only `close_timeout_seconds: float = 0.25` (validated `> 0.0`) to `SQLitePromptRepository.__init__(self, settings: Settings, *, close_timeout_seconds: float = 0.25)`.
   - In `_get_connection()`, assign `conn = await aiosqlite.connect(self.db_path); self._connection = conn`, then wrap `row_factory` assignment and `_configure_connection(conn)` with `except BaseException:` cleanup that clears `self._connection = None` first, bounds cleanup via `await asyncio.wait_for(conn.close(), timeout=self._close_timeout_seconds)` (catching `(asyncio.TimeoutError, aiosqlite.Error, OSError, RuntimeError)` with a warning log), and **re-raises the original exception untouched** (preserving `tests/test_sqlite_prompt_repository.py:539-561`, `tests/test_sqlite_repository_exception_handling.py:22-41`, and the existing `(aiosqlite.Error, ConnectionError, TimeoutError)` fallback handlers in `get_cached_prompt`, `delete_cached_prompt`, `get_cache_stats`, and `clear_cache`).
   - Wrap `save()` (`_get_connection`, `execute`, `commit`) with `except (aiosqlite.Error, OSError) as e:` translating to `PersistenceOperationError(f"SQLite save failed: {type(e).__name__}") from e`.
   - Add docstring note on `save()` documenting both the `aiosqlite` worker-thread cancellation/no-rollback limitation and the non-preemptive `Connection.close()` `self.stop()` teardown caveat.
   - Update `tests/test_sqlite_repository_exception_handling.py` with regression tests asserting: (a) `save()` translates `aiosqlite.OperationalError` and `OSError` into `PersistenceOperationError`; (b) `_get_connection()` clears `repo._connection` and re-raises `RuntimeError`, `KeyboardInterrupt`, `CancelledError`, `aiosqlite.OperationalError`, and `OSError` untouched; (c) when `_get_connection()` raises `aiosqlite.OperationalError`, the four cache methods preserve their baseline fallbacks (`get_cached_prompt -> None`, `delete_cached_prompt -> False`, `get_cache_stats -> {}`, `clear_cache -> 0`); and (d) deterministic delayed-cleanup regression using `close_timeout_seconds=0.05`, a failing/cancelled `_configure_connection`, and a `2.0s` sleeping mock `conn.close()`, asserting completion well under `0.5s`, `repo._connection is None`, and the original exception re-raised.
4. **Unit tests (`tests/test_improve_prompt_use_case.py`):**
   - Test blank `idea` rejected before profile/inference, `ComplexityAnalyzer` failure (`ValueError`/`TypeError`) occurs before `try_acquire` and never strands a probe, `SIMPLE`/`MODERATE`/`COMPLEX` routing, truncation limits (`<=803` with `"..."`, `<=2000` no suffix), `PromptHistory` receives resolved profile's `provider`/`model`, `default_profile_id=None` raises `ProfileUnavailableError` (not `KeyError`), unknown profile vs unavailable profile precedence, inference breaker denial (`InferenceCircuitOpenError`), every breaker-tripping vs non-tripping error class (incl. `LLMIncompleteResponseError` from `PromptArtifact.from_json_text` releasing probe), `CancelledError` probe release during acquisition & inference, shared deadline `remaining <= 0.05` (both before persistence admission AND after repository resolution consumes the remaining budget) skips `repo.save()` with `reason=deadline_exceeded` and `persistence_failed=True` while releasing any active persistence probe without tripping the breaker, persistence breaker denial (`p_admission.allowed is False`) with ample remaining budget sets `persistence_failed=True`, returns HTTP-200-equivalent result, and asserts neither `prompt_repository_getter()` nor `repo.save()` is called, delayed cancellation cleanup test (fixture configured with `persistence_timeout_seconds=0.05` alongside `SQLitePromptRepository(..., close_timeout_seconds=0.05)` triggering timeout-driven cancellation — not external cancellation of `execute()` — on stalled `_configure_connection` with a `2.0s` sleeping mock `conn.close()`) completes inside the bounded timeout + cleanup window (`< 0.5s`), asserts `repo._connection is None`, returns HTTP-200-equivalent degraded result with `persistence_failed=True`, records persistence failure, and leaves the inference breaker untouched (no additional mutation), `TimeoutError` during persistence `try_acquire` while `p_admission is None` does NOT call `record_failure`, `repo is None` sets `persistence_failed=True` without HTTP `500`, persistence `ValueError`/unexpected getter exception releases persistence probe without deadlock, metrics `KeyError`/`ZeroDivisionError` non-fatal, `framework_fallback` log includes raw `parsed.framework_raw`, `instruction_version` present in `strategy_meta`.

---

### Sub-Phase 2C — Infrastructure LLM Layer (`hemdov/infrastructure/llm/`)

1. **`hemdov/infrastructure/llm/circuit_breaker.py`:**
   - Implement `KeyedCircuitBreaker` per §3.3 with injectable `clock` (`time.monotonic`), per-key `(state, failure_count, opened_until, probe_in_flight, generation)`, `HALF_OPEN` + `probe_in_flight=False` re-probe promotion, stale-generation ignore rules, `try_acquire`, `record_success`, `record_failure`, `release_probe`, `get_state`.
2. **`hemdov/infrastructure/config/__init__.py`:**
   - Add `EXECUTION_ENGINE`, `LLM_PROFILES_PATH`, `LLM_DEFAULT_PROFILE`, `PERSISTENCE_TIMEOUT_SECONDS`, `INFERENCE_BREAKER_MAX_FAILURES`, `INFERENCE_BREAKER_COOLDOWN_SECONDS` with defaults per §3.6.
3. **`hemdov/infrastructure/llm/profile_loader.py`:**
   - Define frozen `TransportPolicy(connect_timeout=10.0, read_timeout=60.0, write_timeout=10.0, pool_timeout=5.0, max_retries=0, follow_redirects=False, trust_env=False)` (enforcing `max_retries == 0`, `follow_redirects is False`, `trust_env is False`).
   - Define `ProviderProfileConfig` (includes `available: bool`, internal `api_key_env_fallbacks: tuple[str, ...]`, masks `api_key`, `proxy_url`, and `extra_body` values in `__repr__`) and `LoadedProfiles(default_profile_id, profiles)`.
   - Implement pure/idempotent `load_profiles(settings: Settings) -> LoadedProfiles` enforcing all 9 fail-closed config checks, safe Pydantic `ValidationError` formatting (`loc`/`type` only), `model_fields_set` `LLM_BASE_URL` precedence, single-profile synthesis defaults (`api_key_env_fallbacks=("LLM_API_KEY",)` for OpenAI synthesis only), and `HEMDOV_DISABLE_DOTENV=1`-compliant secret resolution.
4. **`hemdov/infrastructure/llm/transport.py`, `openai_compatible_adapter.py`, `ollama_adapter.py`:**
   - Put shared `build_httpx_client(policy, *, proxy_url=None, transport=None)` (**mutually exclusive `transport` vs `proxy`** per §3.0), single-shot POST, and exact 7-class status/exception mapping in `transport.py`.
   - Implement `OpenAICompatibleAdapter` and `OllamaAdapter` conforming to `StructuredLLMPort` (§3.0 exact `effective_max_tokens` validation, wire payloads, headers, response parsing, token extraction, `aclose()`), accepting optional `transport: httpx.AsyncBaseTransport | None = None`.
5. **`hemdov/infrastructure/llm/provider_registry.py`:**
   - Implement `ProviderRegistry` conforming to `LLMRegistryPort` (§3.0): retains ALL configured `ProfileSummary` metadata (including `available=False`), accepts optional `transport_factory: Callable[[ProviderProfileConfig], httpx.AsyncBaseTransport | None] | None = None` test seam, builds adapters only for `available=True` profiles, tracks `default_profile_id`, `has_profile`, `get_default_summary`, `get_adapter` (`None` when known but unavailable; `KeyError` when unknown), `list_profiles`, `is_default_available`, `is_any_available`, and `aclose()`.
6. **Unit tests (`tests/test_keyed_circuit_breaker.py`, `tests/test_profile_loader.py`, `tests/test_openai_compatible_adapter.py`, `tests/test_ollama_adapter.py`):**
   - `test_keyed_circuit_breaker.py`: monotonic clock transitions, single-probe half-open concurrency (`asyncio.gather` of 10 callers -> 1 probe, 9 denied), probe failure immediate reopen, probe success close, `OPEN -> HALF_OPEN -> release_probe -> next caller becomes probe -> success closes`, stale pre-open `is_probe=False` success/failure ignored in `OPEN`/`HALF_OPEN`, independent keys.
   - `test_profile_loader.py`: inline secret rejected **and secret absent from `ProfileConfigError` text/logs**, nested `extra_body={"nested": {"api_key": "sk-" + "synthetic-nested"}}` and `extra_body={"auth": "Bearer " + "synthetic-tok"}` rejected without leaking secrets, synthesized Ollama (`api_key_env=None`) has `available=True` and receives an `OllamaAdapter` in `ProviderRegistry`, loopback `openai_compatible` with `api_key_env=None` has `available=True`, `protocol="ollama"` with `api_key_env="OLLAMA_KEY"` raises `ProfileConfigError`, non-loopback `http://` rejected, loopback `http://127.0.0.1`/`localhost` allowed, embedded `base_url` AND `proxy_url` creds rejected (and redacted in `repr`), `strict_deepseek_policy` rejected in JSON, DeepSeek `supports_json_mode=False` and non-canonical URL/model rejected, provider/protocol mismatches rejected, reserved `extra_body` keys (incl. `"thinking"` under DeepSeek and `"format"`/`"options"` under Ollama) rejected, invalid/duplicate IDs rejected, missing default profile rejected, `LLM_BASE_URL` default `"http://localhost:11434"` NOT inherited by `deepseek`/`openai` when absent from `model_fields_set` (and honored when explicitly set), OpenAI single-profile `LLM_API_KEY` fallback works, arbitrary `api_key_env` resolved from `.env` when allowed and NEVER opens `.env` when `HEMDOV_DISABLE_DOTENV=1`, missing key marks profile unavailable without aborting startup (safe log fields only), native `anthropic`/`gemini` without `LLM_PROFILES_PATH` raises `ProfileConfigError`.
   - `test_openai_compatible_adapter.py`: `httpx.MockTransport` asserting single POST (`len(calls) == 1`) on success (`response_format={"type":"json_object"}`, `thinking={"type":"disabled"}`, no `tools`, exact URL `https://api.deepseek.com/chat/completions`, `n=1`, `max_tokens=2000`), keyless loopback profile omits `Authorization` header, proxy-plus-`MockTransport` regression (`proxy_url="http://127.0.0.1:1"` + `MockTransport` hits ONLY `MockTransport` with zero real socket attempts), strict `max_tokens` (`bool`/`0`/`2001` rejected before HTTP), token usage extraction (ignoring `bool`), all 7 `UpstreamLLMError` classes (`401`, `402`, `429`, `503`, `302`, `500`, `ReadTimeout`, `ConnectError`, wrong choice count, `finish_reason="length"`, empty content, non-JSON body), zero secret/provider-message leakage.
   - `test_ollama_adapter.py`: `httpx.MockTransport` asserting POST to `/api/chat` with `stream=False`, `format="json"`, `options.num_predict`, `done=True`/`done_reason="stop"`, token usage extraction, `done_reason="length"` -> `LLMIncompleteResponseError`, `ConnectError` -> `LLMUpstreamUnavailableError`, `ReadTimeout` -> `LLMUpstreamTimeoutError`, `len(calls) == 1`.

---

### Sub-Phase 2D — API Composition Root, Capabilities Endpoint & Integration Tests

1. **`api/capabilities_api.py` (new):**
   - `router = APIRouter(prefix="/api/v1", tags=["capabilities"])`.
   - `@router.get("/capabilities")` implements §3.3 exact Capabilities Resolution Table across `dspy`, `direct` with `registry is None`, and `direct` with `registry` loaded.
2. **`api/launcher.py`:**
   - Keep `validate_server_binding(settings)` and `--print-resolved-config` JSON output **100% unchanged**.
   - Add `validate_engine_startup(settings: Settings) -> None` (no-op for `"dspy"`, calls `load_profiles(settings)` for `"direct"`), invoked in `main()` right after `validate_server_binding(settings)`.
3. **`api/main.py`:**
   - Include `capabilities_router` and add `"capabilities": "/api/v1/capabilities"` to `/` root `endpoints` dict (preserves `tests/test_api_integration.py:317-326`).
   - Initialize `app.state.execution_engine = settings.EXECUTION_ENGINE`, `app.state.provider_registry = None`, `app.state.inference_circuit_breaker = None`, `app.state.persistence_circuit_breaker = None`, `app.state.improve_prompt_use_case = None`, `app.state.direct_transport_factory = None` at app creation.
   - Branch `lifespan` on `settings.EXECUTION_ENGINE` per §3.6 (keeping `SQLiteMetricsRepository` registration shared OUTSIDE the branch; assigning all 5 `app.state` fields + `legacy_available`; in `"direct"` mode never calling `dspy.settings.configure`, keeping `lm = None`, passing `resolve_direct_prompt_repository`, `sqlite_enabled=settings.SQLITE_ENABLED`, `metrics_calculator=_metrics_calculator`, `direct_transport_factory`; nested `try/finally` guaranteeing `container.shutdown()` runs even if `registry.aclose()` raises).
   - Keep normal `GET /health` exact 7-key contract (`settings` in `dspy` mode; `registry.get_default_summary()` fallback `settings` in `direct` mode); `?simulate=degraded` retains its existing 8th key `degradation_flags`.
4. **`api/prompt_improver_api.py`:**
   - Delegate `normalize_framework_for_history`, `_classify_intent`, and `_generate_stable_prompt_id` to `hemdov/domain/services/prompt_response_helpers.py` (keeping existing function names as wrappers).
   - Add dedicated `async def resolve_direct_prompt_repository(settings: Settings) -> PromptRepository | None` (no legacy `_circuit_breaker`).
   - Add `@field_validator("idea")` rejecting whitespace-only `idea` (`not v.strip()`).
   - Add optional `profile: str | None = Field(default=None, max_length=64)` + non-blank validator to `ImprovePromptRequest`.
   - Use `getattr(request.app.state, "execution_engine", settings.EXECUTION_ENGINE)` as the single source of truth for routing in `improve_prompt`.
   - Implement exact §3.3 6-step precedence in `improve_prompt`, catching `InferenceCircuitOpenError` **before** `UpstreamLLMError` (returning `503` + `Retry-After: str(max(1, math.ceil(e.retry_after_seconds or 1.0)))`), `UnknownProfileError -> 400`, `ProfileUnavailableError -> 503`, `UpstreamLLMError -> e.http_status`, and returning early in `direct` mode (never calling `_save_history_async` or touching `dspy`'s single `asyncio.wait_for` call pinned by `tests/test_prompt_improver_api_exception_handling.py:143-161`).
   - Keep plain `RuntimeError` uncaught on `dspy` path (`tests/test_api_integration.py:499-525`, `tests/test_prompt_improver_api_exception_handling.py:257-269`).
   - Expand `_save_history_async` (`dspy` path) I/O catch to `(ConnectionError, OSError, TimeoutError, sqlite3.Error, PersistenceOperationError)`.
5. **Integration tests (`tests/test_api_integration.py`, `tests/test_direct_engine_api.py`):**
   - `tests/test_api_integration.py`: add 5-space whitespace `idea` (`"     "`) test asserting HTTP `400` before strategy invocation, and SQLite `sqlite3.OperationalError` test on `_save_history_async` asserting persistence breaker records failure.
   - `tests/test_direct_engine_api.py` (fixture `finally:` restores ALL mutated globals/`app.state`: `api.main.lm`, `api.main.settings` attrs, `legacy_available`, `execution_engine`, `provider_registry`, `inference_circuit_breaker`, `persistence_circuit_breaker`, `improve_prompt_use_case`, `direct_transport_factory`, plus `limiter.reset()` in setup and teardown; isolated repo; `app.state.direct_transport_factory` injecting `httpx.MockTransport`):
     - `EXECUTION_ENGINE="direct"` lifespan test confirming `dspy.settings.configure` is NOT called, `api.main.lm is None`, `container.get(SQLiteMetricsRepository)` works, and shutdown invokes `registry.aclose()` + container cleanup.
     - Lifespan shutdown test where `registry.aclose` raises and `container.shutdown` is still awaited.
     - `api.launcher.validate_engine_startup` tests: invalid `LLM_PROFILES_PATH` raises `ProfileConfigError` under `EXECUTION_ENGINE="direct"` (before uvicorn binds), while `EXECUTION_ENGINE="dspy"` is a no-op.
     - Multi-profile capabilities test: default profile unavailable (`legacy_available=False`, `default_profile_available=False`) while secondary profile is ready (`any_profile_available=True`), normal `/health` keeps exact 7 keys with unavailable default profile's `provider`/`model`, explicit secondary `profile` returns `200`, omitted `profile` returns `503`, unknown `profile` returns `400 unknown_profile` even when ALL profiles unavailable.
     - `direct` mode with `registry is None` returns `503` for both omitted and explicit `profile`, and `/api/v1/capabilities` returns `default_profile: null, profiles: []`.
     - `mode: "nlac"` + `profile: "any"` returns `400 profile_not_allowed`; `mode: "nlac"` without `profile` returns `200` even when all profiles unavailable and breaker open.
     - Inference breaker `OPEN` returns `503 llm_unavailable` + `Retry-After` header, `/health.status` stays `"healthy"`, and `/api/v1/capabilities` reports `circuit_state: "open"`.
     - Inference breaker `HALF_OPEN` single-probe contention (hold the active probe inside `httpx.MockTransport` with an `asyncio.Event` while firing a concurrent second request) returns `503 llm_unavailable` + `Retry-After` header for the contending request, `/health.status` stays `"healthy"`, and `/api/v1/capabilities` reports `circuit_state: "half_open"`.
     - Legacy `_circuit_breaker` open while direct persistence succeeds (`persistence_failed == False`).
     - Persistence timeout / `PersistenceOperationError` in `direct` mode returns HTTP `200` with `degradation_flags.persistence_failed == True` and inference breaker stays `"closed"`.
     - `dspy` mode `/api/v1/capabilities` tested with Ollama default (`protocol: "dspy_legacy"`, `circuit_state: "closed"`); `profile: "unknown"` returns `400` before `503`.

---

### Phase 2 Verification Commands (Fail-Fast Exit Gate)

```bash
set -euo pipefail
cd /Users/felipe_gonzalez/Developer/raycast_ext

# 1. Dependency lockfile hygiene (strict — no || true; confirm litellm/openai/pydantic-settings unchanged vs immutable baseline 351ab7b4d22d817db035998dae08b94c73111538)
uv lock --check
.venv/bin/python -c '
import subprocess, tomllib
def pins(raw: bytes) -> dict[str, str]:
    data = tomllib.loads(raw.decode())
    return {p["name"]: p["version"] for p in data["package"] if p["name"] in {"litellm", "openai", "pydantic-settings"}}
base = pins(subprocess.check_output(["git", "show", "351ab7b4d22d817db035998dae08b94c73111538:uv.lock"]))
with open("uv.lock", "rb") as f:
    curr = pins(f.read())
assert base == curr, f"Unintended lockfile bump: {base} -> {curr}"
print("LOCK_PINS_UNCHANGED", curr)
'
.venv/bin/python -c 'import httpx; assert tuple(int(x) for x in httpx.__version__.split(".")[:2]) >= (0, 27)'

# 2. Offline backend suite (30 targets; HEMDOV_DISABLE_DOTENV=1 ensures zero .env dependence)
HEMDOV_DISABLE_DOTENV=1 .venv/bin/pytest -W error::RuntimeWarning \
  tests/test_domain_purity.py \
  tests/test_security_config.py \
  tests/test_legacy_readiness_guard.py \
  tests/test_deepseek_strict_route.py \
  tests/test_deepseek_flash_alias.py \
  tests/test_deepseek_flash_pricing.py \
  tests/test_prompt_artifact.py \
  tests/test_prompt_response_helpers.py \
  tests/test_keyed_circuit_breaker.py \
  tests/test_profile_loader.py \
  tests/test_openai_compatible_adapter.py \
  tests/test_ollama_adapter.py \
  tests/test_improve_prompt_use_case.py \
  tests/test_direct_engine_api.py \
  tests/test_prompt_improver_api_exception_handling.py \
  tests/test_api_integration.py \
  tests/test_dataset_parameterized.py \
  tests/test_circuit_breaker.py \
  tests/test_helper_functions.py \
  tests/test_prompt_history_framework_normalization.py \
  tests/test_sqlite_repository_exception_handling.py \
  tests/test_sqlite_prompt_repository.py \
  tests/test_request_id_middleware.py \
  tests/test_exception_utils.py \
  tests/test_prompt_history_api.py \
  tests/test_prompt_history_validation.py \
  tests/test_quality_gates_api.py \
  tests/test_strategy_selector.py \
  tests/test_strategy_selector_exception_handling.py \
  tests/test_strategies/ \
  -q

# 3. Dashboard regression gate (read-only — zero dashboard edits expected)
make ray-check
(
  cd dashboard
  npm run test
  npx tsc --noEmit -p tsconfig.json
  SHOW_CFG=$(npx tsc --showConfig -p tsconfig.test.json)
  grep -Fq 'constants.test.ts' <<< "$SHOW_CFG"
  npx tsc --noEmit -p tsconfig.test.json
  npm run lint
)

# 4. Default execution engine guard (declared field default AND effective offline value must remain "dspy")
HEMDOV_DISABLE_DOTENV=1 .venv/bin/python -c \
  'from hemdov.infrastructure.config import Settings; assert Settings.model_fields["EXECUTION_ENGINE"].default == "dspy"; assert Settings().EXECUTION_ENGINE == "dspy"'
```

**Exit gate:** `uv lock --check` exits `0` with `litellm`/`openai`/`pydantic-settings` versions unchanged in `uv.lock`; zero pytest failures or `RuntimeWarning`s across all **30** listed test targets (`-W error::RuntimeWarning`); `tests/test_domain_purity.py` passes for both `hemdov/domain/` (unchanged exemptions) and `hemdov/application/` (strict allowlist, zero exemptions); `tests/test_security_config.py` passes completely; all dashboard Vitest, prod/test `tsc`, and `npm run lint` (`ray lint`) checks exit `0`; default `EXECUTION_ENGINE` remains `"dspy"`.
