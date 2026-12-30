# Raycast UI Smoke Checklist — Track 2 (`:8000` → `:8001`)

Executable manual smoke runbook for PR 2 / Track 2, implementing Preconditions + Sections A–H from
`docs/plans/2026-12-30-phase3-security-hygiene-plan.md` §2.2C.

- **Candidate root:** resolved in P1 as `CANDIDATE_ROOT="${CANDIDATE_ROOT:-$(git rev-parse --show-toplevel)}"` (run from the candidate worktree; no hardcoded checkout path).
- **Branch:** `chore/hygiene-drifts-and-smoke-runbook`
- **Backend default URL:** `http://127.0.0.1:8001` / manifest default `http://localhost:8001`
- **Shell requirement:** every shell block is written for **bash** (`#!/usr/bin/env bash`; run in `bash`, not `sh` or `zsh`).
- **Scope:** manual Raycast UI checks only (no `npm run build`, no `ray build`). Every preference or
  history mutation below is undone unconditionally in **Section H**, and interruption recovery from a
  lost shell is documented in **H0 — Fresh-Shell Interruption Recovery**.

Run the shell blocks in `bash` from the candidate root unless a block explicitly changes directory.
The `npm run dev` terminal stays open for the whole run. **Do not start Section B before Preconditions
P2/P3 have completed**, because `savePrompt()` at `dashboard/src/core/promptStorage.ts:88-104` appends
(line 100) and trims (line 103) `~/.raycast-prompt-improver/prompts/history.jsonl` immediately.

---

## Preconditions

### P1 — Backend, Raycast permission, and Zod baseline

```bash
#!/usr/bin/env bash
set -euo pipefail
CANDIDATE_ROOT="${CANDIDATE_ROOT:-$(git rev-parse --show-toplevel)}"
export CANDIDATE_ROOT
cd "$CANDIDATE_ROOT"

make status
make health
make ray-check

# Independent loopback health check: `make stop` uses `|| true` and `make health` may
# exit 0 on error, so Make exit codes alone are insufficient evidence.
set +e
HEALTH_OUT="$(curl -sS --max-time 5 -w '\n%{http_code}' http://127.0.0.1:8001/health)"
CURL_RC=$?
set -e
if [ "$CURL_RC" -ne 0 ]; then
  echo "ERROR: curl transport failed for http://127.0.0.1:8001/health (exit $CURL_RC)" >&2
  exit 1
fi
HEALTH_CODE="${HEALTH_OUT##*$'\n'}"
HEALTH_JSON="${HEALTH_OUT%$'\n'*}"
if [ "$HEALTH_CODE" != "200" ]; then
  echo "Expected HTTP 200 from http://127.0.0.1:8001/health, got: ${HEALTH_CODE:-<none>}" >&2
  exit 1
fi
printf '%s' "$HEALTH_JSON" | python3 -c '
import json, sys
d = json.load(sys.stdin)
keys = {"status","provider","model","dspy_configured","legacy_available","nlac_available","provider_auth_status"}
assert keys <= set(d), f"missing health keys: {sorted(keys - set(d))}"
assert d["status"] in ("healthy", "degraded"), d["status"]
print("PASS independent /health HTTP 200", d["status"])
'

cd "$CANDIDATE_ROOT/dashboard"
node -e 'const v=require("./node_modules/zod/package.json").version; console.log("zod", v); if (v !== "4.6.6") process.exit(1)'
```

Pass criteria:

- [ ] `CANDIDATE_ROOT` resolves to the candidate worktree root (no hardcoded checkout path).
- [ ] `make status` reports the PM2 process (`raycast-ext-api`) `online` and its health output responds.
- [ ] `make health` returns HTTP `200` JSON with the 7 health keys documented in Section A1
      (`status`, `provider`, `model`, `dspy_configured`, `legacy_available`, `nlac_available`,
      `provider_auth_status`).
- [ ] The independent `curl -sS --max-time 5 -w '\n%{http_code}' http://127.0.0.1:8001/health`
      check returns HTTP `200` with valid JSON containing all 7 required keys and
      `status in ("healthy", "degraded")`. `make stop` uses `|| true` and `make health` may exit `0`
      on error, so Make exit codes alone are insufficient.
- [ ] `make ray-check` prints `✓ Localhost permission is present` and `dashboard/package.json` has
      `"localhost": true`.
- [ ] `zod 4.6.6` is printed and the command exits `0` (if `dashboard/node_modules` is missing, run
      `(cd dashboard && npm ci)` first and verify `git diff --exit-code dashboard/package-lock.json`).

### P2 — Record `HAD_HISTORY` and back up history atomically (BEFORE Section B)

```bash
#!/usr/bin/env bash
set -euo pipefail
CANDIDATE_ROOT="${CANDIDATE_ROOT:-$(git rev-parse --show-toplevel)}"
export CANDIDATE_ROOT
cd "$CANDIDATE_ROOT"
RUN_ID="$(python3 -c 'import datetime,os,secrets; print(datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + str(os.getpid()) + "-" + secrets.token_hex(4))')"
STARTED_AT_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
HISTORY_DIR="$HOME/.raycast-prompt-improver/prompts"
HISTORY_FILE="$HISTORY_DIR/history.jsonl"

if [ -f "$HISTORY_FILE" ]; then
  HAD_HISTORY=1
  BACKUP_FILE="$(umask 077 && mktemp "${TMPDIR:-/tmp}/raycast-history-backup.XXXXXX")"
  chmod 600 "$BACKUP_FILE"
  cp "$HISTORY_FILE" "$BACKUP_FILE"
  chmod 600 "$BACKUP_FILE"
else
  HAD_HISTORY=0
  BACKUP_FILE=""
fi

RECOVERY_FILE="$(umask 077 && mktemp "${TMPDIR:-/tmp}/raycast-smoke-recovery.XXXXXX")"
chmod 600 "$RECOVERY_FILE"
: > "$RECOVERY_FILE"
{
  printf 'RUN_ID=%q\n' "$RUN_ID"
  printf 'STARTED_AT_UTC=%q\n' "$STARTED_AT_UTC"
  printf 'CANDIDATE_ROOT=%q\n' "$CANDIDATE_ROOT"
  printf 'HAD_HISTORY=%q\n' "$HAD_HISTORY"
  printf 'BACKUP_FILE=%q\n' "$BACKUP_FILE"
  printf 'RECOVERY_FILE=%q\n' "$RECOVERY_FILE"
} > "$RECOVERY_FILE"

export RUN_ID STARTED_AT_UTC HAD_HISTORY BACKUP_FILE RECOVERY_FILE
printf 'RUN_ID=%s\n' "$RUN_ID"
printf 'RECOVERY_FILE=%s\n' "$RECOVERY_FILE"
printf 'RECOVERY: RUN_ID=%s STARTED_AT_UTC=%s HAD_HISTORY=%s BACKUP_FILE=%s SNAP_FILE=%s STUB_DIR=%s RECOVERY_FILE=%s\n' \
  "$RUN_ID" "$STARTED_AT_UTC" "$HAD_HISTORY" "$BACKUP_FILE" "${SNAP_FILE:-<unset>}" "${STUB_DIR:-<unset>}" "$RECOVERY_FILE"
shasum -a 256 "$HISTORY_FILE" 2>/dev/null || echo "history.jsonl absent (HAD_HISTORY=0)"
```

**Copy BOTH `RUN_ID` and `RECOVERY_FILE` into your run notes before Section B.** They are the only
authoritative way to identify this run's recovery record; **H0** never auto-selects a recovery file.

Pass criteria:

- [ ] `HAD_HISTORY` is `1` when `~/.raycast-prompt-improver/prompts/history.jsonl` existed before
      Section B, otherwise `0`.
- [ ] When `HAD_HISTORY=1`, `BACKUP_FILE` exists, is mode `0600`, and its SHA-256 matches the printed
      original history hash.
- [ ] `$RECOVERY_FILE` exists with mode `0600` and records `RUN_ID`, `STARTED_AT_UTC`,
      `CANDIDATE_ROOT`, `HAD_HISTORY`, `BACKUP_FILE`, and `RECOVERY_FILE` for **H0** interruption
      recovery; `RUN_ID` and `RECOVERY_FILE` are printed prominently and copied into the run notes.

### P3 — Snapshot ALL 6 affected preferences (values AND originally-unset state)

Affected preferences declared in `dashboard/package.json`:

| Preference | Command | Manifest default | Location |
| --- | --- | --- | --- |
| `dspyBaseUrl` | Improve Prompt | `http://localhost:8001` | `dashboard/package.json:29-36` |
| `executionMode` | Improve Prompt | `nlac` | `dashboard/package.json:37-58` |
| `wizardMode` | Prompt Conversation | `auto` | `dashboard/package.json:129-150` |
| `maxWizardTurns` | Prompt Conversation | `2` (`2 turns`) | `dashboard/package.json:152-171` |
| `catalogProvenanceFile` | Browse Prompts | unset | `dashboard/package.json:181-187` |
| `catalogProvenanceSha256` | Browse Prompts | unset | `dashboard/package.json:188-194` |

Open the Raycast extension preferences (`Improve Prompt` → `Open Preferences`, or Raycast Settings →
Extensions → **Prompt Improver** — exact manifest title at `dashboard/package.json:4`) and record
**both** the value and whether the preference was originally unset/customized. Run this block once
and answer each prompt interactively (bash-only: `IFS= read -r` preserves exact whitespace and
backslashes):

```bash
#!/usr/bin/env bash
set -euo pipefail
: "${RECOVERY_FILE:?RECOVERY_FILE must be set from Preconditions P2}"
SNAP_FILE="$(umask 077 && mktemp "${TMPDIR:-/tmp}/raycast-prefs-snapshot.XXXXXX")"
chmod 600 "$SNAP_FILE"
: > "$SNAP_FILE"
printf 'SNAP_FILE=%q\n' "$SNAP_FILE" >> "$RECOVERY_FILE"
export SNAP_FILE RECOVERY_FILE

capture_pref() {
  local name="$1" label="$2" state value
  IFS= read -r -p "$label — type 'set' if currently set/customized, or 'unset' if unset: " state
  case "$state" in
    set)
      IFS= read -r -p "Exact current value for $name: " value
      ;;
    unset)
      value=""
      ;;
    *)
      echo "Expected 'set' or 'unset', got: $state" >&2
      return 1
      ;;
  esac
  printf '%s_STATE=%s\n' "$name" "$state" >> "$SNAP_FILE"
  printf '%s_VALUE=%q\n' "$name" "$value" >> "$SNAP_FILE"
  echo "recorded $name=$state"
}

capture_pref dspyBaseUrl "Improve Prompt > DSPy URL (manifest default http://localhost:8001)"
capture_pref executionMode "Improve Prompt > Execution Mode (manifest default nlac)"
capture_pref wizardMode "Prompt Conversation > Wizard Mode (manifest default auto)"
capture_pref maxWizardTurns "Prompt Conversation > Max Wizard Turns (manifest default 2 — dropdown title 2 turns)"
capture_pref catalogProvenanceFile "Browse Prompts > Catalog Provenance File (manifest default unset)"
capture_pref catalogProvenanceSha256 "Browse Prompts > Provenance SHA-256 (manifest default unset)"
printf 'SNAP_FILE=%s\n' "$SNAP_FILE"
printf 'RECOVERY: HAD_HISTORY=%s BACKUP_FILE=%s SNAP_FILE=%s STUB_DIR=%s RECOVERY_FILE=%s\n' \
  "${HAD_HISTORY:-}" "${BACKUP_FILE:-}" "$SNAP_FILE" "${STUB_DIR:-<unset>}" "$RECOVERY_FILE"
```

