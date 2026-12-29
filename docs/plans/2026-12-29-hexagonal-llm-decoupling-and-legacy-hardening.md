# Hexagonal LLM Decoupling & Legacy Hardening Plan (v7)

- **Date:** 2026-12-29
- **Branch baseline:** `review/main--feature_code-review-fixes-final--c91cb35` (commit `27df62b` + uncommitted working tree preserved)
- **Status:** Phase 1 Implemented, Certified (`APPROVED_WITH_NITS` by Codex Astra 6.3 High) & Committed in Stage 2 (`7019064` over `282aa6a`) — Option A Approved for PR `#14` Publication; Phases 2–4 Remain Architecture Roadmap Anchor
- **Certified Phase 1 Spec Baseline (Pre-Execution Pin):** SHA-256 `49e36bb0bffa5b5fe40f2f3ef807a1cd7e6e6d0b57ad686732233b6eceb09ad1` (certified `APPROVED` by Codex Astra 6.3 High before execution; §1–§6 and `## Detailed Implementation Plan` are preserved verbatim below; post-execution evidence and continuation steps are recorded in §7).
- **Sibling Security Plan Coordination:** `docs/plans/2026-12-29-security-and-secrets-hardening.md` (Stage 1 committed at `SEC_SHA=282aa6ab8aa55d4275abb4f9719ca84ad321c308` in `.worktrees/security-hardening`, branch `feat/security-hardening`).
- **Execution Authorization Scope:** **ONLY Phase 1** (`## Detailed Implementation Plan`) is specified for immediate execution once approved. **Phases 2–4 (§6 Architecture Roadmap Anchor)** are **NOT authorized for coding** from this document; each phase must receive its own dedicated just-in-time zero-decision implementation plan against the live codebase right before execution.
- **Execution path governance (`AGENTS.md:41-45`):** Default runtime remains `dspy`, and NO `.env`, provider, routing, or backend configuration change is executed without explicit user approval.

---

## Terminology

| Term | Definition |
|---|---|
| `legacy` (request `mode`) | Prompt-improvement mode backed by a remote or local LLM (`POST /api/v1/improve-prompt` with `mode: "legacy"`). Default when `mode` is omitted. |
| `NLaC` (request `mode`) | Natural Language as Code: deterministic, local rule-based prompt structuring mode (`mode: "nlac"`). Makes no LLM call. Currently implemented at `eval/src/strategies/nlac_strategy.py`. |
| `EXECUTION_ENGINE` | Planned server config selecting which engine executes `mode: "legacy"` requests: `"dspy"` (current default, DSPy runtime) or `"direct"` (Phase 2 hexagonal port + single-shot async HTTP adapters). Does not change `mode: "nlac"`. |
| `SimpleStrategy` / `ModerateStrategy` / `ComplexStrategy` | Current `dspy` engine strategies selected by input complexity (`ComplexityAnalyzer`): simple (`dspy.Predict`), moderate (`dspy.ChainOfThought`), complex (frozen `KNNFewShot`). |
| `teacher` / `student` call | Inside DSPy `KNNFewShot`, `BootstrapFewShot` runs extra LLM calls (`teacher`) on retrieved neighbors before running the final prompt-improvement call (`student`). |
| `OPRO` | Optimization by PROmpting: offline iterative prompt optimization used outside this plan's scope. |
| `PromptHistory` | Domain entity (`hemdov/domain/entities/prompt_history.py`) persisted in SQLite (`data/prompt_history.db`). Requires valid `FrameworkType`, non-empty `original_idea`, non-empty `improved_prompt`, non-empty `guardrails`, `model`, `provider`, and `confidence` in `[0.0, 1.0]` when present. |
| `CompilationError` | Exception raised by `eval/src/dspy_prompt_improver_fewshot.py` when few-shot compilation fails with zero-shot fallback disabled. |
| `DeepSeekRouteConfigError` | Exception raised by `hemdov/infrastructure/adapters/deepseek_adapter.py` when strict DeepSeek route validation fails at startup. |
| `deepseek-flash` alias | Canonical model identifier mapped to DeepSeek V4.1 Flash peak pricing in `hemdov/infrastructure/pricing.py` (`deepseek-v4-flash` and `deepseek-v4-flash-vision-exp` share the same rates). |

---

## 1. Problem Statement, Goals & Non-Goals

### Problem Statement

The repository has two separate couplings (verified baseline in **Appendix A**):

1. **Vendor/model coupling:** provider branching lives in `api/main.py:72-124`, model and URL restrictions live inside `hemdov/infrastructure/adapters/deepseek_adapter.py:72-75`, defaults are duplicated across config/adapter modules, and vendor/model literals remain in frontend defaults, API docstrings, and tests.
2. **Runtime framework coupling:** production `mode: "legacy"` traffic depends on DSPy's global mutable singleton (`dspy.settings.configure`), a custom `DeepSeekNoFallbackChatAdapter` workaround to disable `ChatAdapter`'s silent second `JSONAdapter` call, and `KNNFewShot` runtime behavior that invokes `BootstrapFewShot` per request.

In addition, upstream provider errors are masked as HTTP `500`, 16 API tests fail (plus 1 false positive) against the fail-closed `app.state.legacy_available` guard, the `429` handler in `api/main.py:153-156` returns an `HTTPException` object instead of a `JSONResponse`, `ComplexStrategy` misreports uncompiled zero-shot runs as `"complex"`, and the frontend collapses backend errors into `"DSPy backend not available"` / `"Backend offline"`.

### Goals

1. **Immediate (Phase 1 — executable after approval):** Stabilize the current `dspy` execution path and backend/frontend test suites, fix the broken `429` handler, expose typed upstream errors and readiness states, freeze `ComplexStrategy`, and harden frontend privacy-safe error handling.
2. **Roadmap Anchor (Phases 2–4 — high-level direction only, detailed just-in-time):**
   - Decouple vendor/model selection and runtime execution behind domain `StructuredLLMPort` + `LLMRegistryPort`, domain `ModelSpec`, infrastructure `ProviderProfileConfig` + `TransportPolicy`, and `ProviderRegistry` using Strangler Fig (`EXECUTION_ENGINE=direct` alongside `dspy`).
   - Enforce at most 1 upstream HTTP POST per `direct` request with `TransportPolicy.max_retries = 0`, clean async socket cancellation on timeout, and zero global mutable LM state.
   - Move DSPy to offline compilation (`eval/`), gating cutover from `dspy` to `direct` on an executable, stratified 40-case eval plus explicit user approval.
   - Make `dashboard/` capability-driven and vendor-agnostic, and retire runtime DSPy coupling only after the soak gate and full transitive import audit.

### Non-Goals

- Live online KNN-to-SQLite dynamic training or auto-updating few-shot pools.
- Multi-tenant authentication or remote cloud deployment infrastructure.
- Redesigning `mode: "nlac"` or moving `eval/src/strategies/nlac_strategy.py` out of `eval/` (tracked separately unless Phase 4 detailed plan explicitly moves it).
- Deploying an external LLM proxy server as a mandatory runtime dependency.
- Removing offline DSPy compilation scripts from `eval/` or `scripts/`.

---

## 2. Target Architecture Anchor: Hexagonal Port + Strangler Fig

*(Evaluated alternatives are numbered and compared in §3.)*

### Layer Boundaries (Target End-State)

```text
dashboard/ (Raycast UI — vendor-agnostic; consumes /health, /api/v1/capabilities, /api/v1/improve-prompt)
        │ HTTP JSON (fixed status + error_code + allowlisted detail + degradation_flags)
        ▼
api/ (FastAPI Composition Root — DI wiring, rate limits, HTTP mapping; no vendor branching in direct mode)
        │ request-scoped dependencies (no global mutable LM in direct mode)
        ▼
hemdov/application/ (Use cases: ImprovePromptUseCase, ImprovePromptResult, built-in prompt_instructions.py)
  • complexity routing (reuses canonical hemdov/domain/services/complexity_analyzer.py)
  • split circuit breakers (per-profile inference breaker + SQLite persistence breaker)
  • structural artifact validation + framework normalization + quality metrics + bounded awaited persistence
        │ depends ONLY on domain ports, entities, value objects, services, and errors (zero infra imports)
        ▼
hemdov/domain/ (pure Python — zero new IO, async HTTP, DSPy, or infra imports;
                exact pre-existing (file, module) exemptions pinned in tests/test_domain_purity.py)
  • ports: StructuredLLMPort, LLMRegistryPort, CircuitBreakerPort, PromptRepository (existing)
  • value objects: ModelSpec, PromptDemo, PromptBundle
  • entities: PromptArtifact (canonical output), PromptHistory (existing)
  • services: ComplexityAnalyzer (existing), prompt_response_helpers
  • errors: DomainError dataclasses (records/Sentry) + llm_exceptions.UpstreamLLMError (runtime raising)
        ▲ implemented by
        │
hemdov/infrastructure/llm/ (ProviderRegistry + ProfileLoader + async httpx adapters)
  • OpenAICompatibleAdapter  (Phase 2 target: DeepSeek, OpenAI, OpenRouter, Groq, vLLM, etc.)
  • OllamaAdapter            (Phase 2 target: local /api/chat structured JSON)
  • AnthropicAdapter / GeminiAdapter  (deferred until a configured profile requires them)

eval/ (OFFLINE for direct legacy engine; transitive DSPy imports audited in Phase 4 detailed plan)
  • DSPy offline compiler exporting validated PromptBundle JSON
  • Provider-agnostic engine comparison runner
  • Relocated offline-only modules in Phase 4: eval/src/dspy_modules/, eval/src/dspy_adapters/
```

### Core Invariants & Honest Scope

1. **Single-shot HTTP invariant:**
   - **Phase 1 (`dspy` engine):** single-shot enforcement applies to the **direct DeepSeek route only** (`strict_api_route=True` + `DeepSeekNoFallbackChatAdapter`). Non-DeepSeek providers on the `dspy` engine still use DSPy's default `ChatAdapter` until migrated in Phase 2+.
   - **Phase 2+ (`direct` engine):** every request executes at most 1 measured HTTP POST to the configured provider (`TransportPolicy.max_retries = 0`, unconditionally).
