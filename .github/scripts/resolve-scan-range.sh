#!/usr/bin/env bash
# Resolve the commit range to scan for a GitHub push or pull_request event.
#
# Inputs (environment variables):
#   EVENT_NAME      "push" or "pull_request"
#   DEFAULT_BRANCH  default branch name (e.g. "main")
#   REF             pushed ref, e.g. "refs/heads/main" (push)
#   BEFORE          pre-push commit SHA (push; all zeros for a new ref)
#   AFTER           post-push commit SHA (push; all zeros for a deleted ref)
#   BASE_SHA        pull request base commit SHA (pull_request)
#   HEAD_SHA        pull request head commit SHA (pull_request)
#
# Outputs (appended to $GITHUB_OUTPUT when set, otherwise printed to stdout):
#   SCAN_MODE       "skip" or "range"
#   REV_ARGS        space-separated git rev-list arguments/tokens, e.g.
#                   "<base>..<head>" or "-n 50 <sha>" (split on spaces by caller)
#   LOG_OPTS        merge-aware git log options for gitleaks, always prefixed
#                   with -m (never --first-parent)
#   SKIP_REASON     human-readable reason when SCAN_MODE=skip (empty otherwise)
#
# Strictly disjoint precedence:
#   1. pull_request -> immutable BASE_SHA..HEAD_SHA
#   2. push deleted ref (AFTER all zeros) -> skip
#   3. push initial default-branch push (BEFORE all zeros and REF matches
#      refs/heads/$DEFAULT_BRANCH) -> reachable commits, capped at 50
#   4. push ordinary new branch (BEFORE all zeros, non-default) ->
#      origin/$DEFAULT_BRANCH..AFTER (skip at default tip)
#   5. push reachable nonzero BEFORE -> BEFORE..AFTER (skip if no new commits)
#   6. push force-push (unreachable BEFORE) -> reachable commits, capped at 50,
#      with a non-silent warning
set -euo pipefail

EVENT_NAME="${EVENT_NAME:-}"
DEFAULT_BRANCH="${DEFAULT_BRANCH:-main}"
REF="${REF:-}"
BEFORE="${BEFORE:-}"
AFTER="${AFTER:-}"
BASE_SHA="${BASE_SHA:-}"
HEAD_SHA="${HEAD_SHA:-}"

emit_output() {
  local key="$1"
  local value="$2"
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    printf '%s=%s\n' "$key" "$value" >> "$GITHUB_OUTPUT"
  else
    printf '%s=%s\n' "$key" "$value"
  fi
}

emit_skip() {
  emit_output "SCAN_MODE" "skip"
  emit_output "REV_ARGS" ""
  emit_output "LOG_OPTS" ""
  emit_output "SKIP_REASON" "$1"
}

emit_range() {
  local rev_args="$1"
  local log_opts="$2"
  emit_output "SCAN_MODE" "range"
  emit_output "REV_ARGS" "$rev_args"
  emit_output "LOG_OPTS" "$log_opts"
  emit_output "SKIP_REASON" ""
}

is_zero_sha() {
  [[ "$1" =~ ^0+$ ]]
}

require_commit() {
  local sha="$1"
  local label="$2"
  if [ -z "$sha" ] || ! git cat-file -e "${sha}^{commit}" 2>/dev/null; then
    echo "ERROR: ${label} commit '${sha}' is not available locally" >&2
    exit 1
  fi
}

emit_capped_range() {
  local after="$1"
  local count
  count="$(git rev-list --count "$after")"
  if [ "$count" -le 50 ]; then
    emit_range "$after" "-m ${after}"
  else
    emit_range "-n 50 ${after}" "-m -n 50 ${after}"
  fi
}

case "$EVENT_NAME" in
  pull_request)
    if [ -z "$BASE_SHA" ] || [ -z "$HEAD_SHA" ]; then
      echo "ERROR: pull_request requires BASE_SHA and HEAD_SHA" >&2
      exit 1
    fi
    require_commit "$BASE_SHA" "BASE_SHA"
    require_commit "$HEAD_SHA" "HEAD_SHA"
    emit_range "${BASE_SHA}..${HEAD_SHA}" "-m ${BASE_SHA}..${HEAD_SHA}"
    ;;
  push)
    if [ -z "$AFTER" ] || [ -z "$REF" ] || [ -z "$BEFORE" ]; then
      echo "ERROR: push requires BEFORE, AFTER and REF" >&2
      exit 1
    fi

    # 2. Deleted ref
    if is_zero_sha "$AFTER"; then
      emit_skip "deleted ref"
      exit 0
    fi

    require_commit "$AFTER" "AFTER"
    default_ref="refs/heads/${DEFAULT_BRANCH}"

    if is_zero_sha "$BEFORE"; then
      # 3. Initial default-branch push (checked BEFORE ordinary new branch)
      if [ "$REF" = "$default_ref" ]; then
        emit_capped_range "$AFTER"
        exit 0
      fi

      # 4. Ordinary new branch
      if ! git cat-file -e "origin/${DEFAULT_BRANCH}^{commit}" 2>/dev/null; then
        echo "ERROR: origin/${DEFAULT_BRANCH} is not available locally; fetch the default branch first" >&2
        exit 1
      fi
      count="$(git rev-list --count "origin/${DEFAULT_BRANCH}..${AFTER}")"
      if [ "$count" -eq 0 ]; then
        emit_skip "new branch at default tip"
        exit 0
      fi
      emit_range "origin/${DEFAULT_BRANCH}..${AFTER}" "-m origin/${DEFAULT_BRANCH}..${AFTER}"
      exit 0
    fi

    # 5. Ordinary reachable nonzero BEFORE
    if git cat-file -e "${BEFORE}^{commit}" 2>/dev/null \
      && git merge-base --is-ancestor "$BEFORE" "$AFTER" 2>/dev/null; then
      count="$(git rev-list --count "${BEFORE}..${AFTER}")"
      if [ "$count" -eq 0 ]; then
        emit_skip "no new commits"
        exit 0
      fi
      emit_range "${BEFORE}..${AFTER}" "-m ${BEFORE}..${AFTER}"
      exit 0
    fi

    # 6. Force-push (unreachable BEFORE)
    echo "WARNING: force-push detected (BEFORE ${BEFORE} is not an ancestor of AFTER ${AFTER}); scanning up to 50 commits reachable from AFTER" >&2
    emit_capped_range "$AFTER"
    ;;
  *)
    echo "ERROR: unsupported EVENT_NAME '${EVENT_NAME}'" >&2
    exit 1
    ;;
esac