Pass criteria:

- [ ] `$SNAP_FILE` exists and is mode `0600`; its path was appended to `$RECOVERY_FILE` and printed.
- [ ] All 6 preferences have an explicit `*_STATE` (`set`/`unset`) entry and, when `set`, an exact
      `*_VALUE` entry (empty is allowed only for `set` if you truly entered an empty string; prefer
      `unset` for an absent preference).
- [ ] `SNAP_FILE` is exported for Section H (keep the printed path and `$RECOVERY_FILE`).

### P4 — Start Raycast development

```bash
#!/usr/bin/env bash
set -euo pipefail
CANDIDATE_ROOT="${CANDIDATE_ROOT:-$(git rev-parse --show-toplevel)}"
export CANDIDATE_ROOT
cd "$CANDIDATE_ROOT/dashboard"
npm run dev
```

Pass criteria:

- [ ] The Raycast dev server loads the extension with all commands: `Improve Prompt`,
      `Promptify Selected`, `Prompt History`, `Prompt Conversation`, `Browse Prompts`.
- [ ] Note: preference changes are read on command mount. **Reopen the command after every preference
      change**; if a value still looks cached, reload the extension (restart `npm run dev` or quit
      and reopen Raycast) before re-running the check.

---

## Section A — API / Zod Baseline (`127.0.0.1:8001`)

Run these requests against the live backend. Do not use `localhost` here; the baseline is explicitly
IPv4 `127.0.0.1`.

### A1 — `GET /health`

```bash
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:8001/health
```

Expected pass criteria:

- [ ] HTTP `200`.
- [ ] JSON has exactly these 7 keys: `status`, `provider`, `model`, `dspy_configured`,
      `legacy_available`, `nlac_available`, `provider_auth_status`.
- [ ] `nlac_available` is `true`; `provider_auth_status` is `"not_verified"`.

Optional strict assertion:

```bash
curl -sS http://127.0.0.1:8001/health | python3 -c '
import json, sys
d = json.load(sys.stdin)
assert set(d) == {"status","provider","model","dspy_configured","legacy_available","nlac_available","provider_auth_status"}, d
assert d["nlac_available"] is True
assert d["provider_auth_status"] == "not_verified"
print("PASS /health", d["status"])
'
```

### A2 — `GET /health?simulate=degraded` / `?simulate=unavailable` split by `ENVIRONMENT`

Non-production (`ENVIRONMENT` unset or any value other than `production`):

```bash
curl -sS -w '\nHTTP %{http_code}\n' 'http://127.0.0.1:8001/health?simulate=degraded'
curl -sS -w '\nHTTP %{http_code}\n' 'http://127.0.0.1:8001/health?simulate=unavailable'
```

Expected non-production split:

- [ ] `?simulate=degraded` → HTTP `200`, `status: "degraded"`, `degradation_flags: {"knn_disabled": true}`, and the 7 health keys (includes `provider`, `model`, `dspy_configured`, `legacy_available`, `nlac_available: true`, `provider_auth_status: "not_verified"`).
- [ ] `?simulate=unavailable` → HTTP `503`, JSON `{"detail":"Service unavailable (simulated)"}`.

Production guard (`ENVIRONMENT=production`, `api/main.py:363-370`):

```bash
# Stop the current PM2 backend first if it is running on 8001:
#   cd "$CANDIDATE_ROOT" && make stop
# Start the backend with ENVIRONMENT=production on 127.0.0.1:8001:
#   cd "$CANDIDATE_ROOT" && ENVIRONMENT=production .venv/bin/python -m api.launcher
# In a second shell, run the same two curls against 127.0.0.1:8001:
curl -sS -w '\nHTTP %{http_code}\n' 'http://127.0.0.1:8001/health?simulate=degraded'
curl -sS -w '\nHTTP %{http_code}\n' 'http://127.0.0.1:8001/health?simulate=unavailable'
```

Expected production guard:

- [ ] Both requests return HTTP `403` with detail `Simulation not allowed in production environment`.
- [ ] After this probe, stop the foreground production process (`Ctrl-C`) and restore the normal
      backend with `make dev` from the repository root; re-run A1 to confirm `200`.

Note: if the live backend is already running with `ENVIRONMENT=production`, the outcomes are
reversed: A2 non-production curls return `403`, confirming the production guard; restart without
`ENVIRONMENT=production` to observe the `200 degraded` / `503 unavailable` split. Record both
observed branches in the evidence block or record which branch was blocked by environment.

### A3 — `GET /api/v1/capabilities`

```bash
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:8001/api/v1/capabilities
```

Pass criteria:

- [ ] HTTP `200`.
- [ ] Contains `modes.legacy.available`, `modes.nlac.available: true`, `provider_auth_status: "not_verified"`, and the active engine/profile fields (`engine`, `default_profile`, `default_profile_available`, `any_profile_available`, `profiles`).

### A4 — `POST /api/v1/improve-prompt` with `mode: "nlac"`

```bash
curl -sS -w '\nHTTP %{http_code}\n' -X POST http://127.0.0.1:8001/api/v1/improve-prompt \
  -H 'Content-Type: application/json' \
  -d '{"idea":"Design an ADR process for a security hygiene rollout","context":"Software architecture team","mode":"nlac"}'
```

Pass criteria:

- [ ] HTTP `200`.
- [ ] Response includes `improved_prompt`, `role`, `directive`, `framework`, `guardrails` (array),
      `degradation_flags` as a boolean dict, and `strategy_meta.strategy: "nlac"` with
      `strategy_meta.mode: "nlac"`.

Optional strict assertion:

```bash
curl -sS -X POST http://127.0.0.1:8001/api/v1/improve-prompt \
  -H 'Content-Type: application/json' \
  -d '{"idea":"Design an ADR process for a security hygiene rollout","context":"Software architecture team","mode":"nlac"}' \
| python3 -c '
import json, sys
d = json.load(sys.stdin)
assert "improved_prompt" in d and d["improved_prompt"]
assert isinstance(d["degradation_flags"], dict)
assert all(isinstance(v, bool) for v in d["degradation_flags"].values())
assert d["strategy_meta"]["strategy"] == "nlac", d.get("strategy_meta")
assert d["strategy_meta"]["mode"] == "nlac"
print("PASS nlac", sorted(d["degradation_flags"]))
'
```

### A5 — `POST /api/v1/improve-prompt` with `mode: "legacy"`

```bash
curl -sS -w '\nHTTP %{http_code}\n' -X POST http://127.0.0.1:8001/api/v1/improve-prompt \
  -H 'Content-Type: application/json' \
  -d '{"idea":"Design an ADR process for a security hygiene rollout","context":"","mode":"legacy"}'
```

Pass criteria:

- [ ] HTTP `200` when the legacy model is configured (`strategy_meta.mode: "legacy"`, response
      fields as in A4), **or**
- [ ] HTTP `503` when legacy is unconfigured with detail
      `Legacy model configuration unavailable. Local NLaC remains available.`
- [ ] Record which branch occurred. A `503` here blocks the `executionMode=legacy` happy path in
      Section B; mark that sub-check blocked (not failed) and continue with `nlac`.

### A6 — Invalid payloads must return HTTP `400`

```bash
curl -sS -w '\nHTTP %{http_code}\n' -X POST http://127.0.0.1:8001/api/v1/improve-prompt \
  -H 'Content-Type: application/json' -d '{"idea":"","mode":"nlac"}'

curl -sS -w '\nHTTP %{http_code}\n' -X POST http://127.0.0.1:8001/api/v1/improve-prompt \
  -H 'Content-Type: application/json' -d '{"idea":"     ","mode":"nlac"}'

curl -sS -w '\nHTTP %{http_code}\n' -X POST http://127.0.0.1:8001/api/v1/improve-prompt \
  -H 'Content-Type: application/json' -d '{"idea":"Design an ADR process","mode":"bad"}'

curl -sS -w '\nHTTP %{http_code}\n' -X POST http://127.0.0.1:8001/api/v1/improve-prompt \
  -H 'Content-Type: application/json' -d '{"idea":"Design an ADR process","mode":"nlac","profile":"default"}'
```

Pass criteria:

- [ ] `idea: ""` → HTTP `400` with detail starting `Validation error in 'body.idea':`.
- [ ] `idea: "     "` → HTTP `400` with detail starting `Validation error in 'body.idea':`.
- [ ] `mode: "bad"` → HTTP `400` with detail starting `Validation error in 'body.mode':`.
- [ ] `mode: "nlac"` + `profile: "default"` → HTTP `400`, `error_code: "profile_not_allowed"`,
      detail `Validation error in 'body.profile': profile is not allowed with mode 'nlac'`.
- [ ] No `200` for any of the four requests. (Rate limit is 20/minute; if a `429` appears, wait a
      minute and re-run the affected request.)

---

## Section B — `Improve Prompt` Happy Path (`dashboard/src/promptify-quick.tsx`)

Prerequisite: Preconditions P2/P3 completed and `npm run dev` running. Reopen the command after each
preference change.

Mount status note: `promptify-quick.tsx:322` computes `🟢 Backend ready` for a healthy ready backend,
but line 633 renders the status description only when `backendStatus !== "ready"`. On a healthy
mount the Form therefore shows `Mode: ...` with **no** status description; any visible status line
means non-ready (`🟠 Backend degraded (...)`, `🟠 Backend up — ...`, `🔴 Backend offline`). Confirm
the healthy health call in the Raycast dev console (`[DSPy HealthCheck] ✅ Success`).

### B1 — `executionMode=legacy`

1. Set `Improve Prompt` preference **Execution Mode** to value `legacy` (dropdown title
   `DSPy Legacy (Configured Model)`).
2. Open `Improve Prompt` and confirm Form description `Mode: DSPy Legacy (configured model)`.
3. Short input: enter `abcd` and press `Cmd+Shift+Enter`.
4. Valid input: enter `Design a secure API rate limiting strategy for local services` and submit
   (`Cmd+Shift+Enter` or `Cmd+I` Quick Improve).

Pass criteria:

- [ ] Mount status: internal/ready label `🟢 Backend ready` (no non-ready description shown; health
      console logs success). If legacy is unconfigured (A5 was 503), expect
      `🟠 Backend up — Legacy model not configured` and mark this branch blocked.