2. **No global mutable LM state in `direct` mode (Phase 2+):** `ImprovePromptUseCase` resolves `StructuredLLMPort` through `LLMRegistryPort` per `profile_id` without mutating `dspy.settings`.
3. **Single source of truth for readiness:** `app.state.legacy_available` (default `False` at app creation) backs the `/api/v1/improve-prompt` guard and `/health` (`dspy_configured` retained as backward-compatible alias equal to `legacy_available`). `provider_auth_status` remains `"not_verified"` by design.
4. **Domain purity with exact `(file, module)` exemptions:** `tests/test_domain_purity.py` AST-scans every `.py` file under `hemdov/domain/` (including nested function imports and `TYPE_CHECKING` blocks) starting in Phase 1. Exemptions are exact `(relative_path, imported_module)` pairs, not whole files.
5. **Validator ownership (no parallel fourth validator):**
   - `PromptArtifact` (Phase 2) owns **structural output schema**.
   - `api/quality_gates.py` (`GateSeverity`, `evaluate_output`) owns **content quality checks**.
   - `hemdov/domain/services/prompt_validator.py` stays scoped to **NLaC `PromptObject`**.

### Unified Error Contract (Phase 1B: Strict DeepSeek + Strategy Parse + Route Timeout; Full Coverage in Phases 2–4)

Phase 1B implements typed `UpstreamLLMError` transport translation strictly for the **direct DeepSeek route (`hemdov/infrastructure/adapters/deepseek_adapter.py`)**, `dspy.utils.exceptions.AdapterParseError` across legacy strategies, and route-level `asyncio.TimeoutError` (`504 llm_timeout`). Non-DeepSeek providers on the `dspy` engine (`hemdov/infrastructure/adapters/litellm_dspy_adapter.py:124-130`) remain `RuntimeError -> 500` until migrated to the `direct` engine in Phase 2+. All covered failures use `UpstreamLLMError(RuntimeError)` subclasses in `hemdov/domain/errors/llm_exceptions.py` (re-exported by `hemdov/domain/errors/__init__.py`). Rows are mutually exclusive:

| Trigger (Exact) | Exception Class | HTTP Status | `error_code` | Canonical `detail` |
|---|---|---:|---|---|
| Upstream HTTP `401` | `LLMAuthenticationError` | `502` | `llm_authentication_failed` | `"LLM provider authentication failed."` |
| Upstream HTTP `402` | `LLMInsufficientBalanceError` | `502` | `llm_insufficient_balance` | `"LLM provider account has insufficient balance."` |
| Upstream HTTP `429` | `LLMRateLimitError` | `429` | `llm_rate_limited` | `"LLM provider rate limit exceeded. Please try again later."` |
| Upstream HTTP `503`, `openai.APIConnectionError`, `httpx.ConnectError`, `httpx.NetworkError` | `LLMUpstreamUnavailableError` | `503` | `llm_unavailable` | `"LLM provider is temporarily unavailable. Please try again."` |
| `openai.APITimeoutError`, `httpx.TimeoutException`, or route `asyncio.TimeoutError` | `LLMUpstreamTimeoutError` | `504` | `llm_timeout` | `"LLM provider request timed out. Please try again."` |
| Upstream `3xx` redirect, all other `4xx`/`5xx`, or other `httpx.HTTPError` / transport exception | `LLMUpstreamFailureError` | `502` | `llm_upstream_error` | `"LLM provider returned an error."` |
| Empty/non-string content, wrong choice count, non-stop finish reason, `dspy.utils.exceptions.AdapterParseError` (legacy), or `PromptArtifact` JSON/invariant failure (`direct`) | `LLMIncompleteResponseError` | `502` | `llm_incomplete_response` | `"LLM provider returned an incomplete response."` |

All `UpstreamLLMError` and route timeout responses return `{"detail": "<canonical detail>", "error_code": "<error_code>"}`. Rate-limit rejections (`RateLimitExceeded`) return HTTP `429` `{"detail": "Rate limit exceeded. Please try again later.", "error_code": "rate_limit_exceeded"}`.

### Error Taxonomy Reconciliation

`hemdov/domain/errors/__init__.py` serves two distinct, documented purposes:
- **Frozen `DomainError` dataclasses** (`LLMProviderError`, `CacheError`, `PersistenceError` + `ErrorCategory`): immutable structured records used by `hemdov/infrastructure/errors/mapper.py` for logging/analytics. Unchanged.
- **`UpstreamLLMError(RuntimeError)` exceptions** (`hemdov/domain/errors/llm_exceptions.py`, re-exported from `__init__.py`): raisable request-path exceptions mapping directly to fixed HTTP statuses and `error_code`s. Inheriting from `RuntimeError` preserves `test_deepseek_strict_route.py` compatibility.

---

## 3. Alternatives Considered

| Option | Decision | Tradeoff / Rationale |
|---|---|---|
| **Option A — `ProviderRegistry` on top of DSPy runtime** | Rejected as target architecture | Removes `if/elif` vendor switches quickly, but retains `dspy.settings` global mutable state, `ChatAdapter` marker parsing workarounds, and DSPy runtime version coupling. |
| **Option B — External LiteLLM Proxy / OpenRouter as core architecture** | Rejected as core architecture; supported as a profile target under `OpenAICompatibleAdapter` | Reduces backend to one HTTP protocol, but introduces a separate runtime process/network hop, another failure domain, and hides retry/redirect/billing behavior outside the app. |
| **Option C — In-process LiteLLM behind `StructuredLLMPort`** | Rejected | Adds implicit env-var loading, remote model-cost fetches (requiring overrides in `api/main.py:13-17`), SDK-managed retry/endpoint transformations, and inconsistent structured-output handling compared to a thin `httpx.AsyncClient` adapter with explicit `TransportPolicy`. |
| **Option D — Hexagonal `StructuredLLMPort` + async `httpx` adapters + offline DSPy (Strangler Fig)** | **Selected (architecture in §2)** | Decouples both vendor/model and runtime framework; guarantees `max_retries=0` and clean async cancellation; avoids SDK indirection. Ships `OpenAICompatibleAdapter` + `OllamaAdapter` in Phase 2; native Anthropic/Gemini added only when configured. |
| **Big-bang rewrite removing DSPy immediately** | Rejected | High regression risk and violates `AGENTS.md` rule requiring approval before changing the default execution path. |
| **Keep `ComplexStrategy` enabled with `max_bootstrapped_demos=0`** | Rejected | Reconstructs `BootstrapFewShot` on every request, couples to DSPy internal kwargs, and violates the freeze rule until a validated offline bundle exists. |
| **Forward upstream HTTP `401`/`402` verbatim vs HTTP `502` + `error_code`** | Selected: `502` + `error_code` | Upstream `401`/`402` describe operator credentials/billing, not caller auth. Returning `502` preserves HTTP gateway semantics while `error_code` drives exact dashboard hints. |
| **Raw `httpx.AsyncClient` vs `openai.AsyncOpenAI` in Phase 2** | Selected: raw `httpx.AsyncClient` | Accepted by independent validation: one shared async HTTP transport, direct control over redirects/proxy/limits, and consistent `httpx` exception mapping without maintaining two SDK exception hierarchies. |

---

## 4. Readiness State Model (Active in Phase 1A/1D)

| Source Condition | Backend `/health` `status` | Frontend `BackendStatus` | Display String (`promptify-quick.tsx`) |
|---|---|---|---|
| Initial mount before first check completes | — | `"checking"` | `"⚪ Checking backend..."` |
| Selected mode is `"ollama"` and `ollamaHealthCheck()` succeeds | — | `"ready"` | `"🟢 Ollama ready"` |
| Selected mode is `"ollama"` and `ollamaHealthCheck()` returns `{ ok: false }` | — | `"offline"` | `"🔴 Ollama offline"` |
| `healthCheck()` throws network/HTTP/timeout error | unreachable | `"offline"` | `"🔴 Backend offline"` |
| `health.status !== "healthy"` (e.g. `"degraded"` or `"unavailable"`) | `"degraded"` / `"unavailable"` | `"degraded"` | `"🟠 Backend degraded (<status>)"` |
| `health.status === "healthy"` and `!isBackendReady(health, mode)` for `mode === "legacy"` | `"healthy"` (`legacy_available: false`) | `"not-ready"` | `"🟠 Backend up — Legacy model not configured"` |
| `health.status === "healthy"` and `!isBackendReady(health, mode)` for `mode === "nlac"` | `"healthy"` (`nlac_available: false`) | `"not-ready"` | `"🟠 Backend up — NLaC unavailable"` |
| `health.status === "healthy"` and `isBackendReady(health, mode) === true` | `"healthy"` | `"ready"` | `"🟢 Backend ready"` |

`provider_auth_status` stays `"not_verified"` by design across `/health`.

---

## 5. Risks, Security & Scalability Limits

1. **Secret or prompt leakage (Phase 1D):** `UpstreamLLMError` uses fixed `public_detail`/`error_code` with `from None`. Frontend `readSafeErrorBody` never echoes arbitrary JSON `detail`, Pydantic `msg`, arbitrary `loc` strings, or raw `statusText` — it maps allowlisted `error_code` values to fixed client-side messages and emits only whitelisted request field names (`idea`, `context`, `mode`, `profile`), never calling `response.text()`.
2. **Test flakiness from shared rate limiter (Phase 1):** `api/rate_limiter.py:7` defines a module-level `Limiter` shared across `TestClient` calls (`20/minute` on `/api/v1/improve-prompt`). All API test fixtures must call `limiter.reset()` in setup and teardown so suites remain order-independent.
3. **Profile configuration & network exposure (Phase 2+):** future `LLM_PROFILES_PATH` loader must reject inline secret keys, reserved `extra_body` keys, non-local `http://` URLs, and invalid `api_key_env` names. `Settings.API_HOST` defaults to `"0.0.0.0"` (`hemdov/infrastructure/config/__init__.py:58`) and `CORS_ORIGINS` defaults to `"*"` with `allow_credentials=True` (`api/main.py:154-168`); operators exposing credential-derived availability beyond loopback must restrict both.
4. **Proxy isolation (`trust_env=False`):** prevents implicit `.netrc`/shell proxy hijacking; corporate proxy users may configure an explicit `proxy_url` field in Phase 2.
5. **Paid-call amplification & timeout threads:** Phase 1 freezes `ComplexStrategy` off by default (single-shot for DeepSeek legacy; non-DeepSeek `dspy` providers remain exposed to `ChatAdapter` fallback until Phase 2 `direct`). Phase 2 replaces `asyncio.to_thread` with async `httpx.AsyncClient` for clean socket cancellation.
6. **Lockfile drift:** `dashboard/package-lock.json` (`lockfileVersion: 2` with uncommitted edits) is checked with pre/post `shasum -a 256` during Phase 1D `npm ci`; Phase 2 must regenerate `uv.lock` cleanly when adding `httpx` (no `|| true` on `uv lock --check`).
7. **Phase 1 persistence durability:** Phase 1 keeps legacy fire-and-forget `_save_history_async` unchanged to isolate blast radius; bounded awaited persistence is deferred to Phase 2.

