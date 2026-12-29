# Security & Secrets Protection Hardening Plan (v12)

- **Date:** 2026-12-29
- **Branch baseline:** `review/main--feature_code-review-fixes-final--c91cb35` (uncommitted working tree preserved)
- **Repository:** `fegome90-cmd/prompt_raycast_ext` (`visibility: public`)
- **Status:** EXECUTED & VERIFIED (Stage 1 committed on `feat/security-hardening` @ `282aa6a`; Wave 0–2 + §5/§5.1 PASS; GPT-6.3 Astra Round 12 APPROVE) — Execution receipt & Steps 1–5 roadmap appended in §7
- **Execution Swarm Target:** `providerInstanceId: "opencode"`, `model: "opencode-go/deepseek-v4.1-flash"` (4 parallel Wave 1 workers + serialized Wave 2 gate)
- **Side-Effect Classification:** `External` (`gh api` security toggles) + `Git-mutating` (local index `git rm --cached`, `git config --local core.hooksPath`) + `Local-write` (code, config, launcher, hooks, CI, `.env` hygiene)
- **Sibling Plan Coordination (Serialized — Security FIRST):** [2026-12-29-hexagonal-llm-decoupling-and-legacy-hardening.md](file:///Users/felipe_gonzalez/Developer/raycast_ext/docs/plans/2026-12-29-hexagonal-llm-decoupling-and-legacy-hardening.md) — pinned revision SHA-256 `49e36bb0bffa5b5fe40f2f3ef807a1cd7e6e6d0b57ad686732233b6eceb09ad1` (605 lines).

---

## 1. Problem Statement, Verified Baseline & GitHub CLI Feasibility

### GitHub MCP vs `gh` CLI

No GitHub MCP server is configured in this session. **`gh` CLI (`2.107.0`)** is authenticated as `fegome90-cmd` (repository `ADMIN`) with scopes `gist, read:org, repo, workflow` (`X-Accepted-Oauth-Scopes: repo`). These values are treated as point-in-time observations, NOT durable facts — Worker 1 re-verifies auth, visibility, permissions, and current feature state immediately before mutating (see **M8/R11/M5**).

Last observed state on this public repository (must be freshly re-read via `GET` before Worker 1 mutates):
- `secret_scanning`: `disabled`
- `secret_scanning_push_protection`: `disabled`
- `secret_scanning_non_provider_patterns`: `disabled`
- `secret_scanning_validity_checks`: `disabled` *(unavailable on personal public repos — do NOT send)*
- `dependabot_security_updates` (`automated-security-fixes`): `disabled` (`404`; `200` returns separate `enabled` and `paused` booleans — preserve `paused` if `true`!)
- `vulnerability-alerts`: `disabled` (`HTTP 404`)

### Verified Findings Table (`SEC-01` .. `SEC-06`)

| ID | Severity | Area | Verified Evidence | Required Action |
| :--- | :--- | :--- | :--- | :--- |
| **SEC-01** | Resolved Emergency → Hygiene | Tracked revoked key | DeepSeek key `sk-c9fe...0da0` (35 chars) committed in `537d4ef` (`HANDOFF.md:35`, `.claude/session.md:5`, and `origin/master:docs/handoff.md:35`). `.claude/session.md` is STILL tracked at `HEAD` despite `.claude/` in `.gitignore:48`. Verified live via read-only `GET /user/balance` and `GET /v1/models` against `api.deepseek.com` (with bogus control key): both returned `HTTP 401 authentication_error` (`****0da0 is invalid`). SHA-256 check confirmed it does NOT match current `.env` keys. | Untrack `.claude/session.md` in `HEAD` (Option A). Optional follow-up: rewrite history (`git-filter-repo`) or clean `origin/master`. |
| **SEC-02** | Critical | Preventive guardrails | GitHub Secret Scanning & Push Protection disabled; `.git/hooks/pre-commit` only checks `"localhost": true` (unversioned, reads working tree instead of staged index, zero secret scanning); no `.gitleaks.toml`; no `.github/workflows/`. | Enable GitHub protections via gated `gh api`; add Go-RE2-valid `.gitleaks.toml` (v8.30.1, `--exit-code 42`), staged-only `.githooks/pre-commit`, and checksum-pinned `.github/workflows/secret-scan.yml` with `-m` merge-aware patch coverage. |
| **SEC-03** | High | Network exposure / credits | Backend binds `0.0.0.0` (`hemdov/infrastructure/config/__init__.py:58`, `.env:23`, `.env.example:120`, `start.cjs:14`) + `CORS_ORIGINS="*"` with `allow_credentials=True` (`api/main.py:162-168`) + no `TrustedHostMiddleware` (DNS rebinding vector) + no auth, exposing paid LLM credits and `/api/v1/history/*`. | Create single canonical launcher `api/launcher.py` (with `--print-resolved-config` diagnostic flag + direct-script `sys.path` guard before `api.*` imports); default `API_HOST="127.0.0.1"`, fail-closed `ALLOW_NON_LOOPBACK_BIND=False`, add IPv4-scoped `TrustedHostMiddleware`, set `allow_credentials=False` unconditionally, fix empty `CORS_ORIGINS` parsing, update `start.cjs`, `Makefile`, `scripts/test-deepseek.sh`, `.env.example`, and local `.env`. |
| **SEC-04** | High | `.gitignore` & index drift | `.env.*` missing (`.env.production`, `.env.bak`, etc. unignored); unanchored `data/` (`:45`) hides 16 tracked source files under `scripts/data/` and `dashboard/scripts/data/` (plus `scripts/data/fewshot/transform_prompts.py` silently ignored); missing `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.db`, `*.db-wal`, `*.db-shm`, `*.sqlite*`, `secrets.json`, `credentials.json`, `.npmrc`, `.pypirc`, `id_rsa*`, `id_ed25519*`, `.venv/`, `venv/`, `.pytest_cache/`, `.ruff_cache/`, `.coverage`, `dashboard/coverage/`, `dashboard/.npm/`, `.raycast-dev.pid`, `.zcode/`, `.zed/`, `.trifecta/`, `.pi-subagents/`, `graphify-out/`. Verified tracked files matching the proposed `.gitignore` (**N4**): **68 matched / 67 removed from index** with Decision #1=Yes (**8 matched / 7 removed from index** otherwise) — `.backend.pid` (1), `.claude/session.md` (1), `.coverage` (1), `dashboard/.npm/_update-notifier-last-checked` (1), `_ctx/plans/PLAN-2026-0001/*` (3), `coverage.json` (1, pre-existing unstaged deletion left untouched), plus Decision #1 conditional `.zed/*` (4) and `dashboard/coverage/*` (56). All 16 nested `scripts/data/*` and `dashboard/scripts/data/*` files stay tracked and unignored after anchoring `/data/`. | Harden `.gitignore` (preserving uncommitted `.atl/`), anchor `/data/`, keep all `scripts/data/*` and `dashboard/scripts/data/*` tracked source files, apply unified `*.sqlite*` patterns matching the hook, and `git rm --cached` all approved runtime/generated artifacts (`67` with Decision #1=Yes, `7` otherwise). |
| **SEC-05** | Medium | Python secrets & error leakage | All 6 API keys in `hemdov/infrastructure/config/__init__.py:23-29` are plaintext `str \| None` instead of `SecretStr \| None`. `api/main.py:16` sets `PYTHON_DOTENV_DISABLED=1` for third-party dependencies — app `Settings` MUST NOT conflate that flag with app `.env` loading. `litellm_dspy_adapter.py:87` raises nonexistent `dspy.LMError` and omits LiteLLM/OpenAI SDK exceptions (`litellm 1.80.11`: 24/28 subclass `openai.OpenAIError`; 4 do not: `BlockedPiiEntityError`, `BudgetExceededError`, `GuardrailInterventionNormalStringError`, `GuardrailRaisedException`); both adapters lack redacted `__repr__` and re-raise with `from e`, risking exception-chain leakage under `exc_info=True` in `api/exception_utils.py:94-98`. Only strict DeepSeek has recoverable readiness in `api/main.py:84-98`. Server-bind checks in `api/main.py:282-324` run only under `__main__`. | Migrate 6 fields to `SecretStr \| None` with canonical `Settings.get_secret()` / `resolve_api_key()`; separate dynamic app dotenv toggle (`HEMDOV_DISABLE_DOTENV=1` checked inside `Settings.__init__`) from dependency `PYTHON_DOTENV_DISABLED=1`; replace `dspy.LMError` with sanitized `RuntimeError` (`from None`) catching **all 28/28** LiteLLM exception classes while preserving `extra_body`; mask `__repr__`, strip plaintext key from `LiteLLMDSPyAdapter.default_params`; separate fatal server-bind validation (`api/launcher.py`) from recoverable provider readiness across ALL 4 cloud providers (`api/main.py:lifespan`). |
| **SEC-06** | Medium | Local `.env` & scripts | `.env` and `.env.backup.ollama` are mode `0644`; `.env` has 3 duplicate `LITELLM_*` keys (`LITELLM_DROP_PARAMS`: `True` at line 64 overwritten by `False` at line 76). `Makefile` `env` and `scripts/setup_dspy_backend.sh` (**Fish** shebang `#!/usr/bin/env fish`) create `.env` without `0600`. `scripts/setup_hf_token.sh` (`0644`) echoes token (`read -p`), passes `--token` in argv, and calls non-existent `huggingface-cli` (`.venv/bin/hf` 1.2.3 is installed; `getpass()` reads `/dev/tty`, so piped stdin is non-deterministic). `scripts/test-deepseek.sh` uses unanchored `grep "DEEPSEEK_API_KEY"`, bearer in `curl` argv, missing entrypoint `main.py`, and stale port `8000`. `scripts/eval/ab_test_sonnet_deepseek.py` selects non-canonical `deepseek-v4-flash` (`:266`), rewrites `.env` non-atomically, does not verify initial running/healthy PM2 state before mutating, ignores restart exit status, checks provider without checking model, and hardcodes switching back to Anthropic (`:403-406`). `scripts/langchain/import_workflow.py` calls global `load_dotenv(".env")`, and `fetch_prompts.py` mutates global `os.environ` (tested by `scripts/tests/langchain/test_fetch_prompts.py:18-29`). | Harden all 6 scripts plus `scripts/tests/langchain/test_fetch_prompts.py` and new `scripts/tests/test_ab_test_restore.py`; deduplicate `.env` after creating an exclusive `O_CREAT\|O_EXCL` mode-`0600` timestamped backup preserving raw bytes/last occurrence, record post-change SHA-256, and apply `chmod 600` after Wave 1 tests complete. |

### Verified Local Toolchain & Codebase Baseline

- `gh`: `2.107.0`
- `gitleaks`: `8.30.1` (`/opt/homebrew/bin/gitleaks`, Go RE2 engine — rejects Perl lookaheads `(?!`; invokes `git log -p -U0` so merge patch coverage requires `-m` without `--first-parent`; supports `gitleaks stdin`, `gitleaks git --pre-commit --staged`, `--report-format json --report-path -`, and `--exit-code 42`)
- Official Linux release artifact (verified): `gitleaks_8.30.1_linux_x64.tar.gz`, SHA-256 `551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb`
- `python`: `3.12.12` (`.venv`) with `pydantic 2.12.5`, `pydantic-settings 2.12.0` (constructs `DotEnvSettingsSource` at `main.py:374` **before** calling `settings_customise_sources` at `:391`; wrapping `BaseSettings.__init__` to set `kwargs["_env_file"] = None` empirically yields `0` `.env` file opens!), `starlette 0.50.0` (`trustedhost.py:40` splits `Host` at first colon), `uvicorn 0.40.0` (binds reload socket before spawning worker), `litellm 1.80.11` (28 exception classes: 24 subclass `openai.OpenAIError`, plus `BlockedPiiEntityError`, `BudgetExceededError`, `GuardrailInterventionNormalStringError`, `GuardrailRaisedException`), `huggingface_hub 1.2.3` (`.venv/bin/hf`; `huggingface-cli` does NOT exist)
- `langchain_classic`: **absent** from `.venv` (mock module required in `scripts/tests/langchain/test_fetch_prompts.py`)
- `fish`: `/Users/felipe_gonzalez/.nix-profile/bin/fish`
- DI container: actual path is [hemdov/interfaces.py:50-75](file:///Users/felipe_gonzalez/Developer/raycast_ext/hemdov/interfaces.py:50) (registers `Settings` without extracting credentials)
- Legacy PM2 process name: [ecosystem.config.cjs:4](file:///Users/felipe_gonzalez/Developer/raycast_ext/ecosystem.config.cjs:4) retains `raycast-backend-8000` (explicitly deferred rename to avoid breaking existing PM2 process state); `Makefile` manages `raycast-ext-api`
- `PromptImproverLiteLLMAdapter`: [litellm_dspy_adapter_prompt.py:18-43](file:///Users/felipe_gonzalez/Developer/raycast_ext/hemdov/infrastructure/adapters/litellm_dspy_adapter_prompt.py:18) delegates to `LiteLLMDSPyAdapter` (base-class parameter/redaction changes cover both when both request paths are tested)

### Verified Clean Items (False Positives & Existing Strengths)

- The 8 `generic-api-key` hits (`cache_key="<synthetic-test-value>"` in `tests/test_domain/test_errors.py:70,74`, `tests/test_infrastructure/test_exception_mapper.py:132,138`, and `docs/plans/2026-01-15-error-handling-phase1-implementation.md:271,275,835,841`) and 1 `curl-auth-header` hit (`Bearer sk-tu-api-key-aqui` in `docs/auditoria/CRT-04-migracion-deepseek-chat.md:130`) are placeholders.
- All 4 git stashes and local logs (`.backend.log`, `.logs/`) contain no real API keys.
- Raycast extension (`dashboard/`) holds zero provider API keys and enforces prompt privacy tests (`dashboard/src/__tests__/prompt-content-privacy.test.ts`).
- `static/viewer.html:28-37` uses `window.location.origin`; disabling credentialed CORS causes no same-origin viewer regression.
- `hemdov/infrastructure/adapters/deepseek_adapter.py:96-110` strict route already enforces `follow_redirects=False` and `trust_env=False` and sanitizes HTTP errors.
- `api/main.py:15-17` already sets `LITELLM_MODE=PRODUCTION`, `PYTHON_DOTENV_DISABLED=1`, and `LITELLM_LOCAL_MODEL_COST_MAP=True`.

---

## 2. Audit Synthesis (EGM Goldfish 4/4 + GPT-6.3 Astra Rounds 1–4)

### Round 1 — EGM Goldfish Swarm (`opencode-go/deepseek-v4.1-flash`, 4/4 completed)

| Reviewer Lens | Status | Key Findings Incorporated |
| :--- | :--- | :--- |
| **Design Critic Goldfish** | `completed` | Omit `secret_scanning_validity_checks` (422 on user-owned repos); PATCH settings separately. Add `TrustedHostMiddleware` + unconditional `allow_credentials=False` + fail-closed `ALLOW_NON_LOOPBACK_BIND`. Cover BOTH `deepseek_adapter.py` and `litellm_dspy_adapter.py` (`from None`). Migrate 2 hidden `scripts/data/` callsites. CI scans event ranges (full history has **626 findings across 61 commits** including `graphify-out/cache/stat-index.json`). Document `0644` prior exposure assumption. |
| **Codebase Details Goldfish** | `completed` | `SecretStr` breaks `isinstance(api_key, str)` in `deepseek_adapter.py:76` and `.startswith("sk-")` in `api/main.py:295`. Fix `CORS_ORIGINS=""` splitting into `[""]`. Update `start.cjs` and `.env.example`. Found `scripts/langchain/import_workflow.py` (`load_dotenv`) and `fetch_prompts.py` (global `os.environ` mutation). Never blanket-remove `git ls-files -i -c --exclude-standard` (`scripts/data/*` and `dashboard/scripts/data/*` are tracked source!). |
| **Implementation Readiness Goldfish** | `completed` | Single owner for `Makefile` (Worker 2). `.venv/bin/hf` instead of nonexistent `huggingface-cli`. Preserve Fish syntax in `scripts/setup_dspy_backend.sh`. Use `gitleaks git --pre-commit --staged` (`8.30.1`), not deprecated `protect --staged`. Forbid broad `make test`. Serialize Wave 2 git ops and `.env` cleanup. |
| **Structural & Guardrails Goldfish** | `completed` | NUL-safe `git diff --cached --diff-filter=ACMR -z --name-only` (repo has filenames with spaces/Unicode). Never run bare `gitleaks git .` (walks local `refs/t3/*` checkpoint refs). Added `*.db-wal`, `*.db-shm`, `*.sqlite*` alongside `/data/` and `graphify-out/`. |

### Round 4 — GPT-6.3 Astra v4 Findings (`B4–B5`, `M6–M8`, `N3–N5`, ALL Remediated in v5)

*(Prior confirmed-resolved items remain intact: `R1`, `R2`, `R5`, `R9`, `R10`, `R13`, `R14`, `R15`, `R16`, `B3`, `M2`, `M3`, `M5`.)*

| Round-4 ID | Severity | Resolution in v5 |
| :--- | :--- | :--- |
| **B4** | Blocker | Replaced ineffective `settings_customise_sources` / `model_config` shim with **`pydantic_settings.BaseSettings.__init__` wrapper** forcing `kwargs["_env_file"] = None` when `HEMDOV_DISABLE_DOTENV=1` — empirically verified against unmodified `hemdov.infrastructure.config.Settings` on `pydantic-settings 2.12.0` (`0` `.env` file opens, `env_file_seen = [None, None]`, `DEEPSEEK_API_KEY is None = True`). Added mandatory **Wave 0 active-isolation preflight** failing immediately if `.env` opens > 0 or socket block fails. Updated Worker 3 `Settings.__init__` to evaluate `HEMDOV_DISABLE_DOTENV` dynamically at instantiation time (not frozen class-level `model_config`). |
| **B5** | Blocker | Added read-only **`--print-resolved-config`** flag to `api/launcher.py` (delegated from `api/main.py:__main__`) printing non-secret JSON `{host, port, reload, provider, model}` and exiting `0` before binding sockets. Startup parity test creates an isolated temp project layout (`tmp_path / "proj"`) with `api/` and `hemdov/` symlinks/copies + synthetic `.env`, and spawns **3 fresh `.venv/bin/python` interpreters** (direct script, module launcher, reload-worker import) with `cwd=tmp_path/"proj"` and NO `PYTHONPATH` or `HEMDOV_DISABLE_DOTENV`. |
| **M6** | Major | `scripts/eval/ab_test_sonnet_deepseek.py` verifies BOTH PM2 process state (`pm2 jlist` for `raycast-ext-api`) AND `GET /health` before touching `.env`; **fails closed** on stopped or indeterminate backend state without modifying `.env`. Offline tests in `scripts/tests/test_ab_test_restore.py` cover stopped, indeterminate, running+healthy (success + exception), external-edit refusal, and restart-failure `EnvRestorationError`. |
| **M7** | Major | Unified snapshot exclusion policy into **one canonical recursive Python predicate `is_sensitive_path(rel_path: str) -> bool`** checking every path component (`name_lower.startswith(".env")` excluding only `.env.example`/`.env.template`, plus endings/basenames/key prefixes) with mandatory Wave 0 synthetic nested-path self-check before writing `captured-files.txt`. |
| **M8** | Major | Isolated persistence for ALL `lifespan` tests (`monkeypatch.chdir(tmp_path)` + `tmp_path/data` + `SQLITE_ENABLED=False` or temp `SQLITE_DB_PATH`) so repo `data/metrics.db` (`api/main.py:126-131`) and `data/prompt_history.db` are never touched. §5 live loopback verification runs from disposable `cwd="$TMP_RUN"` (`mktemp -d`), `SQLITE_ENABLED=false`, **`API_RELOAD=false`** (single deterministic `$SERVER_PID` for `lsof` and teardown), and removes `$TMP_RUN` via `trap`. |
| **N3** | Nit | Disposable hook smoke test explicitly creates `mkdir -p "$TMP/.githooks"`, copies candidate `.githooks/pre-commit`, `.gitleaks.toml`, and `.gitignore` using absolute `"$REPO_ROOT/..."` paths, verifies SHA-256 identity of all 3, sets `chmod +x` and `core.hooksPath`, and runs `git add -f .env.test`. |
| **N4** | Nit | Consistently distinguished **matched** vs **removed from index** everywhere: Decision #1=Yes is **68 matched / 67 removed from index**; Decision #1=No is **8 matched / 7 removed from index** (the 1 remaining matched file is the pre-existing unstaged deletion `coverage.json`). |
| **N5** | Nit | Added discriminating root `/data/` ignore assertions: **`data/probe.txt`** (positive `exit 0`, independent of `*.db`) and **`scripts/data/probe.txt`** (negative `exit 1`, proving `/data/` is anchored). |

### Round 5 — GPT-6.3 Astra v5 Findings (`B5`, `B4`, `M6`, `M8`, `N3` — ALL Remediated in v6)

| Round-5 ID | Severity | Resolution in v6 |
| :--- | :--- | :--- |
| **B5** | Blocker | Isolated startup project copies the complete verified local package closure **`api/`, `hemdov/`, `eval/`, and `shared/`** via `shutil.copytree` (ignoring `__pycache__`, `*.pyc` — physical copy avoids symlink dereferencing back to repo root); invokes original venv's absolute interpreter `os.path.abspath(sys.executable)` (preserving `.venv/bin/python` symlink without `.resolve()` so `pyvenv.cfg` remains active); asserts all 3 outputs equal exact expected synthetic dict `{"host": "127.0.0.1", "port": 19001, "reload": False, "provider": "ollama", "model": "synthetic-parity-model"}`. |
| **B4** | Major | `Settings.__init__` uses forced assignment **`values["_env_file"] = None`** (replacing `values.setdefault("_env_file", None)`) when `os.getenv("HEMDOV_DISABLE_DOTENV") == "1"`; tested directly without the Wave 0 shim in a fresh subprocess (`cwd=proj`, NO `PYTHONPATH`) covering both `Settings()` and `Settings(_env_file=".env")` with `0` `.env` opens. |
| **M6** | Major | Initial `/health` preflight in `scripts/eval/ab_test_sonnet_deepseek.py` requires strict **`dspy_configured is True`** (matching post-restoration!) before touching `.env`; added 6th lifecycle test in `scripts/tests/test_ab_test_restore.py` rejecting HTTP `200` + `dspy_configured: False` without modifying `.env`. |
| **M8** | Major | §5 live loopback connectivity launches `"$REPO_ROOT/.venv/bin/python" -m api.launcher` (absolute venv path, no `.resolve()`) from `cwd="$TMP_RUN"` via `( cd "$TMP_RUN" && exec env -i PATH="$PATH" HOME="$HOME" PYTHONPATH="$REPO_ROOT" HEMDOV_DISABLE_DOTENV=1 PYTHON_DOTENV_DISABLED=1 LITELLM_LOCAL_MODEL_COST_MAP=True LITELLM_TELEMETRY=False PYTHONDONTWRITEBYTECODE=1 LLM_PROVIDER=ollama SQLITE_ENABLED=false API_HOST=127.0.0.1 API_PORT="$PORT" API_RELOAD=false WEB_CONCURRENCY=1 "$REPO_ROOT/.venv/bin/python" -m api.launcher ) & SERVER_PID=$!`. |
| **N3** | Nit | §5 disposable hook smoke test case (2) asserts `git -C "$TMP" add -f .env.test` succeeds (`exit 0`), followed by `git -C "$TMP" commit -m "test"` failing (`exit 1` + `"Forbidden sensitive filename staged"`), and clarifies staging (`exit 0`) vs commit rejection (`exit 1`) across cases (2)–(5). |

### Round 6 — GPT-6.3 Astra v6 Finding (`M9` — Remediated in v7)

| Round-6 ID | Severity | Resolution in v7 |
| :--- | :--- | :--- |
| **M9** | Major | Replaced the unguarded `EXIT` trap (`wait "$SERVER_PID"` returns `143` when Uvicorn re-raises `SIGTERM`, aborting under `set -e` before `rm -rf "$TMP_RUN"`) with a `bash -euo pipefail` `cleanup()` `EXIT` trap that captures `local rc=$?` first, runs `set +e; trap - EXIT`, guards `${SERVER_PID:-}`, sends `kill -TERM "$SERVER_PID"`, explicitly handles `wait` status (`0\|143` expected; unexpected status logged and escalates `rc=1` only when `rc=0`), unconditionally removes `$TMP_RUN`, and exits with the preserved `$rc`. Post-subshell verification asserts `$PORT` has zero listener, `$TMP_RUN` is gone, and repo `data/` is untouched. |

### Round 7 — GPT-6.3 Astra v7 Findings (`M9` Ordering & Parent Postconditions — Remediated in v8)

| Round-7 ID | Severity | Resolution in v8 |
| :--- | :--- | :--- |
| **M9 (trap ordering)** | Major | Child `bash -euo pipefail` registers `SERVER_PID=""; cleanup() { ... }; trap cleanup EXIT` **before** `mkdir -p "$TMP_RUN/data"` so pre-launch failures (e.g., `mkdir` exit `17`) always invoke `cleanup()` and remove `$TMP_RUN`. |
| **M9 (parent-owned postconditions)** | Major | Parent `bash -euo pipefail` establishes `REPO_ROOT`, `PY="$REPO_ROOT/.venv/bin/python"`, unused `PORT`, and portable Python `os.stat` `DATA_BEFORE` **before** `TMP_RUN="$(mktemp -d)"` (with immediate parent fallback `trap 'rm -rf "${TMP_RUN:-}"' EXIT`), passes `$REPO_ROOT`, `$PORT`, `$TMP_RUN` to the child, captures `verify_rc`, executes all 3 postconditions (`! lsof ...`, `[ ! -e "$TMP_RUN" ]`, `[ "$DATA_BEFORE" = "$DATA_AFTER" ]`) regardless of `verify_rc`, and exits `verify_rc` if nonzero else `post_rc`. |
| **Portability (`stat`)** | Nit | Replaced BSD `stat -f` with portable Python `os.stat` / `stat.S_IMODE` (Nix GNU `stat` shadows `/usr/bin/stat` on `PATH`, where `stat -f` means `--file-system`). |

### Round 8 — GPT-6.3 Astra v8 Findings (Parent `errexit` Guards & Strict `lsof` Inspection — Remediated in v9)

| Round-8 ID | Severity | Resolution in v9 |
| :--- | :--- | :--- |
| **Parent `errexit` guard** | Major | Parent disables `set +e` immediately after capturing `verify_rc`, guards fallback `rm` and `DATA_AFTER` snapshot capture, and uses a guarded parent fallback `EXIT` trap (see §5.1), ensuring all 3 postconditions run and `verify_rc` is never overwritten (`17` stays `17` even if fallback `rm` exits `23` or snapshot exits `31`). |
| **Strict `lsof` inspection** | Major | Replaced negated `lsof` with explicit capture of exit status and combined stdout/stderr (see §5.1, refined with trailing sentinel in Round 9), accepting only expected no-listener (`rc == 1`, zero bytes output) and rejecting active listeners (`rc == 0`), missing binary (`rc == 127`), or error output. |

### Round 9 — GPT-6.3 Astra v9 Findings (Sentinel `lsof` Output & GFM Table Rendering — Remediated in v10)

| Round-9 ID | Severity | Resolution in v10 |
| :--- | :--- | :--- |
| **Sentinel `lsof` output check** | Major | Appended trailing sentinel `'X'` inside command substitution (`printf 'X'`) so newline-only diagnostics (e.g., `printf '\n' >&2`) are preserved on both Bash 3.2 and 5.3; §5.1 passes only when `lsof_rc == 1` and `lsof_raw == "X"`. |
| **GFM table rendering** | Major | Moved the complete loopback verification bash procedure into a fenced `bash` block (§5.1 below), removed all unescaped internal pipes across all GFM tables (rewriting `Script syntax & stubs` to use `if ! bash -n "$f"; then exit 1; fi`), and verified clean `pandoc -f gfm -t html` rendering with zero warnings and zero empty cells. |

### Round 10 — GPT-6.3 Astra v10 Findings (`PYTHONOPTIMIZE`, Byte-Exact `lsof` & Table Count — Remediated in v11)

| Round-10 ID | Severity | Resolution in v11 |
| :--- | :--- | :--- |
| **HTTP `400` check (`PYTHONOPTIMIZE`)** | Major | Replaced Python `assert resp.status == 400` in §5.1 with explicit conditional `if resp.status != 400: sys.exit(...)` so `PYTHONOPTIMIZE=1` cannot bypass the negative host-header check. |
| **Byte-exact `lsof` inspection** | Major | Replaced Bash command substitution in §5.1 with Python `subprocess.run(["lsof", "-nP", f"-iTCP:{sys.argv[1]}", "-sTCP:LISTEN"], capture_output=True)` enforcing `res.returncode == 1 and res.stdout == b"" and res.stderr == b""` (catching `OSError`), rejecting NUL bytes (`\x00`), newlines, warnings, `rc=0`, and missing `lsof`. |
| **Table count nit** | Nit | Replaced hardcoded `10` with `all GFM tables` in the Round 9 narrative. |

### Round 11 — GPT-6.3 Astra v11 Findings (Exclusive Listener PID & Redirect Rejection — Remediated in v12)

| Round-11 ID | Severity | Resolution in v12 |
| :--- | :--- | :--- |
| **Exclusive listener ownership** | Major | Replaced `lsof -Fp` piped into `grep -qx` in §5.1 with a Python `subprocess.run` readiness helper verifying `res.returncode == 0`, `res.stderr == b""`, zero NUL bytes, and `p_lines == [expected_pid]` (rejecting multi-PID output like `{42, 43}`, foreign PIDs, duplicates, and `lsof` errors). |
| **Direct HTTP `200` without redirects** | Major | Updated Node `fetch` in §5.1 to pass `{ redirect: "error", signal: AbortSignal.timeout(5000) }` so `3xx` redirects fail instead of following to a false-positive `200`. |

---

## 3. Architectural Decisions, Tradeoffs & Aduana Sign-Off

### Decisions Locked

| Topic | Decision | Tradeoff / Rationale |
| :--- | :--- | :--- |
| **Git history (`537d4ef`)** | **Option A (Selected):** Untrack `.claude/session.md` in `HEAD`; no force-push rewrite. | `sk-c9fe...0da0` is verified HTTP 401 dead. Avoids breaking branch SHAs/PRs. `origin/master:docs/handoff.md:35` retains the dead key until cleaned or archived. Option B (`git-filter-repo`) remains an optional future hygiene step. |
| **GitHub repo visibility** | Keep `public` + enable free GitHub security protections (subject to Aduana #2). | Preserves existing repo access while adding native Secret Scanning, Push Protection, and Dependabot. |
| **Prior `0644` `.env` exposure** | Single-user workstation assumption documented; `chmod 600` prevents future reads. | On a shared multi-user host, `chmod` does not revoke prior read access — active keys in `.env` should be rotated manually if multi-user exposure is in scope. |
| **Supported loopback & host contract** | **IPv4 loopback `127.0.0.1` + `localhost` + `testserver` only** (`Starlette 0.50.0` `trustedhost.py:40` splits `Host` at first colon and returns HTTP `400` on `[::1]:8001` and `127.0.0.2:8001`). | Matches `dashboard/` defaults (`http://localhost:8001`) without falsely advertising IPv6 or arbitrary loopback support. Real local `/health` fetches test both `localhost` and `127.0.0.1` on an ephemeral `$PORT` in §5.1. |
| **CORS & host safety** | `TrustedHostMiddleware(allowed_hosts=["127.0.0.1", "localhost", "testserver"])` + `allow_credentials=False` unconditionally + default `CORS_ORIGINS="http://localhost:8001,http://127.0.0.1:8001"`. | Blocks DNS rebinding and removes wildcard-with-credentials echoing. Raycast native extension bypasses browser CORS; same-origin `static/viewer.html` uses `window.location.origin`. |
| **App vs dependency dotenv suppression** | `PYTHON_DOTENV_DISABLED=1` = third-party libs only (`api/main.py:16`); **`HEMDOV_DISABLE_DOTENV=1`** = app `Settings.__init__` offline-test suppression only. | Prevents production startup from silently ignoring `.env` while keeping offline tests hermetic and supporting post-import `monkeypatch` tests. |
| **Single canonical launcher** | New `api/launcher.py` (with `--print-resolved-config`) invoked by `Makefile`, `start.cjs`, `scripts/test-deepseek.sh`, and `api/main.py:__main__` (with `sys.path` guard before `api.*` imports). | Eliminates split `process.env` vs `.env` config resolution, ensures `API_HOST`/`API_PORT` validation runs BEFORE `uvicorn` binds reload sockets, and preserves `NLaC` availability when any cloud key is absent/malformed. |
| **Secrets boundary** | `pydantic.SecretStr \| None` + single `Settings.get_secret()` / `resolve_api_key()` helper returning `str \| None`. | Protects `repr(settings)` and `model_dump(mode="json")` while keeping `deepseek_adapter.py`'s strict `isinstance(api_key, str)` invariant intact and preserving `lm.api_key` compatibility for `tests/test_anthropic_provider.py`. |
| **Sibling plan serialization** | **Execute Security Hardening FIRST**, then execute [2026-12-29-hexagonal-llm-decoupling-and-legacy-hardening.md](file:///Users/felipe_gonzalez/Developer/raycast_ext/docs/plans/2026-12-29-hexagonal-llm-decoupling-and-legacy-hardening.md) (pinned SHA-256 `49e36bb0bffa5b5fe40f2f3ef807a1cd7e6e6d0b57ad686732233b6eceb09ad1`, 605 lines). | Both plans touch `api/main.py` and `hemdov/infrastructure/adapters/deepseek_adapter.py`, and the sibling repairs readiness fixtures and alters exception contracts. Material edits to either plan invalidate prior approval until reconciled. |
| **Deferred drift** | `dashboard/__mocks__/@raycast/api.ts:26`, `dashboard/scripts/check-localhost-permission.sh:14`, `static/viewer.html:62`, `scripts/eval/ab_test_haiku_sonnet.py:19-20`, `scripts/test-deepseek-variability.sh:10`, `testsprite_tests/*.py`, and `ecosystem.config.cjs:4` (`raycast-backend-8000`) remain unchanged. | Keeps diff strictly scoped to security hardening; can be swept in a follow-up cleanup PR. |

### Open Decisions & Explicit Authorization Required at Plannotator Aduana Gate

> **Authorization recorded (`2026-12-29`):** All 3 recommended defaults below (`#1` Yes, `#2` Keep `public` + enable protections, `#3` Option A) were explicitly approved directly in chat (Plannotator closed at user request).

1. **Untrack `.zed/` (4 files with local absolute user paths) and `dashboard/coverage/` (56 generated report files, 1.8 MB) — in addition to the mandatory runtime artifacts (`.claude/session.md`, `.backend.pid`, `.coverage`, `dashboard/.npm/_update-notifier-last-checked`, `_ctx/plans/PLAN-2026-0001/*`)?**
   - `[x]` Yes — add `.zed/` and `dashboard/coverage/` to `.gitignore`: **68 matched / 67 removed from index** (pre-existing unstaged deletion `coverage.json` left untouched) *(Recommended)*
   - `[ ]` No — retain `.zed/` and/or `dashboard/coverage/` tracked (omit retained path(s) from `.gitignore`; retaining both yields **8 matched / 7 removed from index**, leaving `coverage.json` untouched)
2. **Repository visibility & explicit GitHub mutation authorization (`fegome90-cmd/prompt_raycast_ext`, account `fegome90-cmd`)?**
   - `[x]` Keep `public` AND authorize Worker 1 to enable `secret_scanning`, `secret_scanning_push_protection`, best-effort `secret_scanning_non_provider_patterns`, `vulnerability-alerts`, and `automated-security-fixes` *(preserving any pre-existing `paused` state)* *(Recommended)*
   - `[ ]` Switch repository to `private` *(re-evaluate feature availability before Worker 1 runs)*
   - `[ ]` Skip external GitHub API mutations in this run
3. **Git history cleanup for revoked key `sk-c9fe...0da0` (`537d4ef`)?**
   - `[x]` Option A — untrack `.claude/session.md` in `HEAD`, no history rewrite *(Recommended; key verified HTTP 401 dead)*
   - `[ ]` Option B — follow up separately with `git-filter-repo` + coordinated force-push (also covering `origin/master:docs/handoff.md`)

---

## 4. Swarm Execution Plan (Wave 0 → Wave 1 → Wave 2)

### Strict Safety Rules for All Workers
- Targeted edits only. **FORBIDDEN for workers:** `git checkout --`, `git restore`, `git reset`, any git index mutations, full-file rewrites of dirty files, `make test`, `make eval`, `make test-backend`, or executing live-network/mutating scripts (`scripts/test-deepseek.sh`, `scripts/eval/ab_test_sonnet_deepseek.py`, `scripts/setup_dspy_backend.sh`, `scripts/setup_hf_token.sh`).
- Preserve existing uncommitted edits (`.atl/` in `.gitignore`, DeepSeek strict route in `api/main.py` and `hemdov/infrastructure/config/__init__.py`, `deepseek-v4-flash` check in `scripts/test-deepseek.sh`, existing unstaged deletion of `coverage.json`).
- Never print raw values from `.env` or `.env.backup.ollama`.
- Never write raw secrets into tracked repository files, tests, logs, or VCS backup patches. **Narrow Orchestrator-only exception:** Wave 2's local `.env` recovery backup is authorized exclusively via atomic `O_CREAT|O_EXCL` mode-`0600` creation (`ENV_BACKUP="$(umask 077 && mktemp .env.backup.pre-hardening.XXXXXXXXXX)"`, ignored by `.env.*`, verified by post-change SHA-256 before rollback).

### File Ownership Matrix (Zero Collisions in Wave 1)

| Worker | Model | Exclusive Owned Files / Surface |
| :--- | :--- | :--- |
| **Worker 1 (`github-security`)** | `opencode-go/deepseek-v4.1-flash` | External only (`gh api` on `fegome90-cmd/prompt_raycast_ext`) + `<scratch>/github-prechange.json` / `<scratch>/github-changed.json` — **0 repo files** |
| **Worker 2 (`guardrails-ci`)** | `opencode-go/deepseek-v4.1-flash` | `.gitignore`, `.gitleaks.toml` *(new)*, `.githooks/pre-commit` *(new)*, `.github/scripts/resolve-scan-range.sh` *(new)*, `.github/workflows/secret-scan.yml` *(new)*, `Makefile` |
| **Worker 3 (`backend-secrets`)** | `opencode-go/deepseek-v4.1-flash` | `hemdov/infrastructure/config/__init__.py`, `api/launcher.py` *(new)*, `api/main.py`, `hemdov/infrastructure/adapters/litellm_dspy_adapter.py`, `hemdov/infrastructure/adapters/deepseek_adapter.py`, `scripts/data/generate_fewshot_dataset.py`, `scripts/data/fewshot/test_fewshot_compilation.py`, `scripts/eval/compare_quality_gates.py`, `scripts/tests/test_fewshot_backend.py`, `scripts/tests/test_fewshot_integration.py`, `tests/test_anthropic_provider.py`, `start.cjs`, `.env.example`, `tests/test_security_config.py` *(new)* |
| **Worker 4 (`scripts-hardening`)** | `opencode-go/deepseek-v4.1-flash` | `scripts/setup_dspy_backend.sh`, `scripts/setup_hf_token.sh`, `scripts/test-deepseek.sh`, `scripts/eval/ab_test_sonnet_deepseek.py`, `scripts/langchain/fetch_prompts.py`, `scripts/langchain/import_workflow.py`, `scripts/tests/langchain/test_fetch_prompts.py`, `scripts/tests/test_ab_test_restore.py` *(new)* |

*(No repo file appears in more than one worker row. `dashboard/.gitignore` needs no edits — root rules apply at all depths.)*

---

### Wave 0 — Recoverable Baseline Capture & Verified Offline Shim (Orchestrator)
1. Confirm sibling plan SHA-256 still equals `49e36bb0bffa5b5fe40f2f3ef807a1cd7e6e6d0b57ad686732233b6eceb09ad1` (stop & reconcile if changed).
2. Create a mode-`0700` backup directory inside the conversation scratch dir (`BACKUP_DIR="$(mktemp -d <scratch>/sec-baseline-XXXXXX)" && chmod 700 "$BACKUP_DIR"`).
3. **Canonical recursive non-secret patch capture (M7):** enumerate changed tracked paths via `git diff --name-only -z` and `git diff --cached --name-only -z`, and filter every path with **one canonical Python predicate** applied across all path components (`Path(rel_path).parts`):
   ```python
   def is_sensitive_path(rel_path: str) -> bool:
       for part in Path(rel_path).parts:
           low = part.lower()
           if low.startswith(".env") and low not in {".env.example", ".env.template"}:
               return True
           if low.endswith((".env", ".pem", ".key", ".p12", ".pfx", ".jks")):
               return True
           if low in {"secrets.json", "credentials.json", ".npmrc", ".pypirc"}:
               return True
           if low.startswith(("id_rsa", "id_ed25519")):
               return True
       return False
   ```
   Self-check `is_sensitive_path` on synthetic nested paths (`sub/.env.local`, `sub/.envrc`, `nested/.npmrc`, `nested/.pypirc`, `certs/dev.key` → `True`; `.env.example`, `sub/.env.template`, `api/main.py` → `False`). Write the reviewed non-secret paths to `"$BACKUP_DIR/captured-files.txt"` and capture `staged.patch` and `unstaged.patch` **strictly** over those explicit literal paths. Also save `baseline-status.txt`, `baseline-untracked.txt`, and `baseline-ignored-tracked.txt`.
4. **Unconditional cleanup-path index snapshot:** unconditionally record exact pre-change index entries for ALL Wave 2 cleanup paths (`.claude/session.md`, `.backend.pid`, `.coverage`, `dashboard/.npm/_update-notifier-last-checked`, `_ctx/plans/PLAN-2026-0001`, `dashboard/coverage`, `.zed`) using `git ls-files --stage -z -- <paths>` and saving each referenced blob via `git cat-file blob <sha>` into `"$BACKUP_DIR/staged-blobs/"` (regardless of whether any staged diff currently exists).
5. **Exact snapshots (`cp -p`) of owned untracked files & templates:** copy into `"$BACKUP_DIR/untracked-owned/"`:
   - `.env.example` *(tracked worker-owned template)*
   - `hemdov/infrastructure/adapters/deepseek_adapter.py`
   - `tests/test_deepseek_strict_route.py` *(read-only reference copy)*
   - `.git/hooks/pre-commit`
   - `git config --local --get core.hooksPath > "$BACKUP_DIR/baseline-hookspath.txt" || true`
6. **Pre-source offline isolation shim (B4 — empirically verified on `pydantic-settings 2.12.0`):** create mode-`0600` `"$BACKUP_DIR/offline-shim/sitecustomize.py"` that:
   - blocks outbound `socket.create_connection` and `socket.socket.connect` (raising `RuntimeError("Outbound network blocked in offline test")`), AND
   - wraps **`pydantic_settings.BaseSettings.__init__`** so that when `os.getenv("HEMDOV_DISABLE_DOTENV") == "1"`, it injects **`kwargs["_env_file"] = None`** **before** `DotEnvSettingsSource` is constructed at `pydantic_settings/main.py:374` (NOT in `settings_customise_sources`!).
7. **Mandatory Wave 0 active-isolation preflight (B4):** under the exact `env -i` + `PYTHONPATH="$BACKUP_DIR/offline-shim:."` command below, run a Python probe spying on `builtins.open` (counting `.env` opens) and calling `socket.create_connection(("127.0.0.1", 80), timeout=0.1)`: assert **`0` `.env` file opens**, **`settings.DEEPSEEK_API_KEY is None`**, and **socket denial raised `RuntimeError`**. **Abort Wave 0 immediately if any assertion fails!**
8. Capture fresh offline baseline of `tests/test_api_integration.py` (NO `ANTHROPIC_API_KEY` injected here!) with **strict exit-code validation** (reject `2/3/4/5` and empty collection) and **4-set XML output** (collected IDs, failures, errors, skips):
   ```bash
   set +e
   env -i PATH="$PATH" HOME="$HOME" \
     PYTHONPATH="$BACKUP_DIR/offline-shim:." \
     LITELLM_LOCAL_MODEL_COST_MAP=True \
     PYTHON_DOTENV_DISABLED=1 \
     HEMDOV_DISABLE_DOTENV=1 \
     LITELLM_TELEMETRY=False \
     PYTHONDONTWRITEBYTECODE=1 \
     .venv/bin/pytest -p no:cacheprovider tests/test_api_integration.py \
       --junitxml="$BACKUP_DIR/baseline-api-integration.xml" -q --tb=no \
       > "$BACKUP_DIR/baseline-api-integration.txt" 2>&1
   RC=$?
   set -e
   test "$RC" -eq 0 -o "$RC" -eq 1
   grep -qE '[0-9]+ (passed|failed)' "$BACKUP_DIR/baseline-api-integration.txt"
   ```

---

### Wave 1 — Parallel Execution (4 Workers on `opencode` → `opencode-go/deepseek-v4.1-flash`, `isolation: "shared"`)

#### Worker 1 — `github-security` (Explicitly Gated External GitHub Configuration)
Run ONLY if Aduana Decision #2 authorizes external GitHub API mutations:
1. Verify live session & repo metadata: `gh auth status` (account `fegome90-cmd`) and `gh api repos/fegome90-cmd/prompt_raycast_ext --jq '{visibility, permissions, security_and_analysis}'` → save to `"$BACKUP_DIR/github-prechange.json"`. Stop immediately if account, repo identity, or `ADMIN` permission does not match expectations.
2. Capture fresh pre-change state for dedicated endpoints (stop on ambiguous `401`/`403`/`5xx` access failures):
   - `GET /repos/fegome90-cmd/prompt_raycast_ext/vulnerability-alerts`: `204` = `enabled: true`, `404` = `enabled: false`.
   - `GET /repos/fegome90-cmd/prompt_raycast_ext/automated-security-fixes`: `200` = record **both** `enabled` and `paused` booleans explicitly (`{"enabled": ..., "paused": ...}`); `404` = `{"enabled": false, "paused": false}`.
3. Apply each mutation independently, logging exact HTTP status and body (do NOT interpret every HTTP `422` as an entitlement limitation — inspect response message). **Paused-state rule:** if `automated-security-fixes` pre-change state has `paused == true`, **SKIP mutating it** and record it under `unchanged` (do NOT unpause or disable without separate authorization!).
   - `PATCH /repos/fegome90-cmd/prompt_raycast_ext` → `{"security_and_analysis":{"secret_scanning":{"status":"enabled"}}}`
   - `PATCH /repos/fegome90-cmd/prompt_raycast_ext` → `{"security_and_analysis":{"secret_scanning_push_protection":{"status":"enabled"}}}`
   - Best-effort `PATCH /repos/fegome90-cmd/prompt_raycast_ext` → `{"security_and_analysis":{"secret_scanning_non_provider_patterns":{"status":"enabled"}}}` *(DO NOT send `secret_scanning_validity_checks`)*
   - `PUT /repos/fegome90-cmd/prompt_raycast_ext/vulnerability-alerts` (`204` = success)
   - `PUT /repos/fegome90-cmd/prompt_raycast_ext/automated-security-fixes` (`204` = success; ONLY if pre-change was `enabled == false` AND `paused == false`)
4. **Reconfirm every transition with a follow-up `GET`** and write `"$BACKUP_DIR/github-changed.json"` containing separate `"unchanged"` and `"transitioned"` maps (exact pre- and post-states). Report full vs partial success.

#### Worker 2 — `guardrails-ci` (`.gitignore`, `gitleaks`, Pre-commit, CI Range Resolver & Workflow, `Makefile`)
1. **`.gitignore`** *(preserve uncommitted `.atl/` line)*:
   - Replace `.env`, `.env.local`, `.env.backup*` with:
     ```gitignore
     .env
     .env.*
     !.env.example
     !.env.template
     ```
   - Fix `data/` → `/data/` (keeps root `data/` DBs ignored without hiding `scripts/data/`, `dashboard/scripts/data/`, `tests/data/`).
   - Add sections for:
     - Secrets/keys/certs: `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `secrets.json`, `credentials.json`, `.npmrc`, `.pypirc`, `id_rsa*`, `id_ed25519*`
     - Databases & SQLite sidecars (exact match with hook): `*.db`, `*.db-wal`, `*.db-shm`, `*.sqlite*`
     - Python/tooling/runtime: `.venv/`, `venv/`, `.pytest_cache/`, `.ruff_cache/`, `.coverage`, `dashboard/.npm/`, `.raycast-dev.pid`, `.zcode/`, `.trifecta/`, `.pi-subagents/`, `graphify-out/`
     - **Decision #1 conditional entries:** include `dashboard/coverage/` and `.zed/` in `.gitignore` **ONLY** if Aduana Decision #1 approved untracking them; omit any path Decision #1 keeps tracked.
2. **`.gitleaks.toml`** *(Gitleaks `8.30.1`, valid Go RE2 — NO Perl lookaheads `(?!`)*:
   - `[extend]` with `useDefault = true`.
   - Custom `[[rules]]`:
     - `id = "deepseek-api-key"`, `regex = '''(?i)\bsk-[a-f0-9]{32}\b'''`
     - `id = "langsmith-api-key"`, `regex = '''\blsv2_[A-Za-z0-9_-]{20,}'''`
   - **Two independent top-level `[[allowlists]]` blocks** (valid plural schema in v8.30.1; NEVER `[[rules.allowlists]]` at file bottom; NEVER combine `paths` + `regexes` under `condition = "AND"`):
     - Block 1 (`paths` only — runtime/cache files, NEVER whole `docs/` or `tests/`): `'''^\.env$'''`, `'''^\.env\.backup\.'''`, `'''^\.venv/'''`, `'''^venv/'''`, `'''^dashboard/node_modules/'''`, `'''^graphify-out/cache/stat-index\.json$'''`.
     - Block 2 (`regexes` only with `regexTarget = "secret"` — exact synthetic placeholders): `'''^abc123def456$'''`, `'''^sk-tu-api-key-aqui$'''`, `'''^sk-your-api-key-here$'''`, `'''^sk-x{10,}$'''`, `'''^lsv2_test_key$'''`, `'''^lsv2_env_key$'''`.
     - Do **NOT** globally allowlist `sk-c9fe...0da0`.
3. **`.githooks/pre-commit`** *(executable `chmod +x`, mode `100755`)*:
   - Resolve `ROOT="$(git rev-parse --show-toplevel)"`.
   - **Staged manifest check (no working-tree `grep`!):** if `git cat-file -e :dashboard/package.json 2>/dev/null`, pipe `git show :dashboard/package.json` into Python `json.loads` and assert `data.get("localhost") is True` (exit `1` with explicit `"Missing localhost permission"` message if missing/false/invalid JSON).
   - NUL-safe filename blocklist over `git diff --cached --diff-filter=ACMR -z --name-only` (handles spaces and Unicode filenames like `dashboard/assets/Ícono minimalista en tonos fríos.png` and `docs/Análisis Técnico de Prompting SOTA.pdf`), using patterns aligned identically with `.gitignore`: `.env`, `.env.*` (except `.env.example`, `.env.template`), `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.db`, `*.db-wal`, `*.db-shm`, `*.sqlite*`, `secrets.json`, `credentials.json`, `.npmrc`, `.pypirc`, `id_rsa*`, `id_ed25519*` — exiting `1` with explicit `"Forbidden sensitive filename staged"` message.
   - Require `gitleaks` (fail closed with `brew install gitleaks` hint unless explicit `SKIP_GITLEAKS=1` override is set).
   - Run `gitleaks git --pre-commit --staged --config "$ROOT/.gitleaks.toml" --redact --no-banner --exit-code 42`: exit `0` = allow; exit `42` = block with `"Secret detected in staged changes"`; any other nonzero = block with `"Gitleaks configuration or execution error"`.
4. **`.github/scripts/resolve-scan-range.sh`** *(executable `chmod +x`, pure `bash`, strict disjoint precedence emitting `SCAN_MODE`, `REV_ARGS` separate from merge-aware **`LOG_OPTS`** prefixed with **`-m`** without `--first-parent`)*:
   1. `pull_request` (same-repo & fork): require immutable `BASE_SHA` and `HEAD_SHA`, verify both exist locally (`git cat-file -e`), emit `SCAN_MODE=range`, `REV_ARGS=("${BASE_SHA}..${HEAD_SHA}")`, `LOG_OPTS="-m ${BASE_SHA}..${HEAD_SHA}"`.
   2. `push` deleted ref (`AFTER == 0000...`): emit `SCAN_MODE=skip`, reason `"deleted ref"`.
   3. `push` **initial default-branch push** (`BEFORE == 0000...` AND `REF == refs/heads/${DEFAULT_BRANCH}`) *(evaluated BEFORE ordinary new-branch check!)*: compute `COUNT="$(git rev-list --count "$AFTER")"`; if `COUNT <= 50`, emit `SCAN_MODE=range`, `REV_ARGS=("$AFTER")`, `LOG_OPTS="-m ${AFTER}"`; else emit `SCAN_MODE=range`, `REV_ARGS=(-n 50 "$AFTER")`, `LOG_OPTS="-m -n 50 ${AFTER}"`.
   4. `push` ordinary new branch (`BEFORE == 0000...` AND `REF != refs/heads/${DEFAULT_BRANCH}`): verify `origin/${DEFAULT_BRANCH}` exists; compute `COUNT="$(git rev-list --count "origin/${DEFAULT_BRANCH}..${AFTER}")"`; if `COUNT == 0`, emit `SCAN_MODE=skip`, reason `"new branch at default tip"`; else emit `SCAN_MODE=range`, `REV_ARGS=("origin/${DEFAULT_BRANCH}..${AFTER}")`, `LOG_OPTS="-m origin/${DEFAULT_BRANCH}..${AFTER}"`.
   5. `push` ordinary reachable nonzero `BEFORE`: compute `COUNT="$(git rev-list --count "${BEFORE}..${AFTER}")"`; if `COUNT == 0`, emit `SCAN_MODE=skip`, reason `"no new commits"`; else emit `SCAN_MODE=range`, `REV_ARGS=("${BEFORE}..${AFTER}")`, `LOG_OPTS="-m ${BEFORE}..${AFTER}"`.
   6. `push` force-push (unreachable `BEFORE`): compute `COUNT="$(git rev-list --count "$AFTER")"`; if `COUNT <= 50`, emit `SCAN_MODE=range`, `REV_ARGS=("$AFTER")`, `LOG_OPTS="-m ${AFTER}"`; else emit `SCAN_MODE=range`, `REV_ARGS=(-n 50 "$AFTER")`, `LOG_OPTS="-m -n 50 ${AFTER}"` (with non-silent warning).
5. **`.github/workflows/secret-scan.yml`**:
   - Trigger on `push` and `pull_request`; `permissions: contents: read`.
   - `actions/checkout@v4` with `fetch-depth: 0` (for `pull_request`, fetch `github.event.pull_request.base.sha` and `head.sha` explicitly when needed; safe for fork PRs with zero write tokens).
   - Download pinned **`gitleaks_8.30.1_linux_x64.tar.gz`** and verify exact SHA-256 **`551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb`** via `sha256sum -c` before extracting and executing.
   - Invoke `.github/scripts/resolve-scan-range.sh`; if `SCAN_MODE=skip`, print documented reason and exit `0`; if `SCAN_MODE=range`, parse `REV_ARGS` as separate argv tokens, verify `git rev-list --count "${REV_ARGS[@]}"` > 0, and run `gitleaks git --config .gitleaks.toml --log-opts="$LOG_OPTS" --redact --no-banner --exit-code 42` (distinguishing `42` = leak vs other nonzero = config/exec error; never bare `gitleaks git .`, never `--staged` in CI).
6. **`Makefile`** *(single owner)*:
   - Update `.PHONY` with `install-hooks` and `security-check`.
   - `backend:` route through `$(PYTHON) -m api.launcher`.
   - `dev:` route through `pm2 start $(PYTHON) --name $(PM2_NAME) -- -m api.launcher`.
   - `env:` use `install -m 600 .env.example .env` when absent; `chmod 600 .env` when already present.
   - `install-hooks:` run `chmod +x .githooks/pre-commit && git config --local core.hooksPath .githooks`.
   - `security-check:` verify `core.hooksPath` is `.githooks`, verify `.env` mode is `600` (if present) via `$(PYTHON)` `stat.S_IMODE` (portable across GNU/BSD `stat`), verify `git ls-files -i -c --exclude-standard` contains ONLY pre-existing unstaged deletion `coverage.json` (plus any path retained by Aduana Decision #1), and run `gitleaks git --pre-commit --staged --config .gitleaks.toml --redact --no-banner --exit-code 42` (exit `0` = pass; `42` = leak; other nonzero = error).

#### Worker 3 — `backend-secrets` (Canonical Launcher, Config, Middleware, Adapters, Callsites & Offline Tests)
1. **`hemdov/infrastructure/config/__init__.py`** *(preserve `DEEPSEEK_API_BASE`)*:
   - Import `SecretStr` from `pydantic`.
   - Change the 6 fields (`LLM_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `HEMDOV_ANTHROPIC_API_KEY`) to `SecretStr | None = None`.
   - **Dynamic dedicated app dotenv flag (B4):** override `Settings.__init__(self, **values)` so that when `os.getenv("HEMDOV_DISABLE_DOTENV") == "1"`, it uses forced assignment **`values["_env_file"] = None`** (NEVER `setdefault`, so explicit `_env_file=".env"` overrides cannot bypass offline suppression) before calling `super().__init__(**values)` (**NEVER** checking `PYTHON_DOTENV_DISABLED`!). Works identically for import-time instantiation AND post-import `monkeypatch` re-instantiation!
   - Add `get_secret(self, name: str) -> str | None` and `resolve_api_key(self, *names: str) -> str | None` returning unwrapped plaintext `str` (handling `None` and empty/whitespace strings cleanly).
   - Change defaults: `API_HOST: str = "127.0.0.1"`, `ALLOW_NON_LOOPBACK_BIND: bool = False`, `CORS_ORIGINS: str = "http://localhost:8001,http://127.0.0.1:8001"`.
   - Add `parsed_cors_origins(self) -> list[str]` (empty/whitespace → `[]`, never `[""]`; otherwise split on `,`, strip, drop empties).
   - Add `is_allowed_bind_host(host: str) -> bool` returning `host.strip().lower() in {"127.0.0.1", "localhost"}` *(IPv4 loopback + `localhost` only, matching Starlette `0.50.0` `TrustedHostMiddleware`)*.
2. **`api/launcher.py` *(new — single canonical server launcher)***:
   - Ensure repository root is on `sys.path` before importing project modules.
   - Expose `validate_server_binding(settings: Settings) -> None`:
     - Fatal `ValueError` if not `(1024 <= settings.API_PORT <= 65535)`.
     - Fatal `ValueError` if `not is_allowed_bind_host(settings.API_HOST) and not settings.ALLOW_NON_LOOPBACK_BIND`.
     - Logs host/port/provider/model ONLY (never keys or prefixes).
   - Expose `main(argv: list[str] | None = None) -> None`:
     - Load `settings` and call `validate_server_binding(settings)` **BEFORE** calling `uvicorn.run(...)`!
     - **Diagnostic parity flag (B5):** support **`--print-resolved-config`** — prints non-secret JSON `{"host": settings.API_HOST, "port": settings.API_PORT, "reload": settings.API_RELOAD, "provider": settings.LLM_PROVIDER, "model": settings.LLM_MODEL}` to stdout and returns `0` **without** binding any socket!
     - Otherwise invoke `uvicorn.run("api.main:app", host=settings.API_HOST, port=settings.API_PORT, reload=settings.API_RELOAD)`.
   - Guard with `if __name__ == "__main__": main()`.
3. **`api/main.py`** *(preserve all uncommitted DeepSeek strict route edits & env flags)*:
   - **Direct-script `sys.path` bootstrap:** immediately after stdlib imports and **BEFORE** `from api.*` imports (`:27`), insert `str(Path(__file__).resolve().parent.parent)` into `sys.path` if not already present (guarded so `python api/main.py` works without pre-set `PYTHONPATH`).
   - Keep `os.environ["PYTHON_DOTENV_DISABLED"] = "1"` at `:16` strictly for third-party dependency suppression (does NOT affect `Settings`, which only checks `HEMDOV_DISABLE_DOTENV`).
   - Add `from starlette.middleware.trustedhost import TrustedHostMiddleware`.
   - Add `TrustedHostMiddleware(allowed_hosts=["127.0.0.1", "localhost", "testserver"])` *(IPv4 loopback + `localhost` + TestClient; `[::1]` intentionally out of scope on Starlette `0.50.0`)*.
   - Configure `CORSMiddleware` with `allow_origins=settings.parsed_cors_origins()` and `allow_credentials=False` unconditionally.
   - **Unified recoverable provider readiness:** add `_is_locally_valid_key(key: str | None, *, prefix: str | None = None) -> bool` checking non-empty, no whitespace, and optional prefix (`"sk-"` for DeepSeek). In `lifespan()`, use `settings.resolve_api_key(...)` for ALL 4 cloud providers (`deepseek`, `openai`, `anthropic`, `gemini`). When credentials are missing or locally malformed, log a warning (zero key data), set `lm = None` and `app.state.legacy_available = False`, and keep local `NLaC` available (`nlac_available = True`, `provider_auth_status = "not_verified"`). Never perform remote auth checks at startup.
   - Keep module import side-effect-free (no fatal exits on import).
   - Delegate `if __name__ == "__main__":` directly to `from api.launcher import main; main()` (forwarding `sys.argv[1:]`, so `python api/main.py --print-resolved-config` works cleanly).
4. **`hemdov/infrastructure/adapters/litellm_dspy_adapter.py`**:
   - Defensive `_unwrap_key(value)` helper supporting `SecretStr | str | None`.
   - Keep `self.api_key` attribute compatible with `tests/test_anthropic_provider.py` (`lm.api_key == ...`).
   - Do **NOT** store plaintext `api_key` inside `self.default_params`; inject at `self.litellm.completion(...)` call time only. **Explicitly preserve `extra_body` extraction (`:63-69`)** independently of `api_key`!
   - Add masked `__repr__` hiding `api_key` (never prints key value).
   - Replace nonexistent `dspy.LMError` in `basic_request` with `RuntimeError` (matching `__call__`).
   - **Complete 28/28 LiteLLM `1.80.11` exception coverage:** catch `(openai.OpenAIError, litellm.exceptions.BudgetExceededError, litellm.exceptions.GuardrailRaisedException, litellm.exceptions.BlockedPiiEntityError, litellm.exceptions.GuardrailInterventionNormalStringError, ConnectionError, TimeoutError, ValueError, RuntimeError)` (no broad `except Exception:`). Scrub key substrings (`sk-...`, `lsv2_...`, and `self.api_key`), and raise sanitized `RuntimeError(...) from None` so `exc_info=True` in `api/exception_utils.py` cannot leak raw headers/keys.
5. **`hemdov/infrastructure/adapters/deepseek_adapter.py`**:
   - Preserve `strict_api_route` `isinstance(api_key, str)` check and `RuntimeError` contract intact (do NOT assert `default_params` here — class has none).
   - Add masked `__repr__` hiding key fields.
   - Scrub key patterns and raise `from None` in non-strict `_request_with_retry` paths so exception chains never leak raw keys under `exc_info=True`.
6. **Migrate all 5 remaining script callsites + 1 stale docstring:**
   - `scripts/data/generate_fewshot_dataset.py:165` → `settings.get_secret("DEEPSEEK_API_KEY")`
   - `scripts/data/fewshot/test_fewshot_compilation.py:86` → `settings.get_secret("DEEPSEEK_API_KEY")`
   - `scripts/eval/compare_quality_gates.py:222` → `settings.get_secret("DEEPSEEK_API_KEY")`
   - `scripts/tests/test_fewshot_backend.py:53` → `settings.get_secret("DEEPSEEK_API_KEY")`
   - `scripts/tests/test_fewshot_integration.py:155,161` → `anthropic_key = settings.get_secret("ANTHROPIC_API_KEY")`
   - `tests/test_anthropic_provider.py:99` (docstring example) → `settings.resolve_api_key("ANTHROPIC_API_KEY", "HEMDOV_ANTHROPIC_API_KEY", "LLM_API_KEY")`
7. **`start.cjs` & `.env.example`**:
   - `start.cjs`: replace hardcoded `uvicorn`, `'0.0.0.0'`, `'8000'` with `spawn('uv', ['run', 'python', '-m', 'api.launcher'], ...)` (single source of truth in Python `Settings`).
   - `.env.example`: align `API_HOST=127.0.0.1`, `API_PORT=8001`, add `ALLOW_NON_LOOPBACK_BIND=false` and `CORS_ORIGINS=http://localhost:8001,http://127.0.0.1:8001`.
8. **`tests/test_security_config.py` *(new, strictly offline + isolated persistence)*:**
   - Rely on `<scratch>/offline-shim/sitecustomize.py` / pre-import socket denial + `HEMDOV_DISABLE_DOTENV=1` + cleared env vars **BEFORE** importing `hemdov.infrastructure.config` or `api.main`.
   - Separate `SecretStr` assertions: `isinstance(s.DEEPSEEK_API_KEY, SecretStr)`, plaintext absent from `repr(s)` and `str(s)`, `isinstance(s.model_dump()["DEEPSEEK_API_KEY"], SecretStr)` (Python mode), and `s.model_dump(mode="json")["DEEPSEEK_API_KEY"] == "**********"` (JSON mode).
   - **Isolated subprocess startup parity harness (B5 + B4):** copy the complete verified local package closure (`api/`, `hemdov/`, `eval/`, and `shared/`) via `shutil.copytree(..., ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))` into `tmp_path / "proj"` (physical copy avoids `Path(__file__).resolve()` escaping via symlinks) + write synthetic `.env` (`LLM_PROVIDER=ollama`, `LLM_MODEL=synthetic-parity-model`, `API_HOST=127.0.0.1`, `API_PORT=19001`, `API_RELOAD=false`). Use `venv_python = os.path.abspath(sys.executable)` (absolute `<REPO_ROOT>/.venv/bin/python`, **without** `.resolve()` so `pyvenv.cfg` remains active). Run **3 fresh subprocesses** with `cwd=str(tmp_path / "proj")`, sanitized `env` (`PATH`, `HOME`, `LITELLM_LOCAL_MODEL_COST_MAP=True`, `LITELLM_TELEMETRY=False`, `PYTHONDONTWRITEBYTECODE=1`; NO `PYTHONPATH`, NO `HEMDOV_DISABLE_DOTENV`, NO Wave 0 shim):
     1. `[venv_python, "api/main.py", "--print-resolved-config"]`
     2. `[venv_python, "-m", "api.launcher", "--print-resolved-config"]`
     3. `[venv_python, "-c", "import importlib, json; m = importlib.import_module('api.main'); s = m.settings; print(json.dumps({'host': s.API_HOST, 'port': s.API_PORT, 'reload': s.API_RELOAD, 'provider': s.LLM_PROVIDER, 'model': s.LLM_MODEL}))"]`
     Assert all 3 exit `0` AND **each parsed JSON equals the exact expected synthetic dict** `{"host": "127.0.0.1", "port": 19001, "reload": False, "provider": "ollama", "model": "synthetic-parity-model"}` (not merely mutual equality!). Also run a **4th fresh subprocess** (`cwd=str(tmp_path / "proj")`, sanitized `env` with `HEMDOV_DISABLE_DOTENV="1"`, **NO `PYTHONPATH` and NO Wave 0 shim**) spying on `builtins.open` for `.env`, instantiating **both** `Settings()` AND `Settings(_env_file=".env")`, asserting **`0` `.env` file opens** and default values (`API_HOST == "127.0.0.1"`, `API_PORT == 8001`, `LLM_PROVIDER == "ollama"`, `LLM_MODEL != "synthetic-parity-model"`).
   - Test `get_secret` / `resolve_api_key`, `parsed_cors_origins` (`""` → `[]`, whitespace → `[]`, trimmed list), `is_allowed_bind_host` (`127.0.0.1`/`localhost` True; `0.0.0.0`/`::1`/`127.0.0.2` False), and `validate_server_binding` (rejects non-loopback without opt-in and bad ports BEFORE calling `uvicorn.run`).
   - Confirm `start.cjs` invokes `-m api.launcher` without hardcoded `0.0.0.0`/`8000`.
   - Test `TrustedHostMiddleware` (`Host: evil.example` → `400`, `Host: [::1]:8001` → `400`, `localhost:8001` / `127.0.0.1:8001` / `testserver` → `200`) and `CORSMiddleware` (`access-control-allow-credentials` absent).
   - **Isolated persistence for ALL `lifespan` tests (M8):** use `monkeypatch.chdir(tmp_path)`, `(tmp_path / "data").mkdir()`, and `SQLITE_ENABLED=False` (or temp `SQLITE_DB_PATH`) so repo `data/metrics.db` and `data/prompt_history.db` are never created or modified! Assert recoverable startup (`lm is None`, `app.state.legacy_available is False`, `nlac_available is True`) for **ALL 4 cloud providers** (`deepseek`, `openai`, `anthropic`, `gemini`) with missing and locally malformed keys, zero outbound calls.
   - Test `SecretStr` unwrapped cleanly into `create_deepseek_adapter(..., strict_api_route=True)` (mocked `httpx.MockTransport`).
   - **Adapter-specific assertions:**
     - `LiteLLMDSPyAdapter` & `PromptImproverLiteLLMAdapter`: `api_key` absent from `default_params`, `extra_body` preserved, masked `__repr__`, mocked `openai.AuthenticationError` + non-OpenAI `litellm.exceptions` (`BudgetExceededError`, `BlockedPiiEntityError`, `GuardrailInterventionNormalStringError`) in BOTH `basic_request()` and `__call__()` → sanitized `RuntimeError`, zero secret substrings in `traceback.format_exc()` AND `caplog.text`.
     - `DeepSeekDSPyAdapter` (no `default_params` assertion!): masked `__repr__`, strict `isinstance(api_key, str)`, mocked non-strict SDK exception → sanitized `RuntimeError`, zero secret substrings in `traceback.format_exc()` AND `caplog.text`.

#### Worker 4 — `scripts-hardening` (Aux Scripts, LangChain Env Isolation & Unit Tests)
1. **`scripts/setup_dspy_backend.sh`** *(KEEP `#!/usr/bin/env fish` syntax!)*:
   - Use `umask 077` before `cp .env.example .env` AND `chmod 600 .env` (covers existing `.env` too).
2. **`scripts/setup_hf_token.sh`** *(`chmod +x`, mode `100755`)*:
   - Remove the duplicate bash `read` token prompt completely!
   - Check `[ -t 0 ]` (fail loudly with message if non-interactive TTY).
   - Delegate interactive login directly to `.venv/bin/hf auth login` (with `command -v hf` fallback; zero `--token` in argv, zero `HF_TOKEN` env export).
   - Update printed download command to `.venv/bin/hf download mradermacher/Novaeus-Promptist-7B-Instruct-i1-GGUF` and remove hardcoded `~/.huggingface/token` claim.
3. **`scripts/test-deepseek.sh`** *(preserve uncommitted `deepseek-v4-flash` diff)*:
   - Anchor `.env` lookups (`grep -q '^LLM_PROVIDER=deepseek$' .env`, `grep -m1 '^DEEPSEEK_API_KEY=' .env | cut -d'=' -f2- | tr -d '\r'`).
   - Pass `Authorization: Bearer ...` via `curl -K -` on stdin (NEVER `-H "Authorization: Bearer $API_KEY"` in argv).
   - Launch backend via canonical `.venv/bin/python -m api.launcher` (handles `PYTHONPATH` and reads `Settings`) and poll `http://127.0.0.1:${API_PORT:-8001}/health`.
4. **`scripts/eval/ab_test_sonnet_deepseek.py`** *(canonical model + fail-closed initial-state guard + full byte/process restoration — **M6**)*:
   - Update line 266 and result labels from `deepseek-v4-flash` to canonical **`deepseek-flash`** (matching `deepseek_adapter.py:72-75` strict route!).
   - **Verified initial process state (M6):** before touching `.env`, inspect BOTH PM2 (`pm2 jlist` confirming `raycast-ext-api` status is `"online"`) AND `GET /health` (`200`, **`dspy_configured is True`**, `provider` & `model` present — matching post-restoration!). **Fail closed without modifying `.env`** if the backend is **stopped**, **indeterminate** (e.g., PM2 not online, or PM2 online while `/health` fails), OR **degraded/unconfigured** (`HTTP 200` with `dspy_configured=False`), printing `"Start and verify backend with 'make dev' before running A/B test"`.
   - Once verified running & healthy, capture exact original `.env` **raw bytes** + `orig_digest` (`last_written_digest = orig_digest`) + original `provider`/`model`.
   - In `switch_provider(provider, model)`:
     - verify current `.env` SHA-256 equals `last_written_digest` before writing (refuse to overwrite intervening external edits),
     - write atomically via same-directory temp file (`0600`), fsync, `os.replace()`, and immediately update `last_written_digest`,
     - fail loudly if `LLM_PROVIDER=` or `LLM_MODEL=` is missing,
     - check `subprocess.run(["make", "restart"], ...).returncode == 0` (fail loudly on nonzero!),
     - verify `/health` returns `provider == provider` AND **`model == model`** AND `dspy_configured is True`.
   - In `try ... finally`:
     - verify current `.env` SHA-256 equals `last_written_digest`, restore exact original `.env` **raw bytes** atomically (`0600`),
     - run `make restart` (assert `returncode == 0`) & verify `/health` matches original `provider` + `model` + `dspy_configured is True`,
     - raise a distinct `EnvRestorationError` (or chain clearly without masking a benchmark exception) if restoration fails.
5. **`scripts/langchain/import_workflow.py` & `scripts/langchain/fetch_prompts.py`**:
   - In `import_workflow.py`: replace global `load_dotenv(project_root / ".env")` with `dotenv_values(project_root / ".env")`, extracting ONLY `LANGSMITH_API_KEY` / `LANGCHAIN_API_KEY` and passing explicitly to `LangChainHubFetcher(api_key=...)`.
   - In `fetch_prompts.py`: remove permanent `os.environ["LANGSMITH_API_KEY"]` / `os.environ["LANGCHAIN_API_KEY"]` mutation in `__init__`. Preserve public Hub fetch behavior by default (`fetch_by_handles(self, handles: list[str], *, authenticated: bool = False)`), keeping `os.environ` untouched/restored in `finally` and passing explicit `api_key` only when `authenticated=True`.
6. **`scripts/tests/langchain/test_fetch_prompts.py`**:
   - Replace env-mutation assertions (`:28-29`) with **env-preservation assertions** (verifying pre-existing `os.environ` values are unchanged after init and fetch).
   - Test `explicit > LANGSMITH_API_KEY > LANGCHAIN_API_KEY` precedence.
   - Add mocked `fetch_by_handles` tests (injecting a fake `langchain_classic` module in `sys.modules`, since it is absent from `.venv`) covering public fetch success, authenticated opt-in, failure path, and env restoration.
7. **`scripts/tests/test_ab_test_restore.py` *(new — M3, M4, M6 offline lifecycle tests)***:
   - Mock **every network entry point (`requests.get` AND `requests.post`) AND `subprocess.run`** against a temporary synthetic `.env`.
   - Assert canonical `deepseek-flash` model label and `/health` check requiring BOTH `provider` AND `model` equality (matching real `/health` response shape).
   - Test ALL **6** lifecycle cases:
     1. Initially **stopped** backend → rejected BEFORE touching `.env` (bytes/mtime unchanged, zero `make restart` calls).
     2. **Indeterminate** backend (PM2 online, `/health` failing) → rejected BEFORE touching `.env`.
     3. **Degraded / unconfigured** backend (PM2 `"online"` + `/health` HTTP `200` with `dspy_configured: False`) → rejected BEFORE touching `.env` (bytes/mtime unchanged, zero `make restart` calls).
     4. Initially **running & healthy** backend (`dspy_configured: True`) → both switches pass `last_written_digest`; `finally` restores exact original bytes + restarts + verifies `/health` on both success and mid-run exception.
     5. Intervening external `.env` edit → aborted without overwrite.
     6. Nonzero `make restart` or failed restoration → raises distinct `EnvRestorationError` without silently masking a benchmark failure.

---

### Wave 2 — Serialized Git Ops, Local `.env` Hygiene & Verification Gate (Orchestrator)
Run ONLY after all authorized Wave 1 workers report `completed`:
1. **Git index cleanup (NEVER untrack `scripts/data/*` or `dashboard/scripts/data/*`!):**
   - Mandatory (**7 removed from index**):
     - `git rm --cached .claude/session.md .backend.pid .coverage dashboard/.npm/_update-notifier-last-checked`
     - `git rm -r --cached _ctx/plans/PLAN-2026-0001`
   - Conditional per Aduana Decision #1 (**+60 removed from index → 67 total removed / 68 matched** when Yes):
     - `git rm -r --cached dashboard/coverage .zed` for each approved path only.
   - Leave pre-existing unstaged deletion `coverage.json` untouched (the 1 remaining matched entry).
2. **Activate versioned hooks:**
   - `make install-hooks` (`chmod +x .githooks/pre-commit && git config --local core.hooksPath .githooks`).
3. **Local `.env` hygiene (runs AFTER Worker 3 offline tests pass):**
   - Exclusive mode-`0600` recovery backup (`O_CREAT|O_EXCL`):
     ```bash
     ENV_BACKUP="$(umask 077 && mktemp .env.backup.pre-hardening.XXXXXXXXXX)"
     cat .env > "$ENV_BACKUP"
     chmod 600 "$ENV_BACKUP"
     printf '%s\n' "$ENV_BACKUP" > "$BACKUP_DIR/env-backup-path.txt"
     ```
   - Deduplicate the 3 repeated `LITELLM_*` keys (`LITELLM_LOCAL_MODEL_COST_MAP`, `LITELLM_DROP_PARAMS`, `LITELLM_MODIFY_PARAMS`) preserving the **last** occurrence (dotenv last-wins semantics). Never delete provider key aliases and never print values.
   - Update `API_HOST=127.0.0.1` in `.env`.
   - `chmod 600 .env .env.backup.ollama`.
   - Record post-change digest: `shasum -a 256 .env > "$BACKUP_DIR/env-post-hardening.sha256"`.

---

## 5. Verification Gate & Acceptance Criteria

| Check | Exact Command | Pass Criterion |
| :--- | :--- | :--- |
| **GitHub protections** | Independent `GET /repos/...`, `GET .../vulnerability-alerts`, `GET .../automated-security-fixes` (recording both `enabled` and `paused` on `200`, or `false`/`false` on `404`) | Matches `"$BACKUP_DIR/github-changed.json"`; pre-existing `paused` preserved untouched; reports full vs partial status (or skipped if Decision #2 declined). |
| **`.gitignore` matrix (`--no-index -q`, synthetic child paths + discriminating `/data/` probes — N2/N5)** | Positive (must exit `0`, never `128`): `.env`, `.env.local`, `.env.production`, `.env.bak`, `foo.pem`, `foo.key`, `foo.db`, `foo.db-wal`, `foo.db-shm`, `foo.sqlite`, `foo.sqlite3`, `foo.sqlite3-wal`, `foo.sqlite3-shm`, `secrets.json`, `.venv/bin/python`, `venv/bin/python`, `data/probe.txt`, `data/test.db`, `.coverage`, `graphify-out/cache/stat-index.json`, `.zcode/plan.md`, `dashboard/.npm/_update-notifier-last-checked` (+ `.zed/mcp.json`, `dashboard/coverage/index.html` per Decision #1). Negative (must exit `1`, never `0` or `128`): `.env.example`, `.env.template`, `scripts/data/probe.txt`, `scripts/data/fewshot/transform_prompts.py`. Use `-v` only for diagnostics. | Every positive path exits `0`; every negative path exits `1`; zero `128` errors. |
| **Index hygiene (`make security-check`)** | Run actual `make security-check` after Wave 2 (not only `make -n`) | Exit `0`; `core.hooksPath == .githooks`; `.env` mode `600`; `git ls-files -i -c --exclude-standard` matches exact Decision #1 remaining count (only pre-existing unstaged `coverage.json` deletion when Decision #1=Yes). |
| **Gitleaks self-test (deterministic fixtures, `--exit-code 42`)** | Dynamically construct inputs (no raw literals in scripts/docs): (1) clean text → exit `0`; (2) `"sk-" + "a1b2c3d4" * 4` → exit `42` & JSON `RuleID == "deepseek-api-key"`; (3) `"lsv2_pt_" + "9f8e7d6c5b4a3210fedcba9876"` → exit `42` & JSON `RuleID == "langsmith-api-key"`; (4) control config (no allowlist) on repo cache-key placeholder → exit `42` FIRST; (5) same placeholder WITH `.gitleaks.toml` → exit `0`; (6) malformed TOML → exit `1` (`!= 42`). | All 6 assertions pass; zero RE2 panic. |
| **Disposable-repo hook smoke test (N3)** | `REPO_ROOT="$(pwd)"`, fresh `TMP=$(mktemp -d)`, `mkdir -p "$TMP/.githooks"`, `git -C "$TMP" init`, `git -C "$TMP" config user.name test`, `git -C "$TMP" config user.email test@example.invalid`, copy using absolute paths (`cp "$REPO_ROOT/.githooks/pre-commit" "$TMP/.githooks/pre-commit"`, `cp "$REPO_ROOT/.gitleaks.toml" "$TMP/.gitleaks.toml"`, `cp "$REPO_ROOT/.gitignore" "$TMP/.gitignore"`), verify SHA-256 identity of all 3, `chmod +x "$TMP/.githooks/pre-commit"`, `git -C "$TMP" config --local core.hooksPath .githooks`, and isolated state per case: (1) clean file staged (`git -C "$TMP" add` `exit 0`) + `git -C "$TMP" commit -m "test"` (`exit 0`), (2) `git -C "$TMP" add -f .env.test` succeeds (`exit 0`), followed by `git -C "$TMP" commit -m "test"` failing (`exit 1` + `"Forbidden sensitive filename staged"`), (3) staged file with dynamic DeepSeek hex (`git add` `exit 0`) → `git commit` fails (`exit 1` + `"Secret detected in staged changes"`), (4) staged file with dynamic LangSmith (`git add` `exit 0`) → `git commit` fails (`exit 1` + `"Secret detected in staged changes"`), (5) staged `dashboard/package.json` with `"localhost": false` (`git add` `exit 0`) → `git commit` fails (`exit 1` + `"Missing localhost permission"`). | All 3 SHA-256 digests match; all 5 staging/commit outcomes exit as expected with the exact intended rejection reason; temp dir removed cleanly. |
| **CI range resolver + end-to-end merge patch coverage** | Inside temp Git repos (`mktemp -d`): (a) test all branches of `.github/scripts/resolve-scan-range.sh` across `1`, `20`, `50`, `51` commits + non-linear merge histories, asserting actual selected commit sets (`git rev-list "${REV_ARGS[@]}"`); (b) run **`gitleaks git` end-to-end with `.gitleaks.toml` and resolved `--log-opts="$LOG_OPTS"` (`--exit-code 42`)** on: (i) secret introduced ONLY in merge conflict-resolution commit (`exit 42`), (ii) secret added & removed on a merged side branch (`exit 42`), (iii) clean merge commit (`exit 0`). | Every branch emits exact expected `SCAN_MODE`, commit set, and actual merge-patch Gitleaks verdict (`42`/`42`/`0`). |
| **Offline Python tests (verified pre-source shim)** | Run `tests/test_security_config.py`, `tests/test_deepseek_strict_route.py`, `scripts/tests/langchain/test_fetch_prompts.py`, and `scripts/tests/test_ab_test_restore.py` under `env -i` + `PYTHONPATH="$BACKUP_DIR/offline-shim:."` + `HEMDOV_DISABLE_DOTENV=1 PYTHON_DOTENV_DISABLED=1 LITELLM_LOCAL_MODEL_COST_MAP=True LITELLM_TELEMETRY=False PYTHONDONTWRITEBYTECODE=1`. Run `tests/test_anthropic_provider.py` separately with the same offline shim PLUS `ANTHROPIC_API_KEY="synthetic-init-key-no-network"` (zero skips). | 100% pass (zero skips in `test_anthropic_provider.py`), zero network calls, zero repo `data/*.db` modifications. |
| **API regression check (4-set XML diff)** | Exact same Wave 0 `env -i` + `offline-shim` command on `tests/test_api_integration.py --junitxml="$BACKUP_DIR/post-api-integration.xml" -q --tb=no` (NO `ANTHROPIC_API_KEY` injected!); reject pytest exit codes `2/3/4/5` and empty collection; diff **collected test IDs, failures, errors, AND skips** against `baseline-api-integration.xml`. | `0` regressions across all 4 sets (collected, failures, errors, skips). |
| **Script syntax & stubs** | `for f in .githooks/pre-commit scripts/setup_hf_token.sh scripts/test-deepseek.sh .github/scripts/resolve-scan-range.sh; do if ! bash -n "$f"; then exit 1; fi; done && fish -n scripts/setup_dspy_backend.sh && make -n env install-hooks && make ray-check` + stub `hf` test for `setup_hf_token.sh` | All exit `0`. |
| **`.env` permissions & keys** | `.venv/bin/python -c 'import os, stat, sys; bad=[p for p in (".env",".env.backup.ollama") if stat.S_IMODE(os.stat(p).st_mode)!=0o600]; sys.exit(1 if bad else 0)'` (portable across GNU/BSD `stat`) + duplicate-key Python check (keys only, zero values printed) | Mode `600` on both; `0` duplicate keys. |
| **Real loopback HTTP connectivity (isolated persistence, no reload & parent-verified teardown — M8 + M9)** | Run the standalone fenced `bash` script in **§5.1 below** (parent `bash -euo pipefail`, child `cleanup()` trap registered before `mkdir`, absolute venv interpreter without `.resolve()`, `WEB_CONCURRENCY=1`, `API_RELOAD=false`, `SQLITE_ENABLED=false`, Python exclusive-PID `lsof -Fp` ownership check `p_lines == [SERVER_PID]`, Node `fetch(..., { redirect: "error", signal: AbortSignal.timeout(5000) })`, `PYTHONOPTIMIZE`-safe Python `http.client` `Host: evil.example` check with `try/finally: conn.close()`, and byte-exact Python `subprocess.run` parent postconditions). Record native Raycast UI check separately. | Direct `200` (no redirects) on both loopback hostnames; `400` on `Host: evil.example` even under `PYTHONOPTIMIZE=1`; exclusive single `$SERVER_PID` (`p_lines == [expected_pid]`, rejecting multi-PID, foreign, or duplicate PIDs) verified and stopped cleanly; pre-launch `mkdir` failures still remove `$TMP_RUN`; `cleanup()` handles `0`/`143` without aborting under `set -euo pipefail`; parent runs all 3 postconditions under `set +e` with guarded `rm`/`DATA_AFTER`, accepts only `lsof` `res.returncode == 1` with `res.stdout == b""` and `res.stderr == b""` (catching `OSError`, rejecting NUL bytes, newlines, warnings, `0`, `127`, or missing `lsof`), asserts `$TMP_RUN` gone and portable `os.stat` `data/` unchanged, and preserves `verify_rc` if nonzero else `post_rc`. |

### §5.1 Real Loopback HTTP Connectivity & Teardown Verification Script

```bash
set -euo pipefail
REPO_ROOT="$(pwd)"
PY="$REPO_ROOT/.venv/bin/python"
PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); p=s.getsockname()[1]; s.close(); print(p)')"
DATA_BEFORE="$("$PY" -c 'import json, pathlib, sys; d=pathlib.Path(sys.argv[1])/"data"; print(json.dumps(sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in d.rglob("*"))))' "$REPO_ROOT")"
TMP_RUN="$(mktemp -d)"
trap 'rc=$?; set +e; rm -rf "${TMP_RUN:-}" 2>/dev/null || true; exit "$rc"' EXIT

verify_rc=0
bash -euo pipefail -s "$REPO_ROOT" "$PORT" "$TMP_RUN" <<'CHILD_EOF' || verify_rc=$?
REPO_ROOT="$1"
PORT="$2"
TMP_RUN="$3"
SERVER_PID=""
cleanup() {
  local rc=$?
  set +e
  trap - EXIT
  if [ -n "${SERVER_PID:-}" ]; then
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    local wait_rc=0
    wait "$SERVER_PID" 2>/dev/null || wait_rc=$?
    case "$wait_rc" in
      0|143) ;;
      *) echo "Unexpected server teardown exit status: $wait_rc" >&2; [ "$rc" -eq 0 ] && rc=1 ;;
    esac
  fi
  [ -n "${TMP_RUN:-}" ] && rm -rf "$TMP_RUN"
  exit "$rc"
}
trap cleanup EXIT

mkdir -p "$TMP_RUN/data"
(
  cd "$TMP_RUN" &&
  exec env -i \
    PATH="$PATH" \
    HOME="$HOME" \
    PYTHONPATH="$REPO_ROOT" \
    HEMDOV_DISABLE_DOTENV=1 \
    PYTHON_DOTENV_DISABLED=1 \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    LITELLM_TELEMETRY=False \
    PYTHONDONTWRITEBYTECODE=1 \
    LLM_PROVIDER=ollama \
    SQLITE_ENABLED=false \
    API_HOST=127.0.0.1 \
    API_PORT="$PORT" \
    API_RELOAD=false \
    WEB_CONCURRENCY=1 \
    "$REPO_ROOT/.venv/bin/python" -m api.launcher
) &
SERVER_PID=$!

"$REPO_ROOT/.venv/bin/python" -c '
import os, subprocess, sys, time
port, expected_pid = sys.argv[1], sys.argv[2]
deadline = time.monotonic() + 10.0
last_err = "timed out waiting for exclusive listener"
while True:
    try:
        res = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp"],
            capture_output=True,
        )
    except OSError as exc:
        sys.exit(f"Listener readiness check failed to run lsof: {exc}")
    if res.returncode == 0 and res.stderr == b"" and b"\x00" not in res.stdout:
        p_lines = [
            line[1:]
            for line in res.stdout.decode("utf-8", errors="strict").splitlines()
            if line.startswith("p")
        ]
        if p_lines == [expected_pid]:
            sys.exit(0)
        if any(p != expected_pid for p in p_lines):
            sys.exit(f"Expected exclusive PID {expected_pid}, got {p_lines}")
        last_err = f"Expected exclusive PID {expected_pid}, got {p_lines}"
    elif res.returncode != 1 or res.stdout != b"" or res.stderr != b"":
        sys.exit(
            f"Listener readiness check failed: rc={res.returncode} "
            f"stdout={len(res.stdout)}B stderr={len(res.stderr)}B"
        )
    try:
        os.kill(int(expected_pid), 0)
    except OSError:
        sys.exit(f"Server PID {expected_pid} exited before listening ({last_err})")
    if time.monotonic() >= deadline:
        sys.exit(last_err)
    time.sleep(0.25)
' "$PORT" "$SERVER_PID"

node -e '
  const port = process.argv[1];
  (async () => {
    for (const host of ["localhost", "127.0.0.1"]) {
      const res = await fetch(`http://${host}:${port}/health`, {
        redirect: "error",
        signal: AbortSignal.timeout(5000),
      });
      if (res.status !== 200) throw new Error(`${host} returned ${res.status}`);
    }
  })().catch((err) => { console.error(err); process.exit(1); });
' "$PORT"

"$REPO_ROOT/.venv/bin/python" -c '
import http.client, sys
conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=5)
try:
    conn.request("GET", "/health", headers={"Host": "evil.example"})
    resp = conn.getresponse()
    if resp.status != 400:
        sys.exit(f"Expected 400, got {resp.status}")
finally:
    conn.close()
' "$PORT"
CHILD_EOF

set +e
post_rc=0

"$PY" -c '
import subprocess, sys
try:
    res = subprocess.run(
        ["lsof", "-nP", f"-iTCP:{sys.argv[1]}", "-sTCP:LISTEN"],
        capture_output=True,
    )
except OSError as exc:
    sys.exit(f"Listener check failed to run lsof: {exc}")
if res.returncode != 1 or res.stdout != b"" or res.stderr != b"":
    sys.exit(f"Listener check failed: rc={res.returncode} stdout={len(res.stdout)}B stderr={len(res.stderr)}B")
' "$PORT" || post_rc=1

if [ -e "$TMP_RUN" ]; then
  echo "TMP_RUN not removed by child: $TMP_RUN" >&2
  rm -rf "$TMP_RUN" 2>/dev/null || true
  post_rc=1
fi

data_rc=0
DATA_AFTER="$("$PY" -c 'import json, pathlib, sys; d=pathlib.Path(sys.argv[1])/"data"; print(json.dumps(sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in d.rglob("*"))))' "$REPO_ROOT")" || data_rc=$?
if [ "$data_rc" -ne 0 ] || [ "$DATA_BEFORE" != "$DATA_AFTER" ]; then
  echo "Repo data/ check failed (rc=$data_rc)" >&2
  post_rc=1
fi

if [ "$verify_rc" -ne 0 ]; then
  exit "$verify_rc"
fi
exit "$post_rc"
```

---

## 6. Rollback Procedure

- **GitHub settings:** Read `"$BACKUP_DIR/github-changed.json"` and revert **ONLY** entries in `"transitioned"` (strictly NEVER disable any setting in `"unchanged"`, including any pre-existing `enabled` or `paused` Dependabot state!).
- **Git hooks:** If `"$BACKUP_DIR/baseline-hookspath.txt"` was empty, run `git config --local --unset core.hooksPath` (restores original `.git/hooks/pre-commit` copied in `"$BACKUP_DIR/untracked-owned/"`); otherwise restore the recorded value.
- **Git index (`git rm --cached` in Wave 2):** Restore exact pre-change index entries from `"$BACKUP_DIR/staged-blobs/"` via `git update-index --index-info` (captured unconditionally in Wave 0); files remain intact on disk.
- **Local `.env`:** Read `ENV_BACKUP="$(cat "$BACKUP_DIR/env-backup-path.txt")"`; verify current `.env` SHA-256 matches `"$BACKUP_DIR/env-post-hardening.sha256"` (refuse silent overwrite if `.env` changed externally after Wave 2), then atomically replace `.env` from `"$ENV_BACKUP"` with mode `0600`. Delete backups only after user confirms system is green.
- **Working tree edits (conflict-aware):** Inspect current diffs against `"$BACKUP_DIR/staged.patch"`, `"$BACKUP_DIR/unstaged.patch"`, and `"$BACKUP_DIR/untracked-owned/"` (`.env.example`, `deepseek_adapter.py`, modes preserved); restore ONLY targeted files owned by a failed worker while preserving any unrelated subsequent edits.

---

## 7. Execution Receipt & Post-Hardening Next Steps (Steps 1–5)

### 7.1 Verified Execution Receipt (Stage 1 Completed)

| Phase / Surface | Status | Verified Evidence |
| :--- | :--- | :--- |
| **Wave 0 Baseline & Shim** | Completed | Backup `sec-baseline-TqHJm4` (`0700`); `80` non-secret files captured; `67` unique cleanup index blobs saved; active-isolation preflight (`env_opens=0`, `DEEPSEEK_API_KEY=None`, `socket_blocked=True`); baseline `tests/test_api_integration.py` `20 passed, 0 failed, 0 errors, 0 skipped`. |
| **Wave 1 Swarm (`opencode-go/deepseek-v4.1-flash`)** | Completed | Worker 1 (`github-security`): `PARTIAL` — `secret_scanning=enabled`, `push_protection=enabled`, `vulnerability-alerts=204`, `automated-security-fixes={enabled: true, paused: false}`; `non_provider_patterns` silent HTTP `200` no-op on personal public repo. Worker 2 (`guardrails-ci`, Retry 1): `.gitignore`, `.gitleaks.toml`, `.githooks/pre-commit`, `.github/scripts/resolve-scan-range.sh`, `.github/workflows/secret-scan.yml`, `Makefile`. Worker 3 (`backend-secrets`): 14 files (`SecretStr`, `HEMDOV_DISABLE_DOTENV` forced, `api/launcher.py`, `TrustedHostMiddleware`, `allow_credentials=False`, 4-provider readiness, 28/28 LiteLLM exceptions, callsites, `tests/test_security_config.py`). Worker 4 (`scripts-hardening`): 8 files (Fish `setup_dspy_backend.sh`, `setup_hf_token.sh`, `test-deepseek.sh`, `ab_test_sonnet_deepseek.py`, LangChain scripts & tests). |
| **Wave 2 (Main Checkout)** | Completed | `67` artifacts removed from index (`coverage.json` pre-existing deletion untouched; `16` tracked `scripts/data` + `dashboard/scripts/data` preserved); `make install-hooks` set `core.hooksPath=.githooks`; exclusive backup `.env.backup.pre-hardening.5edlnrknjl` (`0600`); 3 earlier `LITELLM_*` duplicates removed (last occurrence preserved); `API_HOST=127.0.0.1`; `.env` and `.env.backup.ollama` at `0600`. |
| **§5 / §5.1 Gate (Main Checkout)** | PASS | GitHub GETs match `github-changed.json`; `.gitignore` `24/24` positive `exit 0`, `4/4` negative `exit 1`; `make security-check` `exit 0`; Gitleaks `6/6`; disposable hook smoke `5/5`; CI resolver + merge patch coverage (`42`/`42`/`0`); offline pytest `90 passed, 30 subtests` + `test_anthropic_provider.py` `6 passed, 0 skips` + `test_api_integration.py` `20/0/0/0` (0 regressions); syntax, `make -n`, `ray-check`, `setup_hf_token.sh` PTY/non-TTY/fallback stubs PASS; §5.1 loopback `localhost=200`, `127.0.0.1=200`, `evil.example=400`. |
| **Stage 1 Worktree Commit** | Completed | Worktree `/Users/felipe_gonzalez/Developer/raycast_ext/.worktrees/security-hardening`, branch `feat/security-hardening` from `27df62b`, **`SEC_SHA=282aa6ab8aa55d4275abb4f9719ca84ad321c308`** (`282aa6a`), `95 files changed, 2600 insertions(+), 25345 deletions(-)` (28 security files + 67 deletions, zero Phase 1 markers, zero `.env`/`.venv`/`data/`/`node_modules`, no `git push`, no `Co-Authored-By`). Live `.githooks/pre-commit` caught 20 literal synthetic `lsv2_*` fixtures in `scripts/tests/langchain/test_fetch_prompts.py`; converted to dynamic concatenation inside the worktree, re-tested (`11 passed in 0.06s`), and commit passed clean (`no leaks found`). All §5/§5.1 checks passed inside worktree (`74 passed` + `6 passed, 0 skips` + `20 passed` + §5.1 loopback PID `32793`). |
| **Stage 2 Worktree Commit** | Completed | Worktree `/Users/felipe_gonzalez/Developer/raycast_ext/.worktrees/phase1-legacy-hardening`, branch `feat/phase1-legacy-hardening` stacked over `282aa6a`, **`PHASE1_SHA=70190648064eb12cecdd266bb5b310649ded0aed`** (`7019064`), `96 files changed, 5709 insertions(+), 944 deletions(-)`; `scripts/tests/langchain/test_fetch_prompts.py` preserved identical to `282aa6a`. Offline pytest (`HEMDOV_DISABLE_DOTENV=1`) `435 passed, 1 skipped, 62 subtests` (`tests/test_security_config.py` `58 passed`); dashboard (`npm ci`, lockfile SHA `1b6ec50c…`, `"localhost": true`) `31 passed / 2 skipped (33)` · `312 passed / 16 skipped (328)`, `TSC_PROD_EXIT=0`, `SHOW_CFG_CHECK=PASS`, `TSC_TEST_EXIT=0`, `RAY_LINT_EXIT=0`. Live `.githooks/pre-commit` caught 2 synthetic `sk-synthetic-*` literals in worktree `tests/test_security_config.py:465,519`; converted to dynamic concatenation inside the worktree and commit passed clean (`no leaks found`). |
| **Step 5a / 2b Read-Only Triage** | Completed | `#14` (`1e939fd`) strictly subsumes `#13` (`0` behind / `12` ahead) and is strict ancestor of `27df62b` (`+10`), `282aa6a` (`+11`), and `7019064` (`+12`). Dependabot `uv.lock`-only order: `#19` (certifi) → `#15` (anyio) → `#17` (urllib3) → `#16` (mako) → `#18` (fsspec) → `#21` (multidict) → `#22` (aiohttp). **`#20` (`litellm 1.80.11 → 1.101.3`) HOLD:** AST confirmed `GuardrailInterventionNormalStringError` removed (`litellm_dspy_adapter.py:59` / `tests/test_security_config.py:681-685`), 2 new direct `Exception` classes (`ModifyResponseException`, `SensitiveDataRouteException`), plus transitive `openai 2.14.0 → 2.54.0` and `pydantic-settings 2.12.0 → 2.16.4`. All 8 non-ignored untracked items passed `gitleaks=0` with `0` code refs (untouched pending explicit user disposal). |
| **Live Runtime & GitHub State** | Observed | Main checkout preserved untouched (`review/main--feature_code-review-fixes-final--c91cb35` @ `27df62b`, `191` dirty entries). PM2 `raycast-ext-api` `online`; `127.0.0.1:8001/health` reports `healthy`, `deepseek/deepseek-flash`, `dspy_configured: true`. Open PRs: `#13`, `#14`, and Dependabot `#15`–`#22`. User approved **Option A** (publish `282aa6a` + `7019064` + `docs(plans):` to PR `#14`). |

### 7.2 Ordered Next Steps (Steps 1–5)

1. **Step 1 — Stage 2 Stacked Worktree Commit (`feat/phase1-legacy-hardening`) — COMPLETED (`PHASE1_SHA=70190648064eb12cecdd266bb5b310649ded0aed`):**
   - Created `/Users/felipe_gonzalez/Developer/raycast_ext/.worktrees/phase1-legacy-hardening` over `282aa6a`, preserved `282aa6a`'s `scripts/tests/langchain/test_fetch_prompts.py`, passed offline backend + full dashboard verification + `.githooks/pre-commit` (`no leaks found`), and committed `7019064` (no `Co-Authored-By`, no `git push`).

2. **Step 2 — Manual Raycast UI Smoke Test & Untracked Triage:**
   - Manually verify the **Raycast** extension against `http://localhost:8001` (`API_HOST=127.0.0.1`, `TrustedHostMiddleware`, `allow_credentials=False`).
   - Explicitly classify remaining untracked paths in the main checkout before any cleanup (never run blind `git clean -fd`):
     - `docs/plans/2026-12-29-security-and-secrets-hardening.md` & `docs/plans/2026-12-29-hexagonal-llm-decoupling-and-legacy-hardening.md` (optional separate `docs:` commit or keep local).
     - `deepseek_wiki/`, `openspec/`, `docs/reviews/`, `eval_knn_phase4.py`, `scripts/fix_sim102.py`, `scripts/data/fewshot/transform_prompts.py` (keep, archive, ignore, or remove consciously).

3. **Step 3 — Publication, GitHub Actions CI & PR Strategy — OPTION A APPROVED BY USER:**
   - Always push using explicit refspecs (`git push origin HEAD:refs/heads/<branch>`), **never** `--all`, `--mirror`, or `--force` (prevents leaking `refs/t3/orchestration-v2/checkpoints/*`).
   - **Option A (Approved):** Fast-forward PR `#14` (`review/main--feature_code-review-fixes-final--c91cb35`) with `SEC_SHA` (`282aa6a`) + `PHASE1_SHA` (`7019064`) + `docs(plans):`, verify `.github/workflows/secret-scan.yml` runs green on GitHub Actions, run GPT-6.3 Astra pre-merge validation, merge `#14` into `main`, and close `#13` (strictly subsumed by `#14`).
   - **Option B (Not selected):** Stacked independent PRs over `#14`.

4. **Step 4 — Post-Verification Cleanup (*Push-Then-Prune* per `git-worktree-hygiene.md`):**
   - Only **after** `SEC_SHA` and `PHASE1_SHA` are pushed and confirmed via `git ls-remote`:
     - Reconcile the main checkout cleanly (verifying zero unique unbacked files remain).
     - Remove temporary worktrees via `git worktree remove` and `git worktree prune`.
     - Remove `.env.backup.pre-hardening.5edlnrknjl` and `sec-baseline-TqHJm4` only after explicit user confirmation that runtime is healthy.

5. **Step 5 — Dependabot Triage (`#15`–`#22`) & Phase 2 Architecture:**
   - Review the 7 smaller Dependabot PRs first (`#15`–`#19`, `#21`–`#22`).
   - **Validate `#20` (`litellm 1.80.11 → 1.101.3`) separately** before merging: confirm the 28-class exception hierarchy in `hemdov/infrastructure/adapters/litellm_dspy_adapter.py`, `tests/test_security_config.py`, and `tests/test_deepseek_strict_route.py` still passes against `1.101.3`.
   - Once `main` is green, write a dedicated just-in-time plan for **Phase 2** of [2026-12-29-hexagonal-llm-decoupling-and-legacy-hardening.md](file:///Users/felipe_gonzalez/Developer/raycast_ext/docs/plans/2026-12-29-hexagonal-llm-decoupling-and-legacy-hardening.md) (`StructuredLLMPort` + `EXECUTION_ENGINE=direct`), plus optional follow-up cleanup of deferred drift (`origin/master:docs/handoff.md`, `static/viewer.html:62`, `ecosystem.config.cjs:4`).