- [ ] `<5` chars: toast title `Input Too Short`, message `Please enter at least 5 characters`; no new
      line in `history.jsonl`; clipboard unchanged.
- [ ] Valid submission: toast `Copied to clipboard` with message
      `<N> characters • Saved to history`; clipboard now equals the improved prompt; one new line
      appended to `~/.raycast-prompt-improver/prompts/history.jsonl` with `source: "dspy"`,
      `inputLength` equal to the trimmed input length, and `preset` equal to the effective `Style`
      preset (`preferences.preset ?? config.presets.default`, saved at `promptify-quick.tsx:378,478`).
      `structured` is the manifest/config default (`dashboard/package.json:80`, `defaults.ts:214`), not a
      guarantee — assert `"structured"` only when Style is at its default.
- [ ] Result `Detail` shows `Reported mode` = `DSPy Legacy (configured model)` and
      `Reported strategy` in `simple` / `moderate` / `complex` (if the backend strategy is
      inconsistent, `Reported mode` degrades to `Backend (mode not reported)` — record as failure
      of mode reporting).
- [ ] Actions include `Copy Prompt` (`Cmd+C`) and `Try Again` (`Cmd+Shift+R`).
- [ ] Confidence row appears only if the backend returned a non-null confidence.

### B2 — `executionMode=nlac`

1. Set `Improve Prompt` preference **Execution Mode** to value `nlac` (dropdown title
   `NLaC Local (Rules, No Model)`).
2. Reopen `Improve Prompt`; confirm Form description `Mode: NLaC (local structure, no model)`.
3. Submit the same valid input (or `Design a local prompt improvement evaluation checklist`).

Pass criteria:

- [ ] Healthy mount: same ready behavior as B1 (`🟢 Backend ready` computed; no non-ready
      description; console health success).
- [ ] Submission succeeds: toast `Copied to clipboard` with
      `<N> characters • Saved to history`; clipboard updated; history line appended (`source: "dspy"`,
      `preset` equal to the effective `Style` preset saved at `promptify-quick.tsx:378,478`;
      `structured` is the default, not guaranteed — assert `"structured"` only when Style is at its
      default).
- [ ] Result `Detail` shows `Reported mode` = `NLaC (local structure, no model)`,
      `Reported strategy` = `nlac`, and actions `Copy Prompt` / `Try Again`.
- [ ] `null` confidence is omitted (no `Confidence` metadata label and no `% reported confidence`
      line when the backend returns `confidence: null`).
- [ ] Active degradation flags (if any) appear as `Degradation` metadata labels; inactive flags do
      not.

---

## Section C — `Improve Prompt` Error States

### C1 — Unreachable backend port

1. In `Improve Prompt` preferences set **DSPy URL** to a closed local port
   `http://127.0.0.1:18098` (temporarily; restore in C2/H).
2. Reopen `Improve Prompt`.

Pass criteria (run for both execution modes if time allows):

- [ ] Mount status shows `🔴 Backend offline`.
- [ ] Submit a valid input (`>=5` chars): toast title `Legacy backend offline` (legacy mode) or
      `NLaC backend offline` (nlac mode), with hint `check the DSPy backend is running` or
      `check the NLaC backend is running with 'make dev'`.
- [ ] Clipboard is untouched and `history.jsonl` line count is unchanged (no post-pollution).

### C2 — Disposable deterministic stub on `127.0.0.1:18099`

Use this inline Python `http.server` stub, bound strictly to `127.0.0.1:18099`. It selects behavior
from `STUB_SCENARIO`; stop it between scenarios with `Ctrl-C` in the foreground bash block. The
dedicated `bash` subshell trap stops **only** that run's `$STUB_PID` and removes **only** that run's
`$STUB_DIR` on `INT`/`TERM`/`EXIT`. The stub script lives in a private `mktemp -d` directory created
under `umask 077` with a trailing `XXXXXX` template (`${TMPDIR:-/tmp}/raycast-smoke-stub.XXXXXX`),
never a predictable `/tmp` path. `$STUB_DIR` is appended to `$RECOVERY_FILE` and printed for **H0**
interruption recovery. Set `STUB_SCENARIO` before each run (for example
`export STUB_SCENARIO=bad_degradation_flag`) and re-run the block; never replace the private
`$STUB_DIR` with a fixed `/tmp` path.

```bash
#!/usr/bin/env bash
set -euo pipefail
: "${RECOVERY_FILE:?RECOVERY_FILE must be set from Preconditions P2}"

STUB_DIR="$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/raycast-smoke-stub.XXXXXX")"
chmod 700 "$STUB_DIR"
STUB_SCRIPT="$STUB_DIR/stub.py"

cat > "$STUB_SCRIPT" <<'PY'
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCENARIO = os.environ.get("STUB_SCENARIO", "degraded")
HEALTHY = {
    "status": "healthy",
    "provider": "deepseek",
    "model": "stub-model",
    "dspy_configured": True,
    "legacy_available": True,
    "nlac_available": True,
    "provider_auth_status": "not_verified",
}
VALID_RESPONSE = {
    "improved_prompt": "## Stub Improved Prompt\n\nAct as a senior reviewer and return a structured checklist.",
    "role": "Senior reviewer",
    "directive": "Review the request",
    "framework": "chain-of-thought",
    "guardrails": ["Be concise"],
    "reasoning": "Stub response",
    "confidence": 0.8,
    "backend": "zero-shot",
    "strategy": "nlac",
    "degradation_flags": {},
    "strategy_meta": {"mode": "nlac", "strategy": "nlac", "complexity": "SIMPLE"},
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?", 1)[0] != "/health":
            self._json(404, {"detail": "not found"})
            return
        if SCENARIO == "degraded":
            self._json(200, {**HEALTHY, "status": "degraded", "degradation_flags": {"knn_disabled": True}})
            return
        if SCENARIO == "legacy_unavailable":
            self._json(200, {**HEALTHY, "legacy_available": False})
            return
        self._json(200, HEALTHY)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length:
            self.rfile.read(length)
        if self.path.split("?", 1)[0] != "/api/v1/improve-prompt":
            self._json(404, {"detail": "not found"})
            return
        if SCENARIO == "http_400":
            self._json(400, {"detail": "Validation error in 'body.idea': String should have at least 5 characters"})
            return
        if SCENARIO == "malformed_200":
            self._json(200, {"status": 123})
            return
        if SCENARIO == "bad_degradation_flag":
            self._json(200, {**VALID_RESPONSE, "degradation_flags": {"knn_disabled": "yes"}})
            return
        self._json(200, VALID_RESPONSE)


server = ThreadingHTTPServer(("127.0.0.1", 18099), Handler)
try:
    print(f"Stub listening on http://127.0.0.1:18099 (scenario={SCENARIO})", flush=True)
    server.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    server.server_close()
PY
chmod 600 "$STUB_SCRIPT"
printf 'STUB_DIR=%q\n' "$STUB_DIR" >> "$RECOVERY_FILE"
printf 'RECOVERY: HAD_HISTORY=%s BACKUP_FILE=%s SNAP_FILE=%s STUB_DIR=%s RECOVERY_FILE=%s\n' \
  "${HAD_HISTORY:-}" "${BACKUP_FILE:-}" "${SNAP_FILE:-}" "$STUB_DIR" "$RECOVERY_FILE"

# Run this scenario in a dedicated bash subshell whose trap stops only this
# run's $STUB_PID and removes only the $STUB_DIR passed to it.
STUB_SCENARIO="${STUB_SCENARIO:-degraded}"
bash -c '
set -euo pipefail
STUB_DIR="$1"
STUB_SCRIPT="$2"
STUB_SCENARIO="$3"
STUB_PID=""
cleanup() {
  if [ -n "${STUB_PID:-}" ]; then
    kill "$STUB_PID" 2>/dev/null || true
    wait "$STUB_PID" 2>/dev/null || true
  fi
  rm -rf "$STUB_DIR"
}
trap cleanup INT TERM EXIT
STUB_SCENARIO="$STUB_SCENARIO" python3 "$STUB_SCRIPT" &
STUB_PID=$!
wait "$STUB_PID"
' bash "$STUB_DIR" "$STUB_SCRIPT" "$STUB_SCENARIO"
```

Confirm the stub is listening and bound to loopback only:

```bash
#!/usr/bin/env bash
set -euo pipefail
curl -sS http://127.0.0.1:18099/health
lsof -nP -iTCP:18099 -sTCP:LISTEN
```

Temporarily set `Improve Prompt` preference **DSPy URL** to `http://127.0.0.1:18099`. For each
scenario: export `STUB_SCENARIO`, run the C2 block, reopen `Improve Prompt` (and wait for the mount
health check), run the check, then `Ctrl-C` the block so its trap stops `$STUB_PID` and removes
`$STUB_DIR`. This override applies to `Improve Prompt` only (`dashboard/package.json:29-36`); see D4
and E5 for command-effective failure injection where `dspyBaseUrl` is not declared.

#### C2.1 — Degraded health

- Scenario: `STUB_SCENARIO=degraded`, `executionMode=nlac` (or legacy).
- Pass criteria:
  - [ ] Mount status shows `🟠 Backend degraded (degraded)`.
  - [ ] `/health` returned `status: "degraded"` with `degradation_flags.knn_disabled: true`.
  - [ ] Submitting does not silently succeed against a degraded stub; result reports the degraded
        health failure (`Backend health is degraded.` / error toast) and clipboard/history stay
        untouched.

#### C2.2 — Legacy unavailable

- Scenario: `STUB_SCENARIO=legacy_unavailable`, `executionMode=legacy`.
- Pass criteria:
  - [ ] Mount status shows `🟠 Backend up — Legacy model not configured`.
  - [ ] `/health` returned `200` with `legacy_available: false`, `nlac_available: true`.
  - [ ] No request is sent to `/api/v1/improve-prompt` for the legacy path while not ready.

#### C2.3 — HTTP `400` safe field mapping

- Scenario: `STUB_SCENARIO=http_400`, `executionMode=legacy` (or nlac).
- Reopen `Improve Prompt` and submit a valid input (`>=5` chars).
- Pass criteria:
  - [ ] Toast title `Backend request failed`, full message exactly:
        `Invalid request field: idea — http://127.0.0.1:18099 — the backend rejected the request - check your prompt and mode`
        (safe reason `Invalid request field: idea`, then the `dspyBaseUrl`, then the hint; `ToastHelper.error`
        joins message and hint with ` — ` at `dashboard/src/core/design/toast.tsx:18-20`, and
        `promptify-quick.tsx:554-555` prepends `${dspyBaseUrl} — ${hint}`).
  - [ ] Clipboard and `history.jsonl` are untouched.
  - [ ] Backend error log contains only status / `hasErrorCode` / `errorCode`; no raw request body.

#### C2.4 — Malformed HTTP `200` (Zod `DSPyResponseSchema`)