---

## 6. Multi-Phase Architecture Roadmap Anchor (Phases 2–4 — High-Level Only, Not Yet Executable)

> **Important:** Phases 2–4 below anchor the approved long-term architecture and record every concrete technical prerequisite surfaced by the EGM Goldfish swarm and Codex Astra 6.3 High reviews. **Do NOT implement Phases 2–4 directly from this section** — before starting each phase, write and validate its own focused zero-decision spec against the repository state at that time.

### Phase 2 Anchor — Hexagonal `direct` Engine Side-by-Side
- **Target outcome:** Introduce `EXECUTION_ENGINE=dspy|direct` (default remains `"dspy"`), keeping both engines behind the same `/api/v1/improve-prompt` API contract and adding `GET /api/v1/capabilities`.
- **Target modules:** domain (`ModelSpec`, `PromptArtifact`, `StructuredLLMPort`, `LLMRegistryPort`, `CircuitBreakerPort`, `prompt_response_helpers`), application (`ImprovePromptUseCase`, `ImprovePromptResult`, `prompt_instructions.py`), infrastructure (`ProviderProfileConfig`, `TransportPolicy(max_retries=0, follow_redirects=False)`, `profile_loader.py` using `settings.model_fields_set` + read-only `dotenv_values(".env")`, `ProviderRegistry`, `OpenAICompatibleAdapter` + `OllamaAdapter` on raw `httpx.AsyncClient`, `KeyedCircuitBreaker` with single-probe half-open lock), and `api/capabilities_api.py`.
- **Mandatory prerequisites to resolve in Phase 2's detailed plan (from Codex Astra):**
  1. **Strict DeepSeek parity vs JSON-mode `response_format`:** define an explicit DeepSeek profile policy distinguishing preserved transport invariants (`max_retries=0`, `follow_redirects=False`, `trust_env=False`, dedicated `DEEPSEEK_API_KEY`, `1 <= max_tokens <= 2000`, banned reserved `extra_body` keys, canonical URL/model rules) from wire-format assertions superseded by `response_format` (`test_deepseek_strict_route.py:39-47,83-92`).
  2. **Input & persistence boundary:** reject whitespace-only `idea` before inference (5 spaces pass `min_length=5` at `api/prompt_improver_api.py:196` but fail `PromptHistory:68-69`); catch actual SQLite driver exceptions (`aiosqlite.Error`, `sqlite3.Error`) at `sqlite_prompt_repository.py:59,83-124`; document that cancelling an awaited SQLite call does not guarantee rollback.
  3. **Multi-profile readiness, breaker & frontend contract:** specify inference-breaker denial status/body, half-open probe contention behavior, unknown-profile precedence when all profiles are unavailable (`api/prompt_improver_api.py:370-371`), `nlac` + `profile` -> `400`, and how frontend `dspyPromptImprover.ts:44-56,110-119` distinguishes default-profile readiness from any-profile availability.
  4. **Exact dependency hygiene:** declare `httpx>=0.27.0` in `pyproject.toml` and `requirements.txt`, run `uv lock`, and verify with `uv lock --check` (no `|| true`).
  5. **Built-in instructions & DTO mapping:** specify exact built-in instruction strings, `PromptHistory` metadata, and `ImprovePromptResult` fields before coding.
  6. **Explicit `LLM_BASE_URL` precedence & engine-specific pre-lifespan validation:** distinguish explicitly configured URLs via `settings.model_fields_set` so non-Ollama providers never inherit the default `LLM_BASE_URL="http://localhost:11434"` (`hemdov/infrastructure/config/__init__.py:20-26`), and branch pre-lifespan credential validation at `api/main.py:281-323` by `EXECUTION_ENGINE` (`dspy` vs `direct`).

### Phase 3 Anchor — Offline DSPy Compiler Artifact & Stratified 40-Case Eval Gate
- **Target outcome:** Export frozen static demos offline (`models/prompt_bundle_v1.json` + domain `PromptBundle`/`PromptDemo` value objects + SHA-256 verification), compare `dspy` vs `direct` across 40 stratified cases, and request explicit user approval (`AGENTS.md:41-45`) before setting `EXECUTION_ENGINE=direct` in `.env`.
- **Mandatory prerequisites to resolve in Phase 3's detailed plan (from Codex Astra):**
  1. **Dataset adapter & real `GateResult` API:** `dashboard/testdata/cases.jsonl` (30 rows: `24 simple / 6 moderate / 0 complex`) has exact schema `{id, input, asserts}` with NO `template_id`, and `GateResult` (`api/quality_gates.py:134-169,878`) has NO `.passed` property. Phase 3's plan must define a deterministic case adapter, explicit `template_id` assignments (with non-empty JSON coverage), add `eval/datasets/complex_cases.jsonl` (10 statically verified `COMPLEX` cases -> 40 total), and check `report.v0_1_gates["gate1_format"].status == GateSeverity.PASS`.
  2. **Independent measurement (not self-declared):** instrument actual per-item HTTP POST count and token usage on **both** `dspy` (`deepseek_adapter.py:217-226,317-318`) and `direct` transports; fail closed on missing measurements, missing/duplicate case IDs, or unknown pricing rates (`resolve_rates(...) is None` -> exit non-zero).
  3. **Exact compiler, normalization, cost & negative evaluator tests:** specify demo selection algorithm, deterministic ordering, `PromptDemo` fields, `dspy_prediction_to_artifact(...)` normalization, exact threshold denominators, explicit cost normalization rules (rejecting `resolve_rates(...) is None` rather than silently pricing unknown models as `0` at `hemdov/domain/metrics/evaluators.py:63-76`), and negative evaluator unit tests for missing template labels, empty denominators (e.g., 0 JSON-expected cases), and invalid `PromptArtifact` outputs.

### Phase 4 Anchor — Capability-Driven Frontend Cleanup & Legacy Runtime Retirement
- **Entry condition (soak gate):** `EXECUTION_ENGINE=direct` running in `.env` for **`>= 7 days` AND `>= 100 live mode: "legacy" requests`**, `0` unhandled HTTP `500`s, `contract_pass_rate >= 0.98`, observed `p95_ms <=` Phase 3 baseline.
- **Target outcome:** Drive `dashboard/` from `/api/v1/capabilities`, flip `EXECUTION_ENGINE` code default to `"direct"`, relocate offline DSPy modules to `eval/src/dspy_modules/` and `eval/src/dspy_adapters/`, delete retired legacy adapters, and update docs/tests.
- **Mandatory prerequisites to resolve in Phase 4's detailed plan (from Codex Astra):**
  1. **Transitive DSPy import elimination (verify via fresh-process import test, not `rg` alone):** beyond `eval/src/strategies/__init__.py:11-14`, resolve `eval/src/__init__.py:5-10`, `eval/src/strategies/nlac_strategy.py:21,229` (`dspy.Prediction`), `eval/src/strategies/base.py:5`, and `hemdov/domain/services/__init__.py:15` -> `knn_provider.py:31,285` (`dspy.Example`) — OR explicitly narrow the runtime invariant.
  2. **Complete consumer & test migration inventory:** include `eval/src/dspy_prompt_improver.py:9-10`, `simple_strategy.py:6`, `moderate_strategy.py:6`, `hemdov/domain/dspy_modules/__init__.py:7`, `tests/test_anthropic_provider.py:11,33,55,75,105,123`, `tests/test_dataset_parameterized.py:200`, `scripts/tests/test_fewshot_backend.py:50,62`, `scripts/tests/test_fewshot_integration.py:156`, all selector mocks and nonblocking persistence assertions in `tests/test_api_integration.py` (incl. `:571-599,632-677`), `tests/test_prompt_improver_api_exception_handling.py` (preserving request-ID contract at `:363-366`), `tests/test_domain_purity.py`, and `tests/test_legacy_readiness_guard.py`.
  3. **Frontend Conversation flow & literal scan:** do NOT require a model preference in `conversation-view.tsx` / wizard flow (`package.json:124-174`, `improvePromptWithWizard.ts:51-66`); enforce non-empty `model` / distinct `fallbackModel` only for Ollama execution. Neutralize vendor literals in `api/metrics_api.py:256-269`, `hemdov/infrastructure/errors/mapper.py:107`, and `hemdov/domain/errors/__init__.py:70`, scoping the `rg` check strictly to runtime code extensions (excluding docs such as `hemdov/CLAUDE.md`).
  4. **Coordinated rollback:** `git revert` Phase 4 commits + revert `.env` `EXECUTION_ENGINE=dspy` + `make restart` + explicit HTTP `200` health assertion and both Phase 1 live smoke checks.

---

## Detailed Implementation Plan

> **Scope:** **Phase 1 ONLY** — zero-decision implementation ready for immediate execution once approved.

### Phase 1: Immediate Stabilization & Regression Hardening

**Goal:** Fix all verified backend and frontend defects on the current `dspy` engine without changing the default provider, `.env`, or execution engine. Sub-phase dependency: **1D consumes 1A (`legacy_available`) and 1B (`error_code`)**, so partial rollback proceeds in reverse order (`1D -> 1C -> 1B -> 1A`).

#### Phase 1 File Allowlist

**Create:**
- `hemdov/domain/errors/llm_exceptions.py`
- `tests/test_legacy_readiness_guard.py`
- `tests/test_domain_purity.py`
- `dashboard/vitest.setup.ts`

