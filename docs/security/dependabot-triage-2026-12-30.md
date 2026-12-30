# Dependabot Triage — Python Transitive Advisories (#279–#282)

- **Date:** 2026-12-30
- **Scope:** Dependabot alerts `#279`, `#280`, `#281`, `#282` (`orjson` and `pillow` pulled transitively through `dspy`).
- **Base commit:** `611d625bdd966c9f2275714a0dd89f454798b812`
- **Remediation PR:** PR 1 — `chore/security-minimatch-and-triage` (`.worktrees/sec-minimatch-triage`)
- **Related Node alerts (same PR, separate track):** `#60` / `#62` (`dashboard` `minimatch` override to `11.0.8`) and `#82` / `#83` (unused root `package.json` / `package-lock.json` removed via Option A). Verified by `dashboard/scripts/check-lockfile-invariants.mjs`.

## Decision Summary

| Alert | Package / Advisory | Status | Rationale |
| --- | --- | --- | --- |
| `#279` | `orjson` `memoryview` use-after-free | Unreachable under current runtime | No production code creates `memoryview` objects or passes them to `orjson`; `orjson` is imported only inside `dspy` (and in tests). |
| `#280` | `orjson.loads` hash-collision | Unreachable under current runtime | No production code calls `orjson.loads`; `dspy` calls it only on local module/saving files, not on untrusted HTTP input; no LiteLLM proxy is exposed. |
| `#282` | `pillow` `ImageMath` | Unreachable under current runtime | No production code imports `PIL`/`pillow`; no image uploads or `ImageMath` usage exist; `pillow` is only a transitive `dspy` dependency. |
| `#281` | `orjson.dumps` compact serializer out-of-bounds write (critical) | **Open — mitigated, tracked, NOT permanently dismissed** | Custom adapters override `__call__` and bypass `dspy.LM.forward` / `dspy.cache`; PR 1 also unconditionally disables `dspy` disk and memory caches at startup. Permanent removal is required when Phase 4 drops `dspy`, or earlier when patched releases are available. |

## Verified Provenance (`uv.lock` in this worktree)

`pyproject.toml:9` declares `"dspy-ai>=3.0.0"` as a direct dependency. `uv.lock` resolves:

- Root project metadata: `raycast-dspy-backend` requires `dspy-ai >=3.0.0` (`uv.lock:2085`).
- `dspy-ai` `3.0.4` (`uv.lock:460-468`) depends on `dspy`.
- `dspy` `3.0.4` (`uv.lock:426-458`) declares direct dependencies on:
  - `orjson` (`uv.lock:444`), resolved to `orjson 3.11.6` (`uv.lock:1549-1550`).
  - `pillow` (`uv.lock:445`), resolved to `pillow 13.0.0` (`uv.lock:1635-1636`).
- `pyproject.toml` has no direct `orjson` or `pillow` dependency. No `uv.lock` entries reference `orjson`/`pillow` anywhere except the `dspy 3.0.4` dependency block and their own package entries.

`git diff uv.lock` is empty: PR 1 does not modify `uv.lock` or bump Python dependencies.

## Production Import Audit

Searches across production source trees (`api/`, `hemdov/`, `eval/`, `shared/`):

- `import orjson` / `from orjson` / `orjson.loads` / `orjson.dumps`: **zero production hits**.
- `from PIL` / `import PIL` / `PIL.` / `ImageMath`: **zero production hits**.
- `memoryview`: **zero production hits**.
- `import dspy` / `from dspy`: `api/main.py:25`, `hemdov/infrastructure/adapters/deepseek_adapter.py:17,20-21`, `hemdov/infrastructure/adapters/litellm_dspy_adapter.py:16`, `hemdov/domain/dspy_modules/*.py`, `hemdov/domain/services/knn_provider.py:31`, and `eval/src/*`.
- Direct `orjson` / `PIL` imports exist only in `tests/test_py311_deps_compat.py` (test-only compatibility coverage, not shipped runtime code).

## Verified Call Graph for `/api/v1/improve-prompt`