- Scenario: `STUB_SCENARIO=malformed_200`, `executionMode=legacy` (or nlac).
- The stub returns HTTP `200` with body `{"status": 123}`.
- Submit a valid input (`>=5` chars).
- Pass criteria:
  - [ ] Toast title `Invalid backend response`, message starts
        `Backend returned invalid response structure.`
  - [ ] Raycast console logs `[DSPy improvePrompt] ❌ Schema validation failed:` followed by an array
        of objects containing **only** `{ code, path }` (no raw response body, no secret values).
  - [ ] Clipboard and `history.jsonl` are untouched.

#### C2.5 — Config safe-mode probe (`Invalid Configuration` toast)

- Stop the stub; set `Improve Prompt` **DSPy URL** temporarily to an invalid URL such as
  `not-a-valid-url`.
- Open `Improve Prompt`.
- Pass criteria:
  - [ ] Toast title `Invalid Configuration`, message
        `Using safe mode (defaults). Check logs for details.`
  - [ ] Console logs `[Config] Failed to load config, activating safe mode: ... dspy.baseUrl must be a valid URL`.
  - [ ] The command remains usable with defaults (safe mode) rather than crashing.

#### C2.6 — Non-boolean `degradation_flags.<key>` (deterministic Zod path probe)

- Scenario: `STUB_SCENARIO=bad_degradation_flag`, `executionMode=legacy` (or `nlac`).
- The stub returns HTTP `200` healthy on `GET /health` (so the mount is ready and the request reaches
  `/api/v1/improve-prompt`) and an otherwise-valid HTTP `200` payload with
  `"degradation_flags": {"knn_disabled": "yes"}` (non-boolean) — `Content-Type`/`Content-Length` are
  set and the request body is drained for every POST route.
- Submit a valid input (`>=5` chars).
- Pass criteria:
  - [ ] Toast title `Invalid backend response`, message starts
        `Backend returned invalid response structure.` (`promptify-quick.tsx:541-542,554-555`).
  - [ ] Raycast console logs `[DSPy improvePrompt] ❌ Schema validation failed:` followed by an array
        of objects containing **only** `{ code, path }`, with
        `path: ["degradation_flags", "knn_disabled"]` (i.e. `degradation_flags.knn_disabled`) and no
        raw response body (`dashboard/src/core/llm/dspyPromptImprover.ts:299-303`).
  - [ ] Clipboard and `history.jsonl` are untouched.

#### C2.7 — Stop stub and restore `dspyBaseUrl`

`Ctrl-C` the C2 block first so its trap stops `$STUB_PID` and removes `$STUB_DIR`, then run:

```bash
#!/usr/bin/env bash
set -euo pipefail
# Confirm the port is free:
if lsof -nP -iTCP:18099 -sTCP:LISTEN; then
  echo "ERROR: stub still listening on 127.0.0.1:18099" >&2
  exit 1
fi
set +e
CURL_ERR="$(curl -sS --max-time 2 http://127.0.0.1:18099/health 2>&1 >/dev/null)"
CURL_RC=$?
set -e
if [ "$CURL_RC" -eq 0 ]; then
  echo "ERROR: stub still answering on http://127.0.0.1:18099/health" >&2
  exit 1
fi
if [ "$CURL_RC" -ne 7 ]; then
  echo "ERROR: expected connection refused (curl exit 7) on 127.0.0.1:18099, got exit $CURL_RC: $CURL_ERR" >&2
  exit 1
fi
echo "PASS: curl exit 7 connection refused (stub stopped)"
# Defensive cleanup: remove only this run's private mktemp stub directory if still present.
if [ -n "${STUB_DIR:-}" ] && [ -d "$STUB_DIR" ]; then
  case "$(basename "$STUB_DIR")" in
    raycast-smoke-stub.*) rm -rf "$STUB_DIR" ;;
    *)
      echo "Refusing to remove unexpected STUB_DIR=$STUB_DIR" >&2
      exit 1
      ;;
  esac
fi
```

- Restore **both** `Improve Prompt` **DSPy URL** (`dspyBaseUrl`) **and** **Execution Mode**
  (`executionMode`) to their **exact snapshotted original values** from `$SNAP_FILE`, or clear either
  if it was originally `unset` (do **not** hardcode `http://127.0.0.1:8001`; the manifest default is
  `http://localhost:8001`), **before** reopening and checking the target.
- Reopen `Improve Prompt` and verify target selection according to the restored `executionMode`:
  - If restored `executionMode` is `legacy` or `nlac`: console logs
    `[DSPy HealthCheck] 🌐 Attempting: <restored URL>/health` (or the manifest default
    `http://localhost:8001/health` when unset). When the restored target is healthy, require console
    `[DSPy HealthCheck] ✅ Success` and **absence of any non-ready `<Form.Description>`**
    (`promptify-quick.tsx:321-322,633` hides `backendStatusLabel` when `backendStatus === "ready"`).
    When the snapshot pointed at an offline DSPy URL, snapshot fidelity plus `🔴 Backend offline` is
    a PASS.
  - If restored `executionMode` is `ollama`: do **not** expect any `[DSPy HealthCheck]` log
    (`promptify-quick.tsx:285-306` returns before DSPy checks), and do **not** expect a console
    success log from Ollama (`ollamaClient.ts:40-56` returns `{ ok: true }` silently without logging
    success). When Ollama is reachable, require absence of `[DSPy HealthCheck]` logs, absence of
    `[PromptifyQuick] Ollama health check failed:` errors, and absence of any non-ready
    `<Form.Description>` (`promptify-quick.tsx:291-292,633` hides `backendStatusLabel` when ready).
    When Ollama is offline, snapshot fidelity plus `🔴 Ollama offline` is a PASS.

---

## Section D — `Promptify Selected` (`dashboard/src/promptify-selected.tsx`)

`Promptify Selected` always calls the backend with `mode: "legacy"` (`promptify-selected.tsx:122`)
and requires DSPy to be enabled/configured. Use a text area/terminal where you can make a selection.

### D1 — Selection `>=5` chars

1. Select text of at least 5 characters (e.g. `Explain dependency injection in one paragraph`).
2. Run `Promptify Selected`.

Pass criteria:

- [ ] Detail shows `Source: selection`, `TTV`, `Length`.
- [ ] Toast `Prompt improved!` includes `selection` and `Saved to history`.
- [ ] Clipboard contains the improved prompt.
- [ ] New `history.jsonl` entry has `source: "dspy"` and `preset: "structured"` (hardcoded in
      `promptify-selected.tsx:115,147`).

### D2 — Clipboard fallback

1. Clear any text selection (click a neutral area) and copy a `>=5` char string to clipboard.
2. Run `Promptify Selected`.

Pass criteria:

- [ ] Detail shows `Source: clipboard` (selection was short/empty, fallback used clipboard).
- [ ] Clipboard updated to improved prompt; history entry saved with `preset: "structured"`
      (`promptify-selected.tsx:115,147`).

### D3 — Empty / short input

1. Clear selection and set clipboard to empty or a string shorter than 5 chars (e.g. `abc`).
2. Run `Promptify Selected`.

Pass criteria:

- [ ] Detail renders `No Input Found` with guidance to select/copy text.
- [ ] Zero requests to `/api/v1/improve-prompt` for this run; no new history entry; clipboard
      unchanged.

### D4 — Backend error (command-effective failure injection)

`dspyBaseUrl` is declared only under `Improve Prompt` (`dashboard/package.json:29-36`);
`Promptify Selected` (`dashboard/package.json:111-116`) declares no preferences, so its
`getPreferenceValues()` read and `loadConfig()` fallback (`promptify-selected.tsx:91-98`) use the
manifest/config default `http://localhost:8001` (`defaults.ts:56`). Do **not** point `Improve
Prompt`'s `dspyBaseUrl` at the C2 stub or `18098` and expect this command to follow — the stub on
`18099` is unreachable from `Promptify Selected`. Use a command-effective backend failure instead:

1. Legacy-unready branch (only while the real candidate backend is up): if A5 returned `503`
   (`legacy_available: false` / legacy unconfigured on `:8001`), run `Promptify Selected` with `>=5`
   chars selected/on clipboard. If A5 returned `200`, mark this branch **BLOCKED** (no per-command
   URL redirect exists to inject it).
2. Connection-failure branch: from the candidate root run `make stop`. Because `make stop` uses
   `|| true` and `make health` may exit `0` on error, Make exit codes alone are insufficient —
   independently verify the stop (no listener on `:8001` AND both loopback `/health` URLs refuse
   the connection):

   ```bash
   #!/usr/bin/env bash
   set -euo pipefail
   if lsof -nP -iTCP:8001 -sTCP:LISTEN; then
     echo "ERROR: something is still listening on TCP :8001 after make stop" >&2
     exit 1
   fi
   for url in http://127.0.0.1:8001/health http://localhost:8001/health; do
     set +e
     CURL_ERR="$(curl -sS --max-time 2 "$url" 2>&1 >/dev/null)"
     CURL_RC=$?
     set -e
     if [ "$CURL_RC" -eq 0 ]; then
       echo "ERROR: $url still answered after make stop" >&2
       exit 1
     fi
     if [ "$CURL_RC" -ne 7 ]; then
       echo "ERROR: expected connection refused (curl exit 7) for $url, got exit $CURL_RC: $CURL_ERR" >&2
       exit 1
     fi
   done
   echo "PASS: no listener on :8001; both /health URLs returned curl exit 7 (connection refused)"
   ```

   Then run `Promptify Selected` with `>=5` chars selected/on clipboard.
3. Restore the backend from the candidate root with `make dev` and `make health`, then independently
   verify HTTP `200` + the 7 health keys on BOTH loopback URLs before leaving Section D (do not
   change `dspyBaseUrl`):

   ```bash
   #!/usr/bin/env bash
   set -euo pipefail
   for url in http://127.0.0.1:8001/health http://localhost:8001/health; do
     set +e
     HEALTH_OUT="$(curl -sS --max-time 5 -w '\n%{http_code}' "$url")"
     CURL_RC=$?
     set -e
     if [ "$CURL_RC" -ne 0 ]; then
       echo "ERROR: curl transport failed for $url (exit $CURL_RC)" >&2
       exit 1
     fi
     HEALTH_CODE="${HEALTH_OUT##*$'\n'}"
     HEALTH_JSON="${HEALTH_OUT%$'\n'*}"
     if [ "$HEALTH_CODE" != "200" ]; then
       echo "Expected HTTP 200 from $url, got: ${HEALTH_CODE:-<none>}" >&2
       exit 1
     fi
     printf '%s' "$HEALTH_JSON" | python3 -c 'import json,sys; d=json.load(sys.stdin); keys={"status","provider","model","dspy_configured","legacy_available","nlac_available","provider_auth_status"}; assert keys <= set(d), sorted(keys - set(d)); assert d["status"] in ("healthy","degraded"), d["status"]; print("PASS independent health HTTP 200", d["status"])'
   done
   ```

Pass criteria:

- [ ] Connection failure → Detail `Backend Not Running` (`handlers.tsx:93`, with `make dev` command
      and `curl http://localhost:8001/health` guidance); clipboard and history untouched.