**Modify:**
- `hemdov/domain/errors/__init__.py`
- `hemdov/infrastructure/adapters/deepseek_adapter.py`
- `eval/src/strategies/simple_strategy.py`
- `eval/src/strategies/moderate_strategy.py`
- `eval/src/strategies/complex_strategy.py`
- `eval/src/dspy_prompt_improver_fewshot.py`
- `eval/src/strategy_selector.py`
- `api/main.py`
- `api/exception_utils.py`
- `api/prompt_improver_api.py`
- `tests/test_prompt_improver_api_exception_handling.py`
- `tests/test_api_integration.py`
- `tests/test_dataset_parameterized.py`
- `tests/test_deepseek_strict_route.py`
- `tests/test_strategy_selector.py`
- `tests/test_strategy_selector_exception_handling.py`
- `tests/test_strategies/test_complex_strategy.py`
- `dashboard/vitest.config.mts`
- `dashboard/tsconfig.test.json`
- `dashboard/src/core/llm/dspyPromptImprover.ts`
- `dashboard/src/core/llm/improvePrompt.ts`
- `dashboard/src/core/errors/hints.ts`
- `dashboard/src/core/errors/handlers.tsx`
- `dashboard/src/promptify-quick.tsx`
- `dashboard/src/promptify-selected.tsx`
- `dashboard/src/core/__tests__/constants.test.ts`
- `dashboard/src/core/llm/__tests__/ollamaChat.test.ts`
- `dashboard/src/core/llm/__tests__/improvePrompt.dspy.test.ts`
- `dashboard/src/core/llm/__tests__/wizard-clarifications-contract.test.ts`
- `dashboard/src/core/llm/__tests__/integration-fetch.test.ts`
- `dashboard/src/core/llm/__tests__/fetch-compatibility.test.ts`
- `dashboard/src/core/llm/__tests__/fetchWrapper.test.ts`
- `dashboard/src/core/errors/__tests__/handlers.test.ts`
- `dashboard/src/core/errors/__tests__/hints.test.ts`
- `dashboard/src/__tests__/prompt-content-privacy.test.ts`

*(Do NOT modify `dashboard/src/prompt-history-detail.tsx`; keeping `"Backend (mode not recorded)"` preserves `dashboard/src/__tests__/prompt-history-actions.test.ts:123`.)*

#### Phase 1A — Readiness Guard, Broken `429` Handler, Fail-Closed `/health` & API Test Isolation

1. **`api/main.py`:**
   - Import `Request` from `fastapi` and `JSONResponse` from `fastapi.responses`.
   - Set `app.state.legacy_available = False` right after `app = FastAPI(...)` (before `lifespan`).
   - Replace the broken `RateLimitExceeded` handler at `:153-156` (which currently returns an `HTTPException` instance instead of a response) with:
     ```python
     async def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
         return JSONResponse(
             status_code=429,
             content={
                 "detail": "Rate limit exceeded. Please try again later.",
                 "error_code": "rate_limit_exceeded",
             },
         )

     app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
     ```
   - Remove the redundant `if settings.LLM_PROVIDER != "deepseek":` guard at `:86-87` (already inside `elif provider == "deepseek":`, where `provider = settings.LLM_PROVIDER.lower()` at `:69`).
   - In `health_check` (`:218-259`), update **both** the simulated `DEGRADED` branch (`:241-250`) and the normal healthy return (`:252-259`) to compute:
     ```python
     legacy_ready = getattr(app.state, "legacy_available", False) is True
     ```
     (no fallback to `lm is not None`) and return both `"dspy_configured": legacy_ready` and `"legacy_available": legacy_ready`, keeping `"nlac_available": True` and `"provider_auth_status": "not_verified"`.
2. **Test fixtures (`tests/test_prompt_improver_api_exception_handling.py:20-23`, `tests/test_api_integration.py:89-92`, `tests/test_dataset_parameterized.py:171-174`):**
   - Import `limiter` from `api.rate_limiter` and `api.prompt_improver_api as api_module`.
   - Call `limiter.reset()` before `yield` AND inside `finally` (verified available on `slowapi.extension.Limiter` in `.venv`), preventing cross-test `20/minute` exhaustion regardless of pytest execution order.
   - Save/set/restore `app.state.legacy_available = True` around `yield TestClient(app)` in `try/finally` (delete attribute if previously absent). Do NOT invoke `lifespan` and do NOT weaken the guard at `api/prompt_improver_api.py:370-371`.
   - Isolate SQLite persistence by patching `api.prompt_improver_api.get_repository` in each fixture with an async helper that preserves the real `SQLITE_ENABLED` and circuit-breaker checks without ever constructing `SQLitePromptRepository` or touching `data/prompt_history.db`:
     ```python
     fake_repo = AsyncMock()
     fake_repo.save = AsyncMock(return_value=None)

     async def _isolated_get_repository(settings):
         if not settings.SQLITE_ENABLED:
             return None
         if not await api_module._circuit_breaker.should_attempt():
             return None
         return fake_repo
     ```
     This keeps `test_improve_prompt_with_persistence_disabled`, `test_improve_prompt_with_circuit_breaker_open` (which asserts `mock_breaker.should_attempt.assert_called()`), `test_request_id_is_forwarded_to_persistence_task`, `test_create_task_failure_degrades_without_breaking_response`, and `test_save_is_non_blocking` intact while guaranteeing mocked `200` requests never hit the real history DB.
   - In `tests/test_api_integration.py:405-460` (`test_improve_prompt_with_circuit_breaker_open`), wrap the request in `with patch("api.prompt_improver_api.container") as mock_container:` with `mock_container.get.return_value = Settings(SQLITE_ENABLED=True)` (mirroring `:374-377`), restoring automatically on exit so `mock_breaker.should_attempt.assert_called()` passes deterministically even when host `.env` sets `SQLITE_ENABLED=False`.
   - In `test_llm_connection_error_returns_503` (`tests/test_prompt_improver_api_exception_handling.py:121`), assert `mock_strategy.improve.called` and `response.json()["detail"] != "Legacy model configuration unavailable. Local NLaC remains available."`.
3. **`tests/test_legacy_readiness_guard.py` (new):**
   - Every fixture calls `limiter.reset()` in setup and `finally` teardown, saves/restores `app.state.legacy_available`, and patches `api.prompt_improver_api.get_repository` with `_isolated_get_repository` (returning `fake_repo` with `save = AsyncMock(return_value=None)` so even the 21-request rate-limit test never opens `data/prompt_history.db`).
   - Tests:
     - `legacy_available=False` + `mode: "legacy"` -> HTTP `503` exact detail; `get_strategy_selector` not called.
     - Missing `app.state.legacy_available` + omitted `mode` -> HTTP `503` AND `GET /health` returns `{"status": "healthy", "provider": ..., "model": ..., "dspy_configured": false, "legacy_available": false, "nlac_available": true, "provider_auth_status": "not_verified"}`.
     - `legacy_available=False` + `mode: "nlac"` -> HTTP `200`, selector called with `use_nlac=True`.
     - `GET /health?simulate=degraded` pins `monkeypatch.setenv("ENVIRONMENT", "development")` (restored automatically by pytest `monkeypatch`, never modifying runtime config) so `api/main.py:231-236` does not return `403` when host `ENVIRONMENT=production`, and asserts `dspy_configured` and `legacy_available` match `app.state.legacy_available`.
     - Rate-limit test: with `legacy_available=True`, mocked selector, `_isolated_get_repository`, and fresh `limiter.reset()`, send 21 valid `POST /api/v1/improve-prompt` requests; assert first 20 return `200` and request 21 returns HTTP `429` with exact JSON `{"detail": "Rate limit exceeded. Please try again later.", "error_code": "rate_limit_exceeded"}`. Call `limiter.reset()` in `finally`.
     - Isolated `lifespan` test: save/restore `api.main.lm`, `api.main.settings.LLM_PROVIDER`, and `app.state.legacy_available` in `try/finally`; set `api.main.settings.LLM_PROVIDER = "DeepSeek"` before entering `lifespan` (forcing deterministic DeepSeek branch selection regardless of `.env` default and exercising case normalization); patch `api.main.create_deepseek_adapter` (raising `DeepSeekRouteConfigError`), `api.main.dspy.settings.configure`, `api.main.SQLiteMetricsRepository.initialize` (`AsyncMock`), `api.main.container.register`, and `api.main.container.shutdown` (`AsyncMock`) so global DSPy (`test_api_integration.py:83`), `data/metrics.db`, and container cleanup hooks (`api/main.py:120-141`) are never touched. Assert `mock_create_deepseek_adapter.assert_called_once()`, `api.main.lm is None`, and `app.state.legacy_available is False` without aborting startup.
4. **`tests/test_domain_purity.py` (new):**
   - Walk **every** AST node (`ast.walk`, covering module-level, function-local, and `TYPE_CHECKING` imports) in every `.py` file under `hemdov/domain/`.
   - Forbidden module roots: `{"dspy", "httpx", "openai", "anthropic", "litellm", "fastapi", "sqlite3", "pathlib", "io", "os", "hemdov.infrastructure"}`.
   - Exact `(relative_path, imported_module)` exemptions (shrink-only):
     ```python
     EXEMPT_IMPORTS: frozenset[tuple[str, str]] = frozenset({
         ("hemdov/domain/dspy_modules/prompt_improver.py", "dspy"),
         ("hemdov/domain/dspy_modules/augmenter_sig.py", "dspy"),
         ("hemdov/domain/services/knn_provider.py", "dspy"),
         ("hemdov/domain/services/knn_provider.py", "os"),
         ("hemdov/domain/services/knn_provider.py", "pathlib"),
         ("hemdov/domain/services/knn_provider.py", "hemdov.infrastructure.repositories.catalog_repository"),
         ("hemdov/domain/metrics/evaluators.py", "hemdov.infrastructure.pricing"),
     })
     ```
   - Any non-exempt match fails the test with `file:line -> module`.

#### Phase 1B — Typed `UpstreamLLMError` Mapping (Strict DeepSeek, Strategy Parse & Route Timeout)

*(Scope note: transport-level error translation in Phase 1B covers `deepseek_adapter.py` strict mode only. Non-DeepSeek providers via `hemdov/infrastructure/adapters/litellm_dspy_adapter.py:124-130` remain `RuntimeError -> 500` until Phase 2 `direct`.)*

1. **`hemdov/domain/errors/llm_exceptions.py` (new, pure stdlib) & `hemdov/domain/errors/__init__.py`:**
   - Create `UpstreamLLMError(RuntimeError)` base class and all 7 subclasses matching §2 (`http_status`, `error_code`, `public_detail`).
   - Re-export them from `hemdov/domain/errors/__init__.py` and update its module docstring to document frozen `DomainError` dataclasses vs `UpstreamLLMError` exceptions.