DSPy engine startup path:

1. `api/main.py:102` `lifespan` enters the DSPy branch (`api/main.py:141-221`).
2. PR 1 adds an unconditional call at `api/main.py:144`:
   `dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)`
   before `dspy.settings.configure(...)` at `api/main.py:217` / `api/main.py:219`.
3. With both cache flags false, DSPy's `Cache.get` returns immediately before computing a key (`dspy/clients/cache.py:98-101`), and `Cache.put` returns immediately before `cache_key` (`dspy/clients/cache.py:128-140`). The only `orjson` call in `dspy`'s cache module is `orjson.dumps` inside `Cache.cache_key` (`dspy/clients/cache.py:96`), which is therefore not reached via cache lookups/stores.

Legacy request path (`mode: "legacy"`, DSPy engine):

1. `api/prompt_improver_api.py:401-428` validates legacy availability.
2. `api/prompt_improver_api.py:519-521` obtains `StrategySelector` in legacy mode and selects a strategy.
   `StrategySelector` builds `SimpleStrategy` (`eval/src/strategy_selector.py:96`, using `dspy.Predict` at `eval/src/strategies/simple_strategy.py:25`) and `ModerateStrategy` (`eval/src/strategy_selector.py:97`, using `dspy.ChainOfThought` at `eval/src/strategies/moderate_strategy.py:25`). `ComplexStrategy` is disabled by default (`eval/src/strategy_selector.py:99-106`) and falls back to `ModerateStrategy` (`eval/src/strategy_selector.py:169-175`).
3. Strategy calls `self.improver(...)` (`eval/src/strategies/simple_strategy.py:47`, `eval/src/strategies/moderate_strategy.py:47`), which goes through the configured DSPy adapter (`api/main.py:217-219`).
4. `dspy`'s `ChatAdapter` delegates via `super().__call__` (`dspy/adapters/chat_adapter.py:38`) to `Adapter.__call__`, which invokes `lm(messages=inputs, **lm_kwargs)` (`dspy/adapters/base.py:198`). Because the production adapters override `__call__`:
   - `DeepSeekDSPyAdapter.__call__` at `hemdov/infrastructure/adapters/deepseek_adapter.py:366-426` (v2 delegation to `basic_request` at `:377-380`, `basic_request` at `:338-360`).
   - `LiteLLMDSPyAdapter.__call__` at `hemdov/infrastructure/adapters/litellm_dspy_adapter.py:172-228` (v2 delegation to `basic_request` at `:193-195`, `basic_request` at `:154-170`).
   - `PromptImproverLiteLLMAdapter` (`hemdov/infrastructure/adapters/litellm_dspy_adapter_prompt.py:18`) inherits `LiteLLMDSPyAdapter.__call__`.
   These overrides bypass `BaseLM.__call__` (`dspy/clients/base_lm.py:84-89`) and `LM.forward` (`dspy/clients/lm.py:127-159`), which is where `_get_cached_completion_fn` wraps completions with `request_cache` (`dspy/clients/lm.py:115-125`) and reaches `dspy.cache` / `Cache.cache_key` / `orjson.dumps`.
5. PR 1 regression tests verify both defenses:
   - `tests/test_security_config.py:476` asserts `lifespan` in `dspy` mode calls `dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)` before `dspy.settings.configure(...)`.
   - `tests/test_security_config.py:606` asserts a mocked legacy call through `DeepSeekDSPyAdapter` (v2 and v3 paths) never invokes `orjson.dumps`.

Remaining `dspy` `orjson` call sites and why they are not on the `/api/v1/improve-prompt` path:

- `dspy/primitives/base_module.py:219,228,254` — module `save`/`load` serialization, only reached by explicit module persistence calls (not invoked by the API request path).
- `dspy/utils/saving.py:43` — `orjson.loads` when loading saved `dspy.LM` state from a local file (not invoked by the API request path).
- `dspy/predict/refine.py:164,203` — `Refine` module tooling (not used by any production strategy).
- `dspy/streaming/streamify.py:273,276`, `dspy/clients/utils_finetune.py:73,90`, `dspy/clients/databricks.py:320`, `dspy/teleprompt/simba_utils.py:155,233` — streaming/finetuning/teleprompt helpers not executed by this API.