- [ ] Backend up but legacy unready (only if A5 was `503`) → Detail
      `Legacy Model Not Configured` (`handlers.tsx:63-66`); clipboard and history untouched.
- [ ] If the operator's session disallows stopping the backend (`make stop`), mark the connection
      branch **BLOCKED (reason)** and do not claim pass.

---

## Section E — `Prompt Conversation` (`dashboard/src/conversation-view.tsx`)

This command persists sessions under `~/.raycast-prompt-improver/sessions/<session-id>.json`
(`SessionManager.ts:8`) and **never** writes `promptStorage` history. Verify `history.jsonl` line
count stays unchanged throughout Section E.

### E1 — `wizardMode=off` (direct legacy generation)

1. Set `Prompt Conversation` preference **Wizard Mode** to value `off` (dropdown title
   `Always Off`).
2. Open `Prompt Conversation`; enter input with `<5` chars (`abc`), submit `Start Conversation`.
3. Enter valid input `Create a prompt for reviewing HTTP security headers` and submit.

Pass criteria:

- [ ] `<5` chars: toast title `Input too short`, message
      `Please provide at least 5 characters`; no session file created.
- [ ] Valid input: wizard disabled (`wizardMode=off`), one direct legacy generation call; final
      prompt copied to clipboard; toast `Prompt copied to clipboard`; List shows `Prompt Ready`
      (`Click to copy and view details`); no clarification message.
- [ ] One session file exists in `~/.raycast-prompt-improver/sessions`; `history.jsonl` unchanged.

### E2 — `wizardMode=always`, turn 1 and turn 2 (default `maxWizardTurns=2`)

1. Set **Wizard Mode** to value `always` (dropdown title `Always On`) and explicitly
   confirm/set **Max Wizard Turns** to `2` (`2 turns`) before starting E2. If `maxWizardTurns`
   cannot be confirmed as `2`, mark E2 **BLOCKED (reason)** rather than claiming pass. Reopen
   `Prompt Conversation`.
2. Submit valid input (`>=5` chars), e.g. `Create a prompt for auditing API error responses`.
3. Verify turn 1 clarification state:
   - List shows `Wizard Active` with `2 turns remaining`, actions `Provide Details`
     (`Cmd+Shift+D`) and `Skip to Generate` (`Cmd+Shift+G`); `Skip Wizard` (`Cmd+Shift+S`) is
     available in the action panel.
   - Assistant clarification message begins `I need clarification on your request:` and lists
     generated questions.
4. Press `Cmd+Shift+D` (`Provide Details`), enter a **non-empty 1–2 char** reply (e.g. `ab`), and
   submit `Send Response`.
5. Without invoking `Provide Details` again, edit the response directly in the follow-up form
   (which stays open/re-renders on validation failure) to a valid response (`>=3` chars, e.g.
   `Focus on status codes, retry guidance, and safe error fields`), and submit.
6. Verify turn 2 (`1 turn remaining`), press `Cmd+Shift+D`, and submit a second valid response
   (`>=3` chars).

Pass criteria:

- [ ] `Max Wizard Turns` was explicitly confirmed as `2` (`2 turns`) before starting; otherwise E2
      is **BLOCKED (reason)**, not pass.
- [ ] Non-empty 1–2 char reply `ab` (or `a`): rejected by
      `improvePromptWithWizard.ts:136-139` with toast `Failed to continue` and message
      `Response too short - please provide more details or press Enter to skip`; no user message
      appended; turn count unchanged; the follow-up form remains open with the response editable
      (`conversation-view.tsx:177-184` re-enables `showFollowUpForm` when no message was saved — edit
      directly instead of invoking `Provide Details` again); no backend inference request.
- [ ] First valid response: user message appended, wizard advances to turn 2 (`1 turn remaining`)
      and shows assistant `What specific details can you provide?`; no final prompt yet.
- [ ] Second valid response: reaches `maxWizardTurns=2`, makes exactly one final legacy backend
      request, resolves wizard, copies final prompt to clipboard, toast
      `Prompt copied to clipboard`, List shows `Prompt Ready`.
- [ ] Session file in `~/.raycast-prompt-improver/sessions` contains clarification turns and final
      assistant message; `history.jsonl` remains unchanged.

### E3 — Empty reply `""` skips wizard

1. With `wizardMode=always`, start a fresh conversation and submit a valid input.
2. On the follow-up form (`Provide Details`), leave `Your Response` **empty** and submit
   `Send Response` (or confirm the empty form submission).

Pass criteria:

- [ ] Empty `""` response follows the skip path (`trimmedResponse === ""`,
      `improvePromptWithWizard.ts:141`): no user answer is appended, wizard resolves via one final
      backend request, prompt is copied and toast `Prompt copied to clipboard`.
- [ ] No `"Response too short"` error for empty input (that validation applies only to non-empty
      `<3` char replies).

### E4 — `Skip Wizard` (`Cmd+Shift+S`)

1. With `wizardMode=always`, start a fresh conversation and submit a valid input so the
   clarification turn appears.
2. Press `Cmd+Shift+S` (`Skip Wizard`) before answering.

Pass criteria:

- [ ] Wizard skips directly to final generation (`continueWizard(session.id, "")`); final prompt
      copied to clipboard; toast `Prompt copied to clipboard`; List shows `Prompt Ready`;
      clarification session preserved with final prompt.
- [ ] On backend failure during skip, toast `Failed to generate prompt` with error message and the
      session remains resolvable/recoverable.

### E5 — Error recovery preserving session

`Prompt Conversation` declares only `wizardMode` and `maxWizardTurns` (`dashboard/package.json:128-173`),
so `Improve Prompt`'s `dspyBaseUrl` preference does not apply; `getConfig` (`conversation-view.tsx:24-34`)
always falls back to `http://localhost:8001`. Use command-effective backend stop/start, not a
`18098`/`18099` URL override.

1. Explicitly confirm/set **Max Wizard Turns** to `2` (`2 turns`) before starting E5; if
   `maxWizardTurns` cannot be confirmed as `2`, mark E5 **BLOCKED (reason)** rather than claiming
   pass. Set `wizardMode=always`, open `Prompt Conversation`, submit a valid input (`>=5` chars), then
   answer turn 1 with a valid response (`>=3` chars) to reach turn 2 (`1 turn remaining`). Do **not**
   inject failure after turn 1 — `continueWizard` returns another clarification without any backend
   inference (`improvePromptWithWizard.ts:151-161`).
2. Keep this **same mounted** `Prompt Conversation` session open; do **not** reopen the command, since
   mount initializes `session` state to `null` (`conversation-view.tsx:34`).
3. From the candidate root run `make stop` (if stopping the backend is disallowed in the operator's
   session, mark E5 **BLOCKED (reason)**). Because `make stop` uses `|| true` and `make health` may
   exit `0` on error, Make exit codes alone are insufficient — independently verify the stop (no
   listener on `:8001` AND both loopback `/health` URLs refuse the connection):

   ```bash
   #!/usr/bin/env bash
   set -euo pipefail
   if lsof -nP -iTCP:8001 -sTCP:LISTEN; then
     echo "ERROR: something is still listening on TCP :8001 after make stop" >&2
     exit 1
   fi
   for url in http://127.0.0.1:8001/health http://localhost:8001/health; do
     set +e
     CURL_ERR="$(curl -sS --max-time 2 "$url" 2>&1 >/dev/null)"
     CURL_RC=$?
     set -e
     if [ "$CURL_RC" -eq 0 ]; then
       echo "ERROR: $url still answered after make stop" >&2
       exit 1
     fi
     if [ "$CURL_RC" -ne 7 ]; then
       echo "ERROR: expected connection refused (curl exit 7) for $url, got exit $CURL_RC: $CURL_ERR" >&2
       exit 1
     fi
   done
   echo "PASS: no listener on :8001; both /health URLs returned curl exit 7 (connection refused)"
   ```

   With the backend stopped, trigger final generation in the same mounted session either by:
   - answering turn 2 with a valid response and submitting `Send Response`, or
   - pressing `Skip Wizard` (`Cmd+Shift+S`).
   Both are the only paths that reach `generateFinalPrompt` (`improvePromptWithWizard.ts:163-166`).
4. From the candidate root restore backend availability with `make dev` + `make health`, then
   independently verify HTTP `200` + the 7 health keys on BOTH loopback URLs, keeping the same
   mounted session open:

   ```bash
   #!/usr/bin/env bash
   set -euo pipefail
   for url in http://127.0.0.1:8001/health http://localhost:8001/health; do
     set +e
     HEALTH_OUT="$(curl -sS --max-time 5 -w '\n%{http_code}' "$url")"
     CURL_RC=$?
     set -e
     if [ "$CURL_RC" -ne 0 ]; then
       echo "ERROR: curl transport failed for $url (exit $CURL_RC)" >&2
       exit 1
     fi
     HEALTH_CODE="${HEALTH_OUT##*$'\n'}"
     HEALTH_JSON="${HEALTH_OUT%$'\n'*}"
     if [ "$HEALTH_CODE" != "200" ]; then
       echo "Expected HTTP 200 from $url, got: ${HEALTH_CODE:-<none>}" >&2
       exit 1
     fi
     printf '%s' "$HEALTH_JSON" | python3 -c 'import json,sys; d=json.load(sys.stdin); keys={"status","provider","model","dspy_configured","legacy_available","nlac_available","provider_auth_status"}; assert keys <= set(d), sorted(keys - set(d)); assert d["status"] in ("healthy","degraded"), d["status"]; print("PASS independent health HTTP 200", d["status"])'
   done
   ```
5. Retry in that preserved session: press `Cmd+Shift+G` — labeled `Generate with Saved Answers` when
   `0 turns remaining`, or `Skip to Generate` when turns remain (`conversation-view.tsx:363`) — which
   calls `continueWizard(session.id, "")` using the preserved session answers, or answer the remaining
   turn.

Pass criteria:

- [ ] `Max Wizard Turns` was explicitly confirmed as `2` (`2 turns`) before starting E5; otherwise E5
      is **BLOCKED (reason)**, not pass.
- [ ] Failure shows toast `Failed to continue` (follow-up submit, `conversation-view.tsx:184`) or
      `Failed to generate prompt` (Skip Wizard, `conversation-view.tsx:234`) with the error message;
      the session file remains under `~/.raycast-prompt-improver/sessions/<session-id>.json` with saved
      user answers and an unresolved wizard (`improvePromptWithWizard.ts:163-165` keeps answers on
      failure; `conversation-view.tsx:174-179` reloads latest session and clears the input when the
      answer was saved).
- [ ] After restoring backend availability, retrying in the same session via
      `Cmd+Shift+G` (`Generate with Saved Answers` / `Skip to Generate`) or resubmitting succeeds:
      final prompt copied to clipboard, toast `Prompt copied to clipboard`, List shows `Prompt Ready`;
      session file contains the final assistant message; `history.jsonl` still unchanged (Section E
      never writes `promptStorage`).