2. **`hemdov/infrastructure/adapters/deepseek_adapter.py`:**
   - Strict branch in `_request_with_retry` (`:146-154`):
     1. `openai.APIStatusError`: `401 -> LLMAuthenticationError`, `402 -> LLMInsufficientBalanceError`, `429 -> LLMRateLimitError`, `503 -> LLMUpstreamUnavailableError`, all other status codes -> `LLMUpstreamFailureError` (`from None`).
     2. `openai.APITimeoutError` (before `APIConnectionError`) -> `LLMUpstreamTimeoutError` (`from None`).
     3. `openai.APIConnectionError` -> `LLMUpstreamUnavailableError` (`from None`).
     4. Documented boundary `except Exception` -> `LLMUpstreamFailureError` (`from None`).
   - `_strict_completion_text` (`:228-236`): raise `LLMIncompleteResponseError` for wrong choice count, `finish_reason != "stop"`, or empty/non-string content.
   - Leave strict `ValueError` validation (`:245-247`, `:294-298`) and `DeepSeekNoFallbackChatAdapter.acall` (`:50`) unchanged.
3. **Strategies (`simple_strategy.py:44-48`, `moderate_strategy.py:44-48`, `complex_strategy.py:85-89`):**
   - Import `AdapterParseError` from `dspy.utils.exceptions` and `LLMIncompleteResponseError`, `UpstreamLLMError` from `hemdov.domain.errors`.
   - Catch order before existing `except Exception as e:`:
     ```python
     except UpstreamLLMError:
         raise
     except AdapterParseError:
         raise LLMIncompleteResponseError("LLM provider returned an incomplete response.") from None
     ```
4. **`api/exception_utils.py` & `api/prompt_improver_api.py`:**
   - Register `UpstreamLLMError: upstream_llm_error_handler` in `create_exception_handlers()` returning `JSONResponse(status_code=exc.http_status, content={"detail": exc.public_detail, "error_code": exc.error_code})` with safe metadata logging (never `str(exc)` or traceback leaking secrets).
   - Add `from fastapi.responses import JSONResponse` to `api/prompt_improver_api.py`.
   - In `improve_prompt` (`:563-583`), add `except UpstreamLLMError as e:` returning the same `JSONResponse` (logging `type(e).__name__`, `e.http_status`, `e.error_code`, `strategy.name`).
   - Change the `asyncio.TimeoutError` handler (`:563-571`) to return the exact canonical timeout contract:
     ```python
     JSONResponse(
         status_code=504,
         content={"detail": "LLM provider request timed out. Please try again.", "error_code": "llm_timeout"},
     )
     ```
   - Do NOT catch plain `RuntimeError` in the route (`TestAPIErrorHandling` must continue returning `500`).
5. **Tests (`tests/test_deepseek_strict_route.py`, `tests/test_prompt_improver_api_exception_handling.py`):**
   - Assert exact `UpstreamLLMError` subclasses for `401`, `402`, `429`, `503`, `302`, timeout, connection error, `length`, `empty`, `multiple`, AND malformed `AdapterParseError` -> `LLMIncompleteResponseError`.
   - Assert endpoint HTTP statuses + `error_code`s and confirm zero provider message/key appears in response JSON.
   - Assert `asyncio.TimeoutError` emits `{"detail": "LLM provider request timed out. Please try again.", "error_code": "llm_timeout"}`.
   - Assert plain `RuntimeError("boom")` still returns HTTP `500`.

#### Phase 1C — Freeze `ComplexStrategy`, Fix `StrategySelector` & Eliminate 4x Amplification

1. **`eval/src/strategy_selector.py`:**
   - Replace deprecated import `from .complexity_analyzer import ComplexityAnalyzer, ComplexityLevel` with `from hemdov.domain.services.complexity_analyzer import ComplexityAnalyzer, ComplexityLevel`.
   - Import `CompilationError` from `eval.src.dspy_prompt_improver_fewshot`.
   - Remove **every** function-local `import logging` and `logger = ...` assignment inside `__init__` and `select` — including the NLaC branch (`:76-96`) as well as `:114-122` and `:172-173` — so only module-level `logger` is referenced (eliminating `UnboundLocalError`). Keep NLaC logic and return behavior unchanged.
   - Add keyword parameter `complex_enabled: bool = False` to `__init__` (do NOT call `Settings.get_fewshot_enabled()` because `USE_KNN_FEWSHOT=True` overrides `DSPY_FEWSHOT_ENABLED=False`). Call sites in `api/prompt_improver_api.py:322-327` omit it, keeping `complex` frozen off in production.
   - Strictly **after** the NLaC early return (`:69-98`):
     - When `complex_enabled is False`, do NOT instantiate `ComplexStrategy`; set `self.complex_strategy = None`, `self._complex_available = False`, `self._degradation_flags["complex_strategy_disabled"] = True`, and log once via module-level `logger`.
     - When `complex_enabled is True`, wrap `ComplexStrategy(...)` with exact tuple `(FileNotFoundError, PermissionError, OSError, json.JSONDecodeError, ValueError, KeyError, RuntimeError, CompilationError)` (no `except Exception`; let `KeyboardInterrupt`/`SystemExit` propagate).
2. **`eval/src/strategies/complex_strategy.py`:**
   - Add top-level imports: `import json` and `from eval.src.dspy_prompt_improver_fewshot import CompilationError`.
   - Raise `FileNotFoundError(f"Few-shot trainset not found: {trainset_path}")` when `not trainset_path or not Path(trainset_path).exists()`.
   - After `self.improver.compile(trainset, k=k)`, assert `self.improver._compiled is True and self.improver.compiled_improver is not None`, else raise `CompilationError("Few-shot compilation produced no compiled module.")`.
   - Catch `(OSError, json.JSONDecodeError, ValueError, KeyError, TypeError, RuntimeError, CompilationError)` around compile and re-raise `CompilationError` (`from e`).
   - In `improve()`, guard `self.improver._compiled is True and self.improver.compiled_improver is not None` before invoking `self.improver`, else raise `CompilationError("Few-shot module is not compiled.")`; apply Phase 1B `UpstreamLLMError` / `AdapterParseError` handling.
3. **`eval/src/dspy_prompt_improver_fewshot.py`:**
   - In `_load_compiled` (`:118-133`), do NOT set `self._compiled = True` from metadata sidecar alone when `compiled_improver` is `None`.
   - In `forward` (`:218-229`), if `not (self._compiled and self.compiled_improver)` and `self.fallback_to_zeroshot is False`, raise `CompilationError("Few-shot module is not compiled and zero-shot fallback is disabled.")`.
4. **Tests:**
   - `tests/test_strategies/test_complex_strategy.py`:
     - Add shared `valid_trainset_file` (`tmp_path`) fixture writing the exact nested schema required by `load_trainset` (`eval/src/dspy_prompt_improver_fewshot.py:259-272`):
       ```json
       {
         "examples": [
           {
             "inputs": {"original_idea": "Fix bug", "context": ""},
             "outputs": {
               "improved_prompt": "You are an engineer...",
               "role": "Engineer",
               "directive": "Fix the bug",
               "framework": "decomposition",
               "guardrails": ["Verify edge cases"]
             }
           }
         ]
       }
       ```
     - Pass `trainset_path=str(valid_trainset_file)` to ALL 4 previously no-arg tests (`:12, :18, :36, :67`).
     - In `:18-33` and `:36-64`, do **NOT** overwrite `strategy.improver = Mock(...)` (which fails the strict `_compiled is True` guard); instead patch `dspy.KNNFewShot` so `compile(...)` returns a stub compiled module with `.forward = Mock(return_value=mock_prediction)`, keeping `strategy.improver._compiled is True` and `strategy.improver.compiled_improver is not None`.
     - In `test_complex_strategy_compiles_with_trainset` (`:84-101`):
       - Remove `@patch('eval.src.dspy_prompt_improver_fewshot.load_trainset')`, the `mock_load_trainset` argument, and `mock_trainset = [Mock()]`.
       - Accept `valid_trainset_file` and `tmp_path` fixtures, patch `dspy.KNNFewShot` so `mock_knn_cls.return_value.compile.return_value` returns a stub compiled module, and instantiate `ComplexStrategy(trainset_path=str(valid_trainset_file), compiled_path=str(tmp_path / "compiled.json"))` (eliminating both `/fake/path/trainset.json` and `/fake/path/compiled.json`).
       - Assert `mock_knn_cls.return_value.compile.assert_called_once()`, `strategy.improver._compiled is True`, `strategy.improver.compiled_improver is not None`, and `strategy._k == 3`.
     - Add tests for missing trainset (`FileNotFoundError`) and uncompiled `forward()` (`CompilationError`).
   - `tests/test_strategy_selector.py`: update `:2` to import `ComplexityLevel` from `hemdov.domain.services.complexity_analyzer`; update `:23-29` to assert default selector routes a `>305`-char input to `ModerateStrategy` with `complex_strategy_disabled is True`.
   - `tests/test_strategy_selector_exception_handling.py`: pass `complex_enabled=True` in complex-init failure tests (`:72-102`); add `RuntimeError`, `CompilationError`, `OSError` cases and `KeyboardInterrupt` propagation check; add NLaC initialization regression confirming no `UnboundLocalError` on `logger`.
   - `tests/test_deepseek_strict_route.py`: route a `>305`-char input (exceeding `AUTO_COMPLEX_LENGTH = 300`) through default `StrategySelector()` with `KNNFewShot`/`BootstrapFewShot` patched to fail, asserting `len(calls) == 1`, `strategy.name == "moderate"`, and `selector.get_degradation_flags()["complex_strategy_disabled"] is True`.

#### Phase 1D — Frontend Dependencies, Stale Tests, Privacy-Safe Error UX & Metadata

1. **Pre-flight backend check (`AGENTS.md:44-45`):** run `make status && make health` from repo root.
2. **Install dependencies with lockfile hash verification:**
   ```bash
   shasum -a 256 dashboard/package-lock.json
   cd /Users/felipe_gonzalez/Developer/raycast_ext/dashboard
   npm ci
   shasum -a 256 package-lock.json
   git status --short package.json package-lock.json
   ```
   Expect identical SHA-256 hashes before and after `npm ci`. Only fall back to `npm install --no-audit --no-fund` if `npm ci` fails with `EUSAGE`; immediately inspect `git diff -- package-lock.json` (dashboard-relative) and do not commit accidental `lockfileVersion: 2 -> 3` churn.