## Per-Alert Disposition

### `#279` — `orjson` `memoryview` use-after-free

- No production code creates or passes `memoryview` (`rg memoryview api hemdov eval shared` finds no matches).
- The only production-reachable `orjson` import path is inside `dspy`; the cache path that calls `orjson.dumps` is disabled (startup `configure_cache`) and bypassed by the custom adapter `__call__` overrides.
- Disposition: suppressed as unreachable under current runtime; revisit if any code begins calling `orjson.dumps` on `memoryview` inputs.

### `#280` — `orjson.loads` hash-collision

- No production code calls `orjson.loads` (zero matches in `api/`, `hemdov/`, `eval/`, `shared/`).
- `dspy`'s only `orjson.loads` call sites (`dspy/primitives/base_module.py:254`, `dspy/utils/saving.py:43`) parse local files and are not reachable from `/api/v1/improve-prompt`.
- No LiteLLM proxy or endpoint deserializes attacker-controlled `orjson` documents.
- Disposition: suppressed as unreachable under current runtime; revisit if untrusted `orjson.loads` input is introduced.

### `#282` — `pillow` `ImageMath`

- No production code imports `PIL`/`pillow` or calls `ImageMath`; there are no image upload endpoints or image processing paths.
- `pillow 13.0.0` is present only because `dspy 3.0.4` declares it (`uv.lock:445`, `uv.lock:1635`).
- Disposition: suppressed as unreachable under current runtime; permanently remove this exposure when Phase 4 removes `dspy` from production dependencies, or earlier if PyPI releases a patched `pillow > 13.0.0` and the lockfile is upgraded.

### `#281` — `orjson.dumps` compact serializer out-of-bounds write (critical)

- Active code-level mitigations in PR 1:
  1. Custom adapters override `__call__` and bypass `dspy.LM.forward`/`request_cache`/`dspy.cache`.
  2. `api/main.py:144` calls `dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)` unconditionally before settings configuration, so even a future DSPy-internal cache call returns before `Cache.cache_key` / `orjson.dumps`.
  3. Regression tests cover the lifespan call ordering and the absence of `orjson.dumps` during mocked legacy adapter calls.
- Residual risk: `dspy 3.0.4` remains a production dependency in `uv.lock` and contains `orjson` imports (module saving/loading, refine, streaming, etc.). This alert **must NOT be permanently dismissed** while `dspy 3.0.4` stays in `uv.lock`.
- Required follow-up: permanently remove this risk when Phase 4 removes `dspy` from production dependencies, or earlier if PyPI releases a patched `orjson > 3.13.0` and the lockfile is upgraded.
- Dismissal record: do not mark `#281` as `won't fix` / permanently resolved based on reachability alone; keep it open/tracked until the dependency is removed or upgraded to a patched release.

## Verification Commands (PR 1)

- `node dashboard/scripts/check-lockfile-invariants.mjs --check-root`
- `make ray-check`
- `cd dashboard && npm run test && npx tsc --noEmit -p tsconfig.json && npx tsc --noEmit -p tsconfig.test.json && npm run lint`
- Targeted backend tests: `HEMDOV_DISABLE_DOTENV=1 LITELLM_LOCAL_MODEL_COST_MAP=True LITELLM_MODE=PRODUCTION PYTHON_DOTENV_DISABLED=1 .venv/bin/pytest -W error::RuntimeWarning tests/test_security_config.py tests/test_legacy_readiness_guard.py tests/test_deepseek_strict_route.py`
- `gitleaks detect --no-git --source docs/security/dependabot-triage-2026-12-30.md --config .gitleaks.toml --redact`

## Secrets

No credentials, API keys, tokens, or environment secret values are included in this document. Secret scan (`gitleaks`) is run as part of the pre-merge gate.