- [ ] Note: when `wizardMode=off` and the initial direct generation fails, the session is deleted
      (`improvePromptWithWizard.ts:98-101`); that is expected. Record the observed path.

---

## Section F — `Prompt History` (`prompt-history.tsx`, `prompt-history-detail.tsx`)

Use the backup and `HAD_HISTORY` recorded in **Preconditions P2**; do not re-back up here.

### F1 — File append order (oldest→newest) and UI newest-first order

`savePrompt()` appends chronologically to `history.jsonl` (`promptStorage.ts:99-103`) and
`trimHistory()` keeps the tail 20 lines in file order (`promptStorage.ts:170-180`). The newest-first
ordering exists only during retrieval: `getPromptHistory()` sorts by `timestamp` descending at
`promptStorage.ts:132`. Verify the on-disk append order first:

```bash
python3 - <<'PY'
import json, os
p = os.path.expanduser("~/.raycast-prompt-improver/prompts/history.jsonl")
entries = [json.loads(line) for line in open(p, encoding="utf-8") if line.strip()]
ts = [e["timestamp"] for e in entries]
assert len(entries) <= 20, f"history.jsonl exceeds 20 lines: {len(entries)}"
assert ts == sorted(ts), "history.jsonl must preserve append order oldest-to-newest (trim keeps tail 20)"
print("entries", len(entries), "oldest", ts[0] if ts else None, "newest", ts[-1] if ts else None)
PY
```

Pass criteria:

- [ ] On disk (`promptStorage.ts:99-103,132,175-180`): `history.jsonl` contains the last <= 20 lines
      in **append order oldest-to-newest** (`savePrompt` appends; `trimHistory` keeps
      `lines.slice(-MAX_HISTORY)` without reversing).
- [ ] Open `Prompt History`: entries render **newest-first** (the newest entry is at the top) because
      `getPromptHistory(20)` sorts by `timestamp` descending during retrieval only
      (`promptStorage.ts:132`).
- [ ] Newest Section B/D prompt appears at the top; subtitle shows
      `<time> • <inputLength> → <promptLength> chars`; accessory shows `Backend` for `source: dspy`
      (and confidence only when non-null).

### F2 — Max-20 trim (tail 20 lines in append order)

`savePrompt()` appends and immediately calls `trimHistory()`, which keeps the last 20 lines
(`promptStorage.ts:170-180`, `lines.slice(-MAX_HISTORY)` at line 176). Verify with the actual test
writes; to exercise the trim deterministically while the original history is safely backed up, seed
20 synthetic entries (timestamps increasing with append order) and trigger one UI save
(`Promptify Selected` or `Improve Prompt`), then re-check:

```bash
python3 - <<'PY'
import json, os, time
p = os.path.expanduser("~/.raycast-prompt-improver/prompts/history.jsonl")
base_ts = int(time.time() * 1000) - 60_000
with open(p, "a", encoding="utf-8") as f:
    for i in range(20):
        f.write(json.dumps({
            "id": f"smoke-trim-{i}",
            "timestamp": base_ts + i,
            "prompt": f"Smoke trim seed prompt {i}",
            "source": "dspy",
            "inputLength": 5,
            "preset": "structured",
        }) + "\n")
print("seeded 20 entries; now trigger one UI save, then run F2 verification")
PY
wc -l ~/.raycast-prompt-improver/prompts/history.jsonl
```

After the one UI save, verify exact tail-20 retention:

```bash
python3 - <<'PY'
import json, os
p = os.path.expanduser("~/.raycast-prompt-improver/prompts/history.jsonl")
entries = [json.loads(line) for line in open(p, encoding="utf-8") if line.strip()]
assert len(entries) == 20, f"expected exactly 20 entries, got {len(entries)}"
assert [e["id"] for e in entries[:19]] == [f"smoke-trim-{i}" for i in range(1, 20)], [e["id"] for e in entries[:19]]
assert all(e["id"] != "smoke-trim-0" for e in entries), "smoke-trim-0 must have been dropped"
assert not entries[19]["id"].startswith("smoke-trim-"), entries[19]["id"]
assert bool(entries[19].get("prompt")), "newest UI save must have a non-empty prompt"
assert entries[19]["timestamp"] > entries[18]["timestamp"], "newest UI save must be newer than seed 19"
ts = [e["timestamp"] for e in entries]
assert ts == sorted(ts), "append order oldest-to-newest must be preserved"
print("PASS F2 exact tail-20 retention: dropped smoke-trim-0, kept 1..19 +", entries[19]["id"])
PY
```

Pass criteria:

- [ ] After one additional UI save, `history.jsonl` has **exact 20 lines (`== 20`)** in append order
      oldest-to-newest: `smoke-trim-0` was dropped, `smoke-trim-1` through `smoke-trim-19` are retained
      in exact order, and the new UI save is at index 19 (`timestamp` greater than entry 18,
      non-empty `prompt`, id not `smoke-trim-*`); `lines.slice(-MAX_HISTORY)` keeps the tail 20 and
      the F2 verification snippet passes.
- [ ] Entries in `history.jsonl` remain valid JSONL after the atomic temp+rename trim
      (`promptStorage.ts:177-180`).
- [ ] Reopen `Prompt History` (or refetch): UI still renders newest-first from the sorted retrieval
      (`promptStorage.ts:132`).

### F3 — `View Details` metadata and literal fence

1. Select a newly generated entry in `Prompt History`, press `Cmd+Shift+V` (`View Details`).

Pass criteria:

- [ ] Detail metadata includes `Source: Backend (mode not recorded)` (for `source: dspy`), timestamp,
      `Input Length`, `Output Length`, and `Preset` when present.
- [ ] Confidence metadata row (`Saved confidence`) is shown only when `meta.confidence != null`.
- [ ] Markdown preview is a **literal code fence** (`literalPreview(entry.prompt)`): prompt content
      containing backticks/Markdown/links is shown as literal text in a fence longer than the
      longest backtick run, not rendered as links or headings.
- [ ] `Copy Prompt` (`Cmd+C`) and `Paste Prompt` actions work on the unwrapped original prompt.

### F4 — Persistence across reopen

- Close and reopen `Prompt History`.
- Pass criteria:
  - [ ] Entries persist across reopen (backed by `history.jsonl`, which remains in append order
        oldest-to-newest), and the reopened UI renders them newest-first via the sorted retrieval
        (`promptStorage.ts:132`).

### F5 — `Clear History` (`Cmd+Shift+D`)

`Clear History` calls `clearHistory()` and shows a toast, but does **not** reset the mounted list's
React state (`prompt-history.tsx:30-36`); `PromptHistoryList` loads entries only once in its mount
`useEffect` (`prompt-history.tsx:51-73`). So verify file deletion and idempotency separately, then
reopen the command before asserting the empty view.

1. Press `Cmd+Shift+D` (`Clear History`).
2. Verify file deletion from the shell:

```bash
if [ -e "$HOME/.raycast-prompt-improver/prompts/history.jsonl" ]; then
  echo "ERROR: history.jsonl still exists" >&2
  exit 1
else
  echo "PASS: history.jsonl removed"
fi
```

3. Invoke `Cmd+Shift+D` a second time while the old view is still mounted (this verifies idempotent
   `clearHistory`: `ENOENT` returns cleanly, `promptStorage.ts:155-165`).
4. Close and reopen `Prompt History` (remount triggers the `useEffect` load), then assert the empty
   view.

Pass criteria:

- [ ] First invocation deletes `~/.raycast-prompt-improver/prompts/history.jsonl` and shows toast
      `History cleared`. The currently mounted list may still show stale rows because React state is
      not reset immediately (`prompt-history.tsx:30-36,51-73`) — do not assert empty view yet.
- [ ] Second invocation is idempotent: no crash/error, toast `History cleared` again (`clearHistory`
      treats `ENOENT` as already cleared, `promptStorage.ts:155-165`).
- [ ] After **reopening** `Prompt History`, `getPromptHistory(20)` returns `[]` for the missing file
      (`promptStorage.ts:135-138`) and the list renders `No Prompt History` empty view
      (`prompt-history.tsx:86-88`).
- [ ] Section H restores the original history (if `HAD_HISTORY=1`) or leaves it absent
      (`HAD_HISTORY=0`).

---

## Section G — `Browse Prompts` (`dashboard/src/browse-prompts.tsx`)

`Browse Prompts` never caches or writes catalog data; it reads only the selected provenance file and
its validated sibling catalog (`privatePromptCatalog.ts:217-231`).

### G1 — Empty preferences

1. Clear both `Browse Prompts` preferences (`Catalog Provenance File` and `Provenance SHA-256`) so
   both are unset/empty (record their snapshot state from P3).
2. Open `Browse Prompts`.

Pass criteria:

- [ ] Empty view title `Choose Your Private Catalog`; description
      `Extract the private catalog bundle and select its provenance JSON and approved SHA-256 in Preferences.`
- [ ] No catalog file read attempted.

### G2 — Invalid path / SHA (no stale catalog)

1. Set `Catalog Provenance File` to an absolute nonexistent path (e.g.
   `/tmp/does-not-exist.catalog.provenance.json`) and a 64-hex SHA; open `Browse Prompts`.
2. Set an existing absolute provenance path (if available) with an incorrect 64-hex SHA; reopen.
3. If a valid catalog was previously loaded, change one preference to an invalid value and observe
   the view immediately.

Pass criteria:

- [ ] Empty view title `Catalog Not Verified`; description
      `Check the provenance file, its SHA-256, and the matching catalog beside it. No old catalog was loaded.`
- [ ] Zero categories/prompts from any previously loaded catalog remain visible (`current` key
      matches only the current preference pair and reload invalidates stale results).

### G3 — Valid provenance + SHA (provisional catalog)

1. Set `Catalog Provenance File` to an absolute path to a valid provenance JSON and
   `Provenance SHA-256` to the separately supplied 64-character SHA-256. Verify with:

```bash
PROV="/absolute/path/to/<name>.catalog.provenance.json"
shasum -a 256 "$PROV"
```

2. Open `Browse Prompts`.

Pass criteria:

- [ ] Navigation title `Browse Prompts (Provisional)`.
- [ ] Exactly the 6 taxonomy categories render as sections, in order:
      `Auditoría`, `Investigación`, `Orquestación`, `Verificación`, `Pruebas`, `Documentación`.
- [ ] `Preview Prompt` shows the literal preview (`literalPreview(prompt.body)`) with code fence;
      `Copy Prompt` (`Cmd+C`) and `Paste Prompt` receive the unwrapped original body.
- [ ] If no valid private bundle is available on this machine, record G3 as **blocked** (do not
      fabricate a catalog) and note why in the evidence block.

---

## Section H — Post-Zod-v4 Sign-Off & Unconditional Restore

Restore state **unconditionally** — on success, failure, or interruption — before sign-off.

### H0 — Fresh-Shell Interruption Recovery