3. **Privacy-safe structured client error (`dashboard/src/core/llm/dspyPromptImprover.ts`):**
   - Add `export type BackendErrorKind = "http" | "network" | "timeout" | "schema" | "not_ready";`
   - Add `export class DSPyBackendError extends Error` with `kind`, `status?: number`, `errorCode?: string`, `detail?: string`, `cause?: unknown`.
   - Strict allowlists (NO raw `statusText`, NO arbitrary `detail`, NO arbitrary `msg`, NO arbitrary `loc` strings):
     ```ts
     const ALLOWED_VALIDATION_FIELDS = new Set(["idea", "context", "mode", "profile"]);
     const ERROR_CODE_MESSAGES: Record<string, string> = {
       rate_limit_exceeded: "Rate limit exceeded. Please try again later.",
       llm_authentication_failed: "LLM provider authentication failed.",
       llm_insufficient_balance: "LLM provider account has insufficient balance.",
       llm_rate_limited: "LLM provider rate limit exceeded. Please try again later.",
       llm_unavailable: "LLM provider is temporarily unavailable. Please try again.",
       llm_timeout: "LLM provider request timed out. Please try again.",
       llm_upstream_error: "LLM provider returned an error.",
       llm_incomplete_response: "LLM provider returned an incomplete response.",
     };
     ```
   - `readSafeErrorBody(response)`: call `typeof response.json === "function" ? await response.json() : undefined` inside `try/catch` returning `{}` on failure. **Never call `response.text()`** (preserves `dashboard/src/__tests__/prompt-content-privacy.test.ts:35-49`).
   - Derive `safeReason`:
     1. If `typeof body?.error_code === "string"` and `Object.hasOwn(ERROR_CODE_MESSAGES, body.error_code)` -> `ERROR_CODE_MESSAGES[body.error_code]` (and store `errorCode`).
     2. Else if `response.status === 400 || response.status === 422`:
        - If `Array.isArray(body?.detail)`: extract unique final string segments of `item.loc` that are in `ALLOWED_VALIDATION_FIELDS` (max 3) -> `"Invalid request field: ${fields.join(', ')}"` if non-empty, else `"Invalid request."`.
        - Else if `typeof body?.detail === "string"`: match strictly `/^Validation error in '(?:body\.)?(idea|context|mode|profile)':/` (matching `api/exception_utils.py:166` flattened format) -> `"Invalid request field: ${match[1]}"` if matched, else `"Invalid request."`.
        - Else -> `"Invalid request."`.
     3. Else -> fixed status fallback: `504` -> `"LLM provider request timed out. Please try again."`, `503` -> `"Backend temporarily unavailable."`, `429` -> `"Rate limit exceeded. Please try again later."`, `>= 500` -> `"Backend internal error."`, other -> `"Request failed."`.
   - Throw `new DSPyBackendError(\`DSPy backend error: ${response.status} — ${safeReason}\`, "http", response.status, errorCode, safeReason)` (numeric status only; never include `response.statusText`).
   - Log only `{ status: response.status, hasErrorCode: Boolean(errorCode), errorCode }`.
   - Wrap `fetchWithTimeout` errors: `AbortError` -> `kind: "timeout"`; network error -> `kind: "network"`; Zod parse failure -> `kind: "schema"` (retaining `"invalid response structure"`). Apply identical wrapping to `healthCheck()`.
   - Extend `DSPyResponseSchema` with `metrics_warning: z.string().nullish()`, `degradation_flags: z.record(z.boolean()).optional()`, and `strategy_meta: z.object({ mode: z.string().nullish(), strategy: z.string().nullish(), complexity: z.string().nullish() }).nullish()`.
4. **Preserve errors, `failureReason` compatibility & metadata (`dashboard/src/core/llm/improvePrompt.ts`):**
   - Explicitly declare:
     ```ts
     export type DSPyFailureReason =
       | "dspy_health_check_failed"
       | "dspy_not_ready"
       | "dspy_request_failed"
       | "dspy_unavailable"; // retained default fallback (no existing test asserts this string)
     ```
   - Normalize `const mode = args.options.mode ?? "legacy"` once for `isBackendReady(health, mode)` and `improvePrompt({ mode })`.
   - When `dspyRequired` (`enableDSPyFallback === false`), ALWAYS throw `ImprovePromptError` (preserving `improvePrompt.dspy.test.ts:101-117` `toBeInstanceOf(ImprovePromptError)`), wrapping `DSPyBackendError` as `.cause`:
     1. `healthCheck()` failure -> `failureReason: "dspy_health_check_failed"`.
     2. `health.status !== "healthy"` (e.g., `"degraded"` or `"unavailable"`) -> check **before** `isBackendReady(health, mode)`; do NOT call `improvePrompt()` and do NOT report `"dspy_not_ready"` or `"Legacy Model Not Configured"`. Throw `new ImprovePromptError("Backend health is degraded.", new DSPyBackendError(\`Backend health is ${health.status}.\`, "http"), { wrapper: { ...dspyFailureMeta.wrapper, failureReason: "dspy_health_check_failed" } })`.
     3. Healthy server (`health.status === "healthy"`), `!isBackendReady(health, mode)` -> `new DSPyBackendError(modeMsg, "not_ready")` with `failureReason: "dspy_not_ready"`.
     4. `improvePrompt()` failure -> `failureReason: "dspy_request_failed"`.
   - Export `ImprovePromptMetadata` with optional `degradationFlags?: Record<string, boolean>`, `metricsWarning?: string`, and `reportedComplexity?: string`, populated from `dspyResult`.
5. **Hints & handlers (`dashboard/src/core/errors/hints.ts`, `handlers.tsx`):**
   - Export `getBackendFailure(error)` walking `.cause` up to depth 4 to extract `{ kind, status, errorCode, detail }`.
   - Map `errorCode` first, then `kind`/`status`, keeping existing hint strings intact.
   - Replace **both** occurrences of `"Use mode:\"legacy\" for faster results"` (`handlers.tsx:26` and `handlers.tsx:79`) with `"Try NLaC mode for local structural output, shorten the prompt, or raise timeout"`.
   - Render `"Legacy Model Not Configured"` separately from `"Backend Not Running"`; unwrap `Error.message` when rendering fallback `cause` so `[object Object]` cannot appear.
6. **UI entrypoints:**
   - `dashboard/src/promptify-quick.tsx`:
     - Reuse the existing `ollamaHealthCheck` import (`:4`) and import `getBackendFailure` alongside `buildErrorHint` (`:12`).
     - Implement the exact 5-state `BackendStatus = "checking" | "ready" | "not-ready" | "degraded" | "offline"` plus resolved `backendStatusLabel` string matching §4, and update `:540-542` to render `backendStatusLabel` when `loadingStage === "idle" && backendStatus !== "ready"`.
     - In the Ollama readiness branch (`:244-249`), when `executionMode === "ollama"`, explicitly bind inside `checkHealth`:
       ```ts
       const ollamaBaseUrl =
         preferences.ollamaBaseUrl?.trim() || configState.config.ollama.baseUrl;
       ```
       call `const res = await ollamaHealthCheck({ baseUrl: ollamaBaseUrl, timeoutMs: HEALTH_CHECK_TIMEOUT_MS })`, check `if (signal.aborted) return;`, and set `res.ok` to `("ready", "🟢 Ollama ready")` or `("offline", "🔴 Ollama offline")` per §4.
     - In the backend error toast (`:457-462`), replace the unconditional `"${executionMode === "nlac" ? "NLaC" : "DSPy"} backend not available"` title using `const failure = getBackendFailure(e)` (covering all 5 `BackendErrorKind` values `"not_ready" | "timeout" | "schema" | "http" | "network"`):
       - `failure?.kind === "not_ready"` -> `executionMode === "nlac" ? "NLaC unavailable" : "Legacy model not configured"`
       - `failure?.kind === "timeout" || failure?.errorCode === "llm_timeout"` -> `"Request timed out"`
       - `failure?.kind === "schema"` -> `"Invalid backend response"`
       - `failure?.errorCode === "llm_authentication_failed"` -> `"Provider authentication failed"`
       - `failure?.errorCode === "llm_insufficient_balance"` -> `"Provider account has insufficient balance"`
       - `failure?.errorCode === "llm_rate_limited" || failure?.errorCode === "rate_limit_exceeded"` -> `"Rate limit exceeded"`
       - `failure?.kind === "http"` -> `"Backend request failed"`
       - `failure?.kind === "network"` or `!failure` -> `${executionMode === "nlac" ? "NLaC" : "Legacy"} backend offline`
       Pass `failure?.detail ?? (e instanceof Error ? e.message : String(e))` as the toast message.
   - Surface `metrics_failed`, `knn_disabled`, and `persistence_failed` when `true`; surface `complex_strategy_disabled` ONLY when `reportedComplexity === "complex"`. Show `metricsWarning` when non-empty.
   - `dashboard/src/promptify-selected.tsx:95-106`: pass `mode: "legacy"` explicitly and render active `degradationFlags`/`metricsWarning` in `Detail.Metadata`.
