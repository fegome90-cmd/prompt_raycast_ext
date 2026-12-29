# AGENTS.md

Repository-level instructions for Codex in `/Users/felipe_gonzalez/Developer/raycast_ext`.
These rules apply to the whole repository. A deeper `AGENTS.md` overrides them for
its subtree.

## Commands

Run commands from the repository root unless noted otherwise.

| Purpose | Command |
| --- | --- |
| Install Python dependencies | `make setup` |
| Start backend | `make dev` |
| Check backend | `make status` and `make health` |
| Stop backend | `make stop` |
| Backend tests | `make test` |
| Quality evaluation | `make eval` or `make eval-full` |
| Check Raycast localhost permission | `make ray-check` |
| Start Raycast development | `make ray-dev` |
| Frontend tests | `cd dashboard && npm run test` |
| Frontend lint | `cd dashboard && npm run lint` |

The local FastAPI backend defaults to `http://localhost:8001`. Keep backend and
frontend endpoint defaults, response shapes, enum values, and error contracts in
sync. Treat `8000` values in legacy documentation or fixtures as potentially
stale; verify them before changing runtime configuration or tests.

## Working Rules

- Keep changes minimal, scoped to the requested files, and reversible. Preserve
  unrelated worktree changes and do not rewrite generated artifacts unless the
  task explicitly requires it.
- Use conventional commits. Never add `Co-Authored-By` or AI attribution.
- Validate with the smallest relevant command set before claiming completion.
  Report skipped or blocked checks instead of presenting them as passed.
- In new or modified Python code, catch specific exceptions; do not add broad
  `except Exception:` handlers without a documented boundary-level reason.
- Keep `hemdov/domain/` free of IO, async orchestration, and side effects. Put
  integration concerns behind ports and adapters.
- The default execution path is DSPy through FastAPI with the configured
  LiteLLM providers. Do not change the execution path, provider defaults, or
  backend configuration without explicit approval.
- Before frontend changes that depend on the API, run `make status` and
  `make health`. Keep `dashboard/package.json`'s `"localhost": true` permission.
- Frontend checks require `dashboard/node_modules`; if dependencies are absent,
  install them in `dashboard/` before running frontend checks and report that
  setup separately.

## Validation Guide

1. Identify the changed area.
2. Run its smallest relevant check from the command table.
3. For API or frontend integration changes, also run `make ray-check` and
   `make health`.
4. Review the final diff and confirm no unrelated files or generated outputs
   were included.

## References

- `README.md` — project overview and quick start.
- `Makefile` — complete command list (`make help`).
- `docs/backend/README.md` — backend details.
- `docs/RUNBOOK.md` — operational procedures.
- `docs/integrations/mcp-server.md` — MCP integration.
- `dashboard/CLAUDE.md` and `hemdov/CLAUDE.md` — area-specific legacy guidance;
  use the commands in this file as canonical and verify stale references before
  executing them.