Use this if the original shell is lost (terminal closed, machine rebooted, agent session ended) and
`RUN_ID`, `HAD_HISTORY`, `BACKUP_FILE`, `SNAP_FILE`, `STUB_DIR`, or `RECOVERY_FILE` are no longer in
the environment. The private mode-`0600` recovery record created in P2 records the exact paths and
run identity (`RUN_ID`, `STARTED_AT_UTC`, `CANDIDATE_ROOT`, `HAD_HISTORY`, `BACKUP_FILE`,
`RECOVERY_FILE`, plus `SNAP_FILE`/`STUB_DIR` once written by P3/C2).

**H0 NEVER auto-selects the newest recovery record**: mtime order can pick a different run's record
and cause a wrong-run history restore or deletion. You must identify your own run from the `RUN_ID`
and `RECOVERY_FILE` copied into your run notes in **P2**.

**Step 1 — read-only discovery (modifies nothing):** list candidate records and inspect their
metadata manually to find the record matching your run notes:

```bash
#!/usr/bin/env bash
set -euo pipefail
# READ-ONLY: newest first, for visual inspection only (never auto-selected).
ls -lt "${TMPDIR:-/tmp}"/raycast-smoke-recovery.* 2>/dev/null || true
# Inspect each record's identity/paths and match RUN_ID + RECOVERY_FILE against your P2 run notes:
for f in "${TMPDIR:-/tmp}"/raycast-smoke-recovery.*; do
  [ -e "$f" ] || continue
  echo "== $f"
  ls -l "$f"
  grep -E '^(RUN_ID|STARTED_AT_UTC|CANDIDATE_ROOT|HAD_HISTORY|BACKUP_FILE|RECOVERY_FILE)=' "$f" || true
done
```

**Step 2 — explicitly export your run's identity** (replace both placeholders with the exact
`RUN_ID` and `RECOVERY_FILE` strings from your P2 run notes):

```bash
export RECOVERY_FILE="/absolute/path/from/your/run/notes/raycast-smoke-recovery.XXXXXX"
export EXPECTED_RUN_ID="<RUN_ID from your P2 run notes>"
```

**Step 3 — validate before sourcing, then load, stop this run's stub, and verify the snapshot:**

```bash
#!/usr/bin/env bash
set -euo pipefail
: "${RECOVERY_FILE:?RECOVERY_FILE must be explicitly exported from your run notes; H0 never auto-selects}"
: "${EXPECTED_RUN_ID:?EXPECTED_RUN_ID must be explicitly exported from your run notes}"

# 1) Read-only validation BEFORE sourcing anything: regular non-symlink file, owned by current
#    UID, exact mode 0600, allowed basename, allowlisted KEY=VALUE assignments with no shell
#    metacharacter injection, RUN_ID == EXPECTED_RUN_ID, RECOVERY_FILE == provided path.
python3 - "$RECOVERY_FILE" "$EXPECTED_RUN_ID" <<'PY'
import os
import re
import shlex
import stat
import sys

ALLOWED_KEYS = {
    "RUN_ID",
    "STARTED_AT_UTC",
    "CANDIDATE_ROOT",
    "HAD_HISTORY",
    "BACKUP_FILE",
    "RECOVERY_FILE",
    "SNAP_FILE",
    "STUB_DIR",
}
SINGLE_VALUE_KEYS = ALLOWED_KEYS - {"STUB_DIR"}
SAFE_UNQUOTED = re.compile(r"[A-Za-z0-9_./:@%+=,-]")
FORBIDDEN_ANYWHERE = set("$`;|&><\n\r\x00")


def fail(msg):
    print(f"RECOVERY VALIDATION FAILED: {msg}", file=sys.stderr)
    raise SystemExit(1)


if len(sys.argv) != 3:
    fail("usage: RECOVERY_FILE EXPECTED_RUN_ID")
path, expected_run_id = sys.argv[1], sys.argv[2]
if not expected_run_id:
    fail("EXPECTED_RUN_ID is empty")

try:
    st = os.lstat(path)
except OSError as exc:
    fail(f"cannot lstat {path}: {exc}")

if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
    fail(f"{path} is not a regular non-symlink file")
if st.st_uid != os.getuid():
    fail(f"{path} is not owned by current uid {os.getuid()}")
if stat.S_IMODE(st.st_mode) != 0o600:
    fail(f"{path} mode is {oct(stat.S_IMODE(st.st_mode))}, expected 0600")
if not os.path.basename(path).startswith("raycast-smoke-recovery."):
    fail(f"{path} basename must start with raycast-smoke-recovery.")

try:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        content = fh.read()
except (OSError, UnicodeDecodeError) as exc:
    fail(f"cannot read {path}: {exc}")


def validate_rhs(rhs):
    if any(ch in FORBIDDEN_ANYWHERE for ch in rhs):
        fail(f"forbidden shell metacharacter in value: {rhs!r}")
    if len(rhs) >= 2 and rhs[0] == "'" and rhs[-1] == "'":
        inner = rhs[1:-1]
        if "'" in inner or "\\" in inner:
            fail(f"unsupported single-quoted value: {rhs!r}")
        return
    i = 0
    while i < len(rhs):
        ch = rhs[i]
        if ch == "\\":
            if i + 1 >= len(rhs) or rhs[i + 1] in FORBIDDEN_ANYWHERE:
                fail(f"bad backslash escape in value: {rhs!r}")
            i += 2
            continue
        if ch in " '\"$`":
            fail(f"unsupported quoting/character {ch!r} in value: {rhs!r}")
        if not SAFE_UNQUOTED.match(ch):
            fail(f"unsafe character {ch!r} in value: {rhs!r}")
        i += 1


parsed = {}
for raw_line in content.split("\n"):
    line = raw_line.rstrip("\r")
    if line == "":
        continue
    if "=" not in line:
        fail(f"non-assignment line rejected: {line!r}")
    key, _, rhs = line.partition("=")
    if key not in ALLOWED_KEYS:
        fail(f"unexpected key {key!r}")
    if key in SINGLE_VALUE_KEYS and key in parsed:
        fail(f"duplicate key {key!r}")
    validate_rhs(rhs)
    try:
        tokens = shlex.split(line, comments=False, posix=True)
    except ValueError as exc:
        fail(f"shlex parse error for {line!r}: {exc}")
    if len(tokens) != 1 or not tokens[0].startswith(key + "="):
        fail(f"line does not parse to exactly one KEY=VALUE token: {line!r}")
    parsed[key] = tokens[0][len(key) + 1 :]

if parsed.get("RUN_ID") != expected_run_id:
    fail(f"RUN_ID mismatch: file has {parsed.get('RUN_ID')!r}, expected {expected_run_id!r}")
if parsed.get("RECOVERY_FILE") != path:
    fail(f"RECOVERY_FILE mismatch: file has {parsed.get('RECOVERY_FILE')!r}, path is {path!r}")
if os.path.realpath(parsed["RECOVERY_FILE"]) != os.path.realpath(path):
    fail("RECOVERY_FILE realpath mismatch")
print(f"PASS recovery validation: RUN_ID={parsed['RUN_ID']} RECOVERY_FILE={path}")
PY

# Only after the validator exits 0: inspect and source the verified record.
ls -l "$RECOVERY_FILE"
cat "$RECOVERY_FILE"
# shellcheck disable=SC1090
source "$RECOVERY_FILE"
RUN_ID="${RUN_ID:?missing RUN_ID in $RECOVERY_FILE}"
HAD_HISTORY="${HAD_HISTORY:-}"
BACKUP_FILE="${BACKUP_FILE:-}"
SNAP_FILE="${SNAP_FILE:-}"
STUB_DIR="${STUB_DIR:-}"
export RUN_ID HAD_HISTORY BACKUP_FILE SNAP_FILE STUB_DIR RECOVERY_FILE
printf 'Recovered: RUN_ID=%s HAD_HISTORY=%s BACKUP_FILE=%s SNAP_FILE=%s STUB_DIR=%s RECOVERY_FILE=%s\n' \
  "$RUN_ID" "$HAD_HISTORY" "$BACKUP_FILE" "$SNAP_FILE" "$STUB_DIR" "$RECOVERY_FILE"

# 2) Stop only this run's leftover stub ($STUB_DIR/stub.py) and remove only STUB_DIR:
if [ -n "$STUB_DIR" ]; then
  LEFTOVER_PIDS="$(pgrep -f "$STUB_DIR/stub.py" || true)"
  if [ -n "$LEFTOVER_PIDS" ]; then
    ps -o pid=,command= -p $LEFTOVER_PIDS
    kill $LEFTOVER_PIDS 2>/dev/null || true
  fi
  case "$(basename "$STUB_DIR")" in
    raycast-smoke-stub.*)
      if [ -d "$STUB_DIR" ]; then rm -rf "$STUB_DIR"; fi
      ;;
    *)
      echo "Refusing to remove unexpected STUB_DIR=$STUB_DIR" >&2
      exit 1
      ;;
  esac
fi

# 3) Verify the recovered snapshot has all 6 preference states before restoring:
if [ -n "$SNAP_FILE" ] && [ -f "$SNAP_FILE" ]; then
  for pref in dspyBaseUrl executionMode wizardMode maxWizardTurns catalogProvenanceFile catalogProvenanceSha256; do
    if ! grep -q "^${pref}_STATE=" "$SNAP_FILE"; then
      echo "Missing ${pref}_STATE in $SNAP_FILE" >&2
      exit 1
    fi
  done
  echo "PASS: snapshot has all 6 preference states"
fi
```

Then, in the same fresh shell (variables are exported by the block above):

1. Run **H1** below to restore `~/.raycast-prompt-improver/prompts/history.jsonl` from `$BACKUP_FILE`
   when `HAD_HISTORY=1` (or remove it when `HAD_HISTORY=0`).
2. Run **H2** below to source `$SNAP_FILE` and print every `SET → <value>` / `UNSET → clear` action
   for all 6 preferences (`dspyBaseUrl`, `executionMode`, `wizardMode`, `maxWizardTurns`,
   `catalogProvenanceFile`, `catalogProvenanceSha256`), then apply them in Raycast.
3. After H1/H2 pass, run **H4** below to remove `$BACKUP_FILE`, `$SNAP_FILE`, `$RECOVERY_FILE`, and
   unset the recovered variables.

### H1 — Restore `history.jsonl` (`HAD_HISTORY`)

```bash
#!/usr/bin/env bash
set -euo pipefail
: "${HAD_HISTORY:?HAD_HISTORY must be set from Preconditions P2}"
HISTORY_DIR="$HOME/.raycast-prompt-improver/prompts"
HISTORY_FILE="$HISTORY_DIR/history.jsonl"