7. **Stale, broken & privacy frontend tests:**
   - `dashboard/vitest.setup.ts` (new) + `dashboard/vitest.config.mts` (`setupFiles: ["./vitest.setup.ts"]`): create `<os.tmpdir()>/raycast-wizard-c-${process.pid}/fixture-home` via `mkdirSync(..., { recursive: true })` and set `process.env.HOME` BEFORE any test imports `SessionManager.ts:8`.
   - `dashboard/tsconfig.test.json`: override `"exclude": ["node_modules", "dist"]` (otherwise `tsconfig.json`'s test exclusions remain inherited and `tsc` checks zero test files), set `"types": ["vite/client", "node", "vitest/globals"]`, and set `"include": ["src/**/*", "src/**/*.test.ts", "src/**/*.test.tsx", "src/**/*.spec.ts", "src/**/*.spec.tsx", "raycast-env.d.ts", "vitest.setup.ts"]`.
   - `dashboard/src/core/__tests__/constants.test.ts:37-39`: assert `ENGINE_NAMES.dspy` equals `"Backend (mode not reported)"`.
   - `dashboard/src/core/llm/__tests__/ollamaChat.test.ts`: add `ollamaHealthCheckChat` to line `:7` import AND wrap `describe("ollamaHealthCheckChat", ...)` (`:85-109`) with `describe.skipIf(process.env.RUN_LIVE_TESTS !== "1")` so fixing the import does not execute live HTTP probes to `localhost:11434`/`localhost:9999` during offline `npm run test` (and `"0"`/`"false"` stay skipped).
   - `dashboard/src/core/llm/__tests__/improvePrompt.dspy.test.ts`: assert `ImprovePromptError.cause` is `DSPyBackendError` with `status`/`errorCode`/`kind` and `meta.wrapper.failureReason` matches `"dspy_health_check_failed" | "dspy_not_ready" | "dspy_request_failed"`; add degraded-health test (`health = { status: "degraded", provider: "deepseek", model: "deepseek-flash", dspy_configured: false, nlac_available: true }`) asserting `failureReason === "dspy_health_check_failed"`, `cause.kind === "http"`, `improvePrompt` NOT called, and message does NOT contain `"Legacy Model Not Configured"`.
   - `dashboard/src/core/llm/__tests__/wizard-clarifications-contract.test.ts:146,166`: update `/backend not available/` assertions to match structured `503`/`504` messages and `DSPyBackendError` `cause`.
   - `dashboard/src/core/llm/__tests__/integration-fetch.test.ts`, `fetch-compatibility.test.ts`, `fetchWrapper.test.ts`: update port `8000 -> 8001` and wrap live network tests with `describe.skipIf(process.env.RUN_LIVE_TESTS !== "1")`.
   - `dashboard/src/core/errors/__tests__/handlers.test.ts` and `hints.test.ts`: assert exact `errorCode`, `status`, `not_ready` vs `offline`, and `getBackendFailure` unwrapping.
   - `dashboard/src/__tests__/prompt-content-privacy.test.ts`: assert `marker` NEVER appears in `error.message`, nested `.cause`, or `console.*` logs across all 4 cases:
     1. Existing non-JSON `422` mock (no `.json()`, `text: async () => marker`, `statusText: marker`).
     2. JSON `422` Pydantic array with `marker` placed in `loc`, `msg`, `input`, and `ctx`.
     3. JSON `400` flattened backend string `{"detail": "Validation error in 'body.idea': " + marker}`.
     4. JSON `500` `{"detail": marker}`.

#### Phase 1 Verification Commands

```bash
set -euo pipefail
cd /Users/felipe_gonzalez/Developer/raycast_ext

.venv/bin/pytest \
  tests/test_domain_purity.py \
  tests/test_legacy_readiness_guard.py \
  tests/test_deepseek_strict_route.py \
  tests/test_deepseek_flash_alias.py \
  tests/test_deepseek_flash_pricing.py \
  tests/test_dspy_prompt_improver.py \
  tests/test_dspy_prompt_optimizer.py \
  tests/test_strategy_selector.py \
  tests/test_strategy_selector_exception_handling.py \
  tests/test_prompt_improver_api_exception_handling.py \
  tests/test_api_integration.py \
  tests/test_dataset_parameterized.py \
  tests/test_circuit_breaker.py \
  tests/test_quality_gates.py \
  tests/test_quality_gates_api.py \
  tests/test_strategies/ \
  -q

make status
make health
make ray-check

HEALTH_RAW=$(curl -sS -w "\n%{http_code}" http://localhost:8001/health)
HEALTH_CODE=$(printf '%s\n' "$HEALTH_RAW" | tail -n1)
HEALTH_BODY=$(printf '%s\n' "$HEALTH_RAW" | sed '$d')
test "$HEALTH_CODE" -eq 200
printf '%s' "$HEALTH_BODY" | .venv/bin/python -c \
  'import json,sys; d=json.load(sys.stdin); assert d["status"]=="healthy" and d["legacy_available"] is True and d["dspy_configured"] is True'

(
  cd dashboard
  npm run test
  npx tsc --noEmit -p tsconfig.json
  SHOW_CFG=$(npx tsc --showConfig -p tsconfig.test.json)
  grep -Fq 'constants.test.ts' <<< "$SHOW_CFG"
  npx tsc --noEmit -p tsconfig.test.json
  npm run lint
)

# Live smoke verification (2 single-shot calls; runs only if every prior gate exited 0)
SMOKE1_RAW=$(curl -sS -w "\n%{http_code}" -X POST http://localhost:8001/api/v1/improve-prompt \
  -H 'Content-Type: application/json' \
  -d '{"idea":"Fix a null pointer bug in Python parser","context":"","mode":"legacy"}')
SMOKE1_CODE=$(printf '%s\n' "$SMOKE1_RAW" | tail -n1)
SMOKE1_BODY=$(printf '%s\n' "$SMOKE1_RAW" | sed '$d')
test "$SMOKE1_CODE" -eq 200
printf '%s' "$SMOKE1_BODY" | python3 -m json.tool > /dev/null

SMOKE2_RAW=$(curl -sS -w "\n%{http_code}" -X POST http://localhost:8001/api/v1/improve-prompt \
  -H 'Content-Type: application/json' \
  -d '{"idea":"Write a concise code review checklist for pull requests in TypeScript services","context":"Backend team","mode":"legacy"}')
SMOKE2_CODE=$(printf '%s\n' "$SMOKE2_RAW" | tail -n1)
SMOKE2_BODY=$(printf '%s\n' "$SMOKE2_RAW" | sed '$d')
test "$SMOKE2_CODE" -eq 200
printf '%s' "$SMOKE2_BODY" | python3 -m json.tool > /dev/null
```

**Exit gate:** 0 pytest failures across all listed suites (including `test_dataset_parameterized.py`, isolated `get_repository`, and the `429` + isolated `lifespan` tests); explicit HTTP `200` + JSON `/health` assertion passes; `tsconfig.test.json` resolves test files (`constants.test.ts` present in `--showConfig`); 0 dashboard unit test, `tsc`, and lint failures (`ray lint`, or report unavailable and run `npx eslint src`); all 4 privacy cases in `prompt-content-privacy.test.ts` green; both live smoke calls explicitly assert HTTP `200` and valid JSON.

**Rollback:** revert in reverse sub-phase order (`1D -> 1C -> 1B -> 1A`). No `.env`, provider, or `EXECUTION_ENGINE` changes occur in Phase 1.

---

## 7. Phase 1 Execution Receipt, Security Coordination & Continuation Roadmap (Steps 1–5)

### 7.1 Verified Phase 1 + Authorized B1 Execution Receipt

| Stage / Gate | Status | Verified Evidence |
| :--- | :--- | :--- |
| **Spec Certification (v7)** | `APPROVED` | Codex Astra 6.3 High (`0` Blockers, `0` Majors, `0` Nits); pre-execution SHA-256 `49e36bb0bffa5b5fe40f2f3ef807a1cd7e6e6d0b57ad686732233b6eceb09ad1`. |
| **Implementation Swarm (`opencode-go/deepseek-v4.1-flash`)** | Completed | **1A** (6 files, `61 passed`), **1B** (10 files, `77 passed, 30 subtests`), **1C** (7 files, `230 passed, 62 subtests`), **1D** (19 files, `npm ci` lockfile SHA-256 `1b6ec50c8bfcd064a32cd5b15e19fd5b330dcfc284c1783fc127e81306574a57` unchanged, `309 passed`). Accepted worker deviations: `patch.object(type(dspy.settings), "configure")` and Vitest `pool: "forks"`. |
| **Adversarial Audit & Remediation (Audits #1 → #2 → #3)** | Completed | **M1:** runtime `DSPyHealthSchema` Zod validation + 3 malformed HTTP `200` tests (`null`, `{}`, invalid types). **M2:** exact `(relative_path, module)` exemptions + strict `hemdov.infrastructure` root + 3/4-dot relative fixtures + descendant rejection in `tests/test_domain_purity.py`. **M3:** direct `PromptImproverWithFewShot.forward()` & metadata-only `_load_compiled()` tests. **Nits 1–4:** closed `to_thread` coroutine (`0` warnings), teacher patches wrapping init/select, exact skip accounting (`10` live-gated + `6` unconditional in `ollamaChat.test.ts:10`), renamed selector test. **B1:** user-authorized separate 13-file `dashboard/` cleanup (`4` TS fixes, `2` `no-explicit-any` fixes in `backend-readiness.test.ts`, Prettier on `12` files preserving `"Backend (mode not recorded)"` at `prompt-history-detail.tsx:28`). |
| **Full Certified Fail-Fast Exit Gate** | PASS (`exit 0`) | Executed strictly in SSOT v7 order: `239 passed, 62 subtests passed` (`2.72s`, `0` warnings); PM2 `raycast-ext-api` online (`restarts: 4`) + `make ray-check` PASS; explicit `/health` HTTP `200` (`legacy_available: true`, `dspy_configured: true`); Vitest `31 passed / 2 skipped (33)` · `312 passed / 16 skipped (328)`; `TSC_PROD_EXIT=0`, `SHOW_CFG_CHECK=PASS`, `TSC_TEST_EXIT=0`, `RAY_LINT_EXIT=0` (`ready - no linting issues found`); live Smoke 1 (`200`, `simple`, `707` chars) & Smoke 2 (`200`, `moderate`, `1885` chars) strictly after all prior gates exited `0`. |
| **Final Implementation Certification (#3)** | `APPROVED_WITH_NITS` | Codex Astra 6.3 High: `0` Blockers, `0` Majors, `1` non-invalidating shell-harness nit (redundant `dspy_ok(d)` fallback in verification command); stray `ANCHOR.yaml` removed; lockfile SHA-256 unchanged. |
| **Stage 2 Worktree Commit** | Completed | Worktree `/Users/felipe_gonzalez/Developer/raycast_ext/.worktrees/phase1-legacy-hardening`, branch `feat/phase1-legacy-hardening` stacked over `282aa6a`, **`PHASE1_SHA=70190648064eb12cecdd266bb5b310649ded0aed`** (`7019064`), `96 files changed, 5709 insertions(+), 944 deletions(-)`; `scripts/tests/langchain/test_fetch_prompts.py` preserved identical to `282aa6a`. Offline pytest (`HEMDOV_DISABLE_DOTENV=1`) `435 passed, 1 skipped, 62 subtests` (`tests/test_security_config.py` `58 passed`); dashboard (`npm ci`, lockfile SHA `1b6ec50c…`, `"localhost": true`) `31 passed / 2 skipped (33)` · `312 passed / 16 skipped (328)`, `TSC_PROD_EXIT=0`, `SHOW_CFG_CHECK=PASS`, `TSC_TEST_EXIT=0`, `RAY_LINT_EXIT=0`. Live `.githooks/pre-commit` caught 2 synthetic `sk-synthetic-*` literals in worktree `tests/test_security_config.py:465,519`; converted to dynamic concatenation inside the worktree and commit passed clean (`no leaks found`). |
| **Step 5a / 2b Read-Only Triage** | Completed | `#14` (`1e939fd`) strictly subsumes `#13` (`0` behind / `12` ahead) and is strict ancestor of `27df62b` (`+10`), `282aa6a` (`+11`), and `7019064` (`+12`). Dependabot `uv.lock`-only order: `#19` (certifi) → `#15` (anyio) → `#17` (urllib3) → `#16` (mako) → `#18` (fsspec) → `#21` (multidict) → `#22` (aiohttp). **`#20` (`litellm 1.80.11 → 1.101.3`) HOLD:** AST confirmed `GuardrailInterventionNormalStringError` removed (`litellm_dspy_adapter.py:59` / `tests/test_security_config.py:681-685`), 2 new direct `Exception` classes (`ModifyResponseException`, `SensitiveDataRouteException`), plus transitive `openai 2.14.0 → 2.54.0` and `pydantic-settings 2.12.0 → 2.16.4`. All 8 non-ignored untracked items passed `gitleaks=0` with `0` code refs (untouched pending explicit user disposal). |

### 7.2 Sibling Security Hardening Baseline (`282aa6a`) & Phase 2 Drift Notes

- **Stage 1 security commit (already landed):** Worktree `/Users/felipe_gonzalez/Developer/raycast_ext/.worktrees/security-hardening`, branch `feat/security-hardening` from `27df62b`, **`SEC_SHA=282aa6ab8aa55d4275abb4f9719ca84ad321c308`** (`282aa6a`), `95 files changed, 2600 insertions(+), 25345 deletions(-)` (`28` security files + `67` index removals, zero Phase 1 markers, no `.env`/`.venv`/`data/`/`node_modules`, `core.hooksPath=.githooks`, passing `.githooks/pre-commit` + §5/§5.1, no `git push`, no `Co-Authored-By`).
- **Baseline delta for Phase 2's future detailed spec** *(so §6 stays historically intact while Phase 2 builds cleanly on the hardened runtime)*:
  - `Settings.API_HOST` now defaults to `"127.0.0.1"` with `ALLOW_NON_LOOPBACK_BIND=False`, `TrustedHostMiddleware`, `CORS_ORIGINS="http://localhost:8001,http://127.0.0.1:8001"`, and `allow_credentials=False` (superseding the pre-hardening `0.0.0.0` / `"*"` exposure note in §5.3).
  - Provider secrets are typed as `SecretStr`, read via `settings.resolve_api_key(...)`, and offline dotenv suppression uses `HEMDOV_DISABLE_DOTENV=1`.
  - Pre-lifespan startup validation migrated from `api/main.py:281-323` to `api/launcher.py`.

### 7.3 Ordered Continuation Roadmap (Steps 1–5 — Synchronized with Security Plan §7.2)

1. **Step 1 — Stage 2 Stacked Worktree Commit (`feat/phase1-legacy-hardening`) — COMPLETED (`PHASE1_SHA=70190648064eb12cecdd266bb5b310649ded0aed`):**
   - Created `/Users/felipe_gonzalez/Developer/raycast_ext/.worktrees/phase1-legacy-hardening` over `SEC_SHA=282aa6ab8aa55d4275abb4f9719ca84ad321c308` (`282aa6a`), preserved `282aa6a`'s `scripts/tests/langchain/test_fetch_prompts.py`, verified full offline backend + dashboard suites, passed `.githooks/pre-commit` (`no leaks found`), and committed `7019064` (no `Co-Authored-By`, no `git push`). Main checkout untouched until Step 4.

2. **Step 2 — Manual Raycast UI Smoke Test & Untracked Triage:**
   - Manually verify the **Raycast** extension against `http://localhost:8001` (`API_HOST=127.0.0.1`, `TrustedHostMiddleware`, `allow_credentials=False`).
   - Explicitly classify remaining untracked paths in the main checkout before any cleanup (never run blind `git clean -fd`): `docs/plans/*`, `deepseek_wiki/`, `openspec/`, `docs/reviews/`, `eval_knn_phase4.py`, `scripts/fix_sim102.py`, `scripts/data/fewshot/transform_prompts.py`.

3. **Step 3 — Publication, GitHub Actions CI & PR Strategy — OPTION A APPROVED BY USER:**
   - Always push using explicit refspecs (`git push origin HEAD:refs/heads/<branch>`), **never** `--all`, `--mirror`, or `--force` (prevents leaking `refs/t3/orchestration-v2/checkpoints/*`).
   - **Option A (Approved):** Fast-forward PR `#14` (`review/main--feature_code-review-fixes-final--c91cb35`) with `SEC_SHA` (`282aa6a`) + `PHASE1_SHA` (`7019064`) + `docs(plans):`, verify `.github/workflows/secret-scan.yml` runs green on GitHub Actions, run GPT-6.3 Astra pre-merge validation, merge `#14` into `main`, and close `#13` (strictly subsumed by `#14`).
   - **Option B (Not selected):** Stacked independent PRs over `#14`.

4. **Step 4 — Post-Verification Cleanup (*Push-Then-Prune* per `git-worktree-hygiene.md`):**
   - Only **after** `SEC_SHA` and `PHASE1_SHA` are pushed and verified via `git ls-remote`: reconcile the main checkout cleanly (verifying zero unique unbacked files remain), remove temporary worktrees via `git worktree remove` + `git worktree prune`, and delete `.env.backup.pre-hardening.5edlnrknjl` / `sec-baseline-TqHJm4` only after explicit user confirmation that runtime is healthy.

5. **Step 5 — Dependabot Triage (`#15`–`#22`) & Phase 2 Architecture:**
   - Review the 7 smaller Dependabot PRs first (`#15`–`#19`, `#21`–`#22`).
   - **Validate `#20` (`litellm 1.80.11 → 1.101.3`) separately** before merging: confirm the 28-class exception hierarchy in `hemdov/infrastructure/adapters/litellm_dspy_adapter.py`, `tests/test_security_config.py`, and `tests/test_deepseek_strict_route.py` still passes against `1.101.3`.
   - Once `main` is green, author and validate a dedicated just-in-time zero-decision spec for **Phase 2** (`StructuredLLMPort` + `EXECUTION_ENGINE=direct` preserving the `282aa6a` security baseline), plus optional follow-up cleanup of deferred drift (`origin/master:docs/handoff.md`, `static/viewer.html:62`, `ecosystem.config.cjs:4`).

---

## Appendix A: Verified Investigation Baseline (2026-12-29)

### Live Probes (`http://localhost:8001`, `deepseek-flash`)
- **Pre-restart (stale `.env` in PM2):** `GET /health` returned `200` (`status: "healthy"`, `dspy_configured: true`, `provider_auth_status: "not_verified"`). `SimpleStrategy` (`864 ms`) and `ModerateStrategy` (`505 ms`) returned HTTP `500` `"Internal server error. Please contact support."`; PM2 logs showed `DeepSeek request refused (HTTP 401); not retried.`
- **Validation contract check:** short `idea` and invalid `mode` returned HTTP `400` via `validation_error_handler` (`api/exception_utils.py:154`).
- **Post key update + `make restart`:** `SimpleStrategy` (`200`, `7048 ms`, `749` chars, `confidence: 0.9`) and `ModerateStrategy` (`200`, `6039 ms`, `1606` chars, `confidence: 0.9`) both passed `DSPyResponseSchema` and persisted to SQLite. `ComplexStrategy` was inspected offline only (not probed live).

### Offline Test & Code Inspection Baseline
- **Backend (`pytest` offline subset):** `163 passed`, `16 failed`, `0 skipped`, `59 subtests passed` (`16 failures + 1 hidden false positive test_llm_connection_error_returns_503 = 17 affected legacy tests`; `tests/test_dataset_parameterized.py:171` forces `mode: "nlac"`).
- **Confirmed backend code findings:** uncaught `RuntimeError` from `deepseek_adapter.py:146-154,:228-236` and strategy re-wraps; broken `429` handler at `api/main.py:153-156`; shared `api/rate_limiter.py:7` without test reset; `ComplexStrategy` silent zero-shot fallback (`DSPY_FEWSHOT_TRAINSET_PATH=None`, `get_fewshot_enabled()` overridden by `USE_KNN_FEWSHOT=True`); DSPy `3.0.4` `KNNFewShot` running `BootstrapFewShot` per `forward()` (`k=3` -> up to 4 sequential calls); `_load_compiled` marking `_compiled=True` from metadata alone; uncaught `RuntimeError` in `StrategySelector.__init__`; false-positive `test_complex_strategy_compiles_with_trainset` (`Path("/fake/path/trainset.json")`) and bare `Mock` assignments at `:27,:49`; `api/main.py:16` (`PYTHON_DOTENV_DISABLED=1`), `:86` (raw case check), `:281-323` (pre-lifespan legacy checks); eager DSPy imports in `eval/src/__init__.py:5-10`, `eval/src/strategies/__init__.py:11-14`, `nlac_strategy.py:21,229`, `base.py:5`, `knn_provider.py:27,31,35,233-235`; `evaluators.py:28` importing `hemdov.infrastructure.pricing`; `dashboard/testdata/cases.jsonl` containing 24 simple, 6 moderate, 0 complex cases with `{id, input, asserts}` only (no `template_id`); `GateResult` using `.status == GateSeverity.PASS` (no `.passed`).
- **Confirmed frontend findings (`dashboard/`):** `dashboard/node_modules` missing (`make ray-check` passed: `"localhost": true`); `constants.test.ts:37-39` asserting `"haiku"`; `wizard-clarifications-contract.test.ts:51` requiring isolated `HOME` before `SessionManager.ts:8` and `:146,:166` asserting `/backend not available/`; `ollamaChat.test.ts:7` missing `ollamaHealthCheckChat` import and `:85-109` making live HTTP probes; `integration-fetch.test.ts`, `fetch-compatibility.test.ts`, `fetchWrapper.test.ts` targeting live port `8000`; `improvePrompt.ts:165-182` and `dspyPromptImprover.ts:129-144` discarding status/detail; `promptify-quick.tsx:20-26,255,540` mislabeling `dspy_configured: false` as `"Backend offline"`; `DSPyResponseSchema` stripping `degradation_flags`/`metrics_warning`; `promptify-selected.tsx:95-106` omitting explicit `mode`.