if [ "$HAD_HISTORY" = "1" ]; then
  test -n "${BACKUP_FILE:?BACKUP_FILE must be set when HAD_HISTORY=1}"
  test -f "$BACKUP_FILE"
  mkdir -p "$HISTORY_DIR"
  RESTORE_TMP="$(umask 077 && mktemp "${HISTORY_DIR}/.history.restore.XXXXXX")"
  chmod 600 "$RESTORE_TMP"
  cat "$BACKUP_FILE" > "$RESTORE_TMP"
  mv "$RESTORE_TMP" "$HISTORY_FILE"
  chmod 600 "$HISTORY_FILE"
  echo "restored history.jsonl (mode 0600) from $BACKUP_FILE"
  shasum -a 256 "$HISTORY_FILE"
elif [ "$HAD_HISTORY" = "0" ]; then
  rm -f "$HISTORY_FILE"
  echo "removed test-created history.jsonl (original absence preserved)"
else
  echo "Invalid HAD_HISTORY=$HAD_HISTORY" >&2
  exit 1
fi
```

Pass criteria:

- [ ] If `HAD_HISTORY=1`: `history.jsonl` exists, mode `0600`, byte-identical SHA-256 to the P2
      original.
- [ ] If `HAD_HISTORY=0`: `history.jsonl` does not exist.

### H2 — Restore ALL 6 preferences from `$SNAP_FILE` (no hardcoded URL)

Print the exact restoration actions from the snapshot. Then apply them in the Raycast extension
preferences UI: use the recorded **value** when `STATE=set`, and **clear the preference** when
`STATE=unset` (do **not** hardcode `http://127.0.0.1:8001`; manifest defaults apply when unset).

```bash
#!/usr/bin/env bash
set -euo pipefail
: "${SNAP_FILE:?SNAP_FILE must point to the Preconditions P3 snapshot file}"
test -s "$SNAP_FILE"
printf 'SNAP_FILE=%s\n' "$SNAP_FILE"
ls -l "$SNAP_FILE"
# shellcheck disable=SC1090
source "$SNAP_FILE"
for pref in dspyBaseUrl executionMode wizardMode maxWizardTurns catalogProvenanceFile catalogProvenanceSha256; do
  state_var="${pref}_STATE"
  value_var="${pref}_VALUE"
  state="${!state_var:?missing $state_var in $SNAP_FILE}"
  value="${!value_var-}"
  if [ "$state" = "unset" ]; then
    printf '%s: UNSET → clear/leave unset in Raycast preferences (manifest default applies)\n' "$pref"
  elif [ "$state" = "set" ]; then
    printf '%s: SET → %s\n' "$pref" "$value"
  else
    echo "invalid state for $pref: $state" >&2
    exit 1
  fi
done
```

Pass criteria:

- [ ] All 6 preferences match `$SNAP_FILE` exactly: `dspyBaseUrl`, `executionMode`, `wizardMode`,
      `maxWizardTurns`, `catalogProvenanceFile`, `catalogProvenanceSha256` (both `Wizard Mode` and
      `Max Wizard Turns` under `Prompt Conversation`); any originally unset preference is cleared,
      not populated with `http://127.0.0.1:8001`.
- [ ] Verify restoration fidelity **independently of DSPy backend readiness**: compare each Raycast
      preference UI field against the H2 printed `SET → <value>` / `UNSET → clear` lines (and against
      `source "$SNAP_FILE"` values). An originally offline snapshot URL (e.g. `http://127.0.0.1:18098`)
      or `executionMode=ollama` is a PASS when the UI matches the snapshot even if `Improve Prompt`
      shows `🔴 Backend offline` / `🔴 Ollama offline`.
- [ ] Reload the extension (restart `npm run dev` or quit/reopen Raycast so `loadConfig` module cache
      is fresh) and verify target selection according to the restored `executionMode`:
      - For `executionMode=legacy`/`nlac`: console logs
        `[DSPy HealthCheck] 🌐 Attempting: <restored URL>/health` (or manifest default when unset).
        Per `promptify-quick.tsx:321-322,633`, when `backendStatus === "ready"`,
        `<Form.Description text={backendStatusLabel} />` is deliberately hidden (a visible
        `🟢 Backend ready` badge is **never** rendered). When the restored target is healthy,
        require console `[DSPy HealthCheck] ✅ Success` **and the absence of any non-ready
        `<Form.Description>`** (`🟠 Backend degraded (...)`, `🟠 Backend up — ...`,
        `🔴 Backend offline`). For an offline snapshot target, require snapshot fidelity plus
        `🔴 Backend offline`.
      - For `executionMode=ollama`: do **not** expect any `[DSPy HealthCheck]` log
        (`promptify-quick.tsx:285-306` returns before DSPy checks), and do **not** expect a console
        success log from Ollama (`ollamaClient.ts:40-56` returns `{ ok: true }` silently without
        logging success). Per `promptify-quick.tsx:291-292,633`, when `backendStatus === "ready"`,
        `<Form.Description text={backendStatusLabel} />` is deliberately hidden (a visible
        `🟢 Ollama ready` badge is **never** rendered). When Ollama is reachable, require absence of
        `[DSPy HealthCheck]` logs, absence of `[PromptifyQuick] Ollama health check failed:` errors,
        **and the absence of any non-ready `<Form.Description>`**. For an offline snapshot target,
        require snapshot fidelity plus `🔴 Ollama offline`.
- [ ] Open `Prompt Conversation` and confirm BOTH `Wizard Mode` and `Max Wizard Turns` match the
      snapshot; open `Browse Prompts` and confirm catalog state matches the snapshot.

### H3 — Confirm disposable stub is stopped

```bash
#!/usr/bin/env bash
set -euo pipefail
if lsof -nP -iTCP:18099 -sTCP:LISTEN; then
  echo "ERROR: stub still listening on 127.0.0.1:18099" >&2
  exit 1
else
  echo "PASS: nothing listening on 127.0.0.1:18099"
fi
set +e
CURL_ERR="$(curl -sS --max-time 2 http://127.0.0.1:18099/health 2>&1 >/dev/null)"
CURL_RC=$?
set -e
if [ "$CURL_RC" -eq 0 ]; then
  echo "ERROR: stub still answering on http://127.0.0.1:18099/health" >&2
  exit 1
fi
if [ "$CURL_RC" -ne 7 ]; then
  echo "ERROR: expected connection refused (curl exit 7) on 127.0.0.1:18099, got exit $CURL_RC: $CURL_ERR" >&2
  exit 1
fi
echo "PASS: curl exit 7 connection refused (stub stopped)"
if [ -n "${STUB_DIR:-}" ] && [ -e "$STUB_DIR" ]; then
  echo "ERROR: leftover stub directory $STUB_DIR" >&2
  exit 1
else
  echo "PASS: stub directory absent"
fi
```

Pass criteria:

- [ ] No process listening on `127.0.0.1:18099`; `/health` there fails with connection refused.
- [ ] No leftover `$STUB_DIR` directory (the dedicated bash trap removed it on `int`/`term`/`exit`).

### H4 — Secure cleanup of temporary sensitive files

After confirming H1–H3 passed:

```bash
#!/usr/bin/env bash
set -euo pipefail
rm -f "${BACKUP_FILE:-/nonexistent}" "${SNAP_FILE:-/nonexistent}" "${RECOVERY_FILE:-/nonexistent}"
if [ -n "${STUB_DIR:-}" ] && [ -d "$STUB_DIR" ]; then
  case "$(basename "$STUB_DIR")" in
    raycast-smoke-stub.*) rm -rf "$STUB_DIR" ;;
    *)
      echo "Refusing to remove unexpected STUB_DIR=$STUB_DIR" >&2
      exit 1
      ;;
  esac
fi
unset RUN_ID EXPECTED_RUN_ID HAD_HISTORY BACKUP_FILE SNAP_FILE STUB_DIR RECOVERY_FILE
```

Pass criteria:

- [ ] Backup, snapshot, and recovery files are removed (`BACKUP_FILE` may already be empty when
      `HAD_HISTORY=0`); no leftover `$STUB_DIR` directory remains.

### H5 — Post-Zod-v4 sign-off evidence block

Fill every field. Record `PASS`, `FAIL`, or `BLOCKED (reason)`; do not mark unchecked items as pass.

```text
Date: ____________________ (YYYY-MM-DD)
Candidate root (`CANDIDATE_ROOT=${CANDIDATE_ROOT:-$(git rev-parse --show-toplevel)}`): ____________________
Branch (`git -C "$CANDIDATE_ROOT" rev-parse --abbrev-ref HEAD`): ____________________
Backend revision SHA (`git -C "$CANDIDATE_ROOT" rev-parse HEAD`): ____________________
Extension revision SHA (`git -C "$CANDIDATE_ROOT/dashboard" rev-parse HEAD`): ____________________
Operator: ____________________
Backend URL used for baseline: http://127.0.0.1:8001
ENVIRONMENT branch observed: [ ] non-production (200 degraded / 503 unavailable)  [ ] production (403 both)
History restore mode: HAD_HISTORY=[0/1] restored=[PASS/FAIL]
Stub 127.0.0.1:18099 stopped: [PASS/FAIL]
```

Zod v4 / UI contract sign-off:

- [ ] **`DSPyHealthSchema`** — A1 `/health` returns all 7 keys and validates; A3 capabilities
      consistent; C2.1 degraded and C2.2 legacy-unavailable mounts render the expected non-ready
      labels without schema errors. Result: `[PASS/FAIL/BLOCKED]` Notes: ____________________
- [ ] **`DSPyResponseSchema`** — C2.4 malformed HTTP `200` `{"status": 123}` produces toast
      `Invalid backend response` and console Zod issue objects with only `{code, path}` (no raw
      body/secret); no clipboard/history pollution. Result: `[PASS/FAIL/BLOCKED]`
      Notes: ____________________
- [ ] **`degradation_flags.<key>` path reporting** — active degradation flags render as
      `Degradation` metadata labels (`metrics_failed`, `knn_disabled`, `persistence_failed`,
      `complex_strategy_disabled` only when reported complexity is `complex`), and the deterministic
      C2.6 `STUB_SCENARIO=bad_degradation_flag` probe (HTTP `200` healthy `/health`, otherwise-valid
      HTTP `200` payload with `"degradation_flags": {"knn_disabled": "yes"}`) produces toast
      `Invalid backend response` plus console Zod issue objects with only `{code, path}` where
      `path` is `["degradation_flags", "knn_disabled"]` (`degradation_flags.knn_disabled`) per
      `dspyPromptImprover.ts:299-303`; clipboard/history untouched. Result: `[PASS/FAIL/BLOCKED]`
      Notes: ____________________
- [ ] **`null` confidence omission** — when backend `confidence` is `null`/missing, schema
      transforms it to `undefined`; UI omits `Confidence` metadata row and `% reported confidence`
      line; history does not show a fake percentage. Result: `[PASS/FAIL/BLOCKED]`
      Notes: ____________________
- [ ] **Config safe-mode** — C2.5 invalid `dspyBaseUrl` triggers toast `Invalid Configuration`
      (`Using safe mode (defaults). Check logs for details.`) and command degrades to defaults
      without crashing. Result: `[PASS/FAIL/BLOCKED]` Notes: ____________________

Final summary: `[PASS / FAIL / BLOCKED]` — ____________________
