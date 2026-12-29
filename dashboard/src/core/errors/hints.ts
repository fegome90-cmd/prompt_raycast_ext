/**
 * Error hint utilities for user-friendly error messages.
 */

import type { BackendErrorKind } from "../llm/dspyPromptImprover";

export type ErrorHintMode = "dspy" | "nlac";

export type BackendFailure = {
  kind: BackendErrorKind;
  status?: number;
  errorCode?: string;
  detail?: string;
};

const BACKEND_ERROR_KINDS = new Set<BackendErrorKind>(["http", "network", "timeout", "schema", "not_ready"]);

function isBackendFailureShape(value: unknown): value is {
  kind: BackendErrorKind;
  status?: unknown;
  errorCode?: unknown;
  detail?: unknown;
} {
  if (!value || typeof value !== "object") return false;
  const kind = (value as { kind?: unknown }).kind;
  return typeof kind === "string" && BACKEND_ERROR_KINDS.has(kind as BackendErrorKind);
}

/**
 * Walks an error's `.cause` chain (up to depth 4) and extracts structured
 * backend failure metadata when a DSPyBackendError is present.
 */
export function getBackendFailure(error: unknown): BackendFailure | null {
  let current: unknown = error;
  for (let depth = 0; depth <= 4 && current !== undefined && current !== null; depth += 1) {
    if (isBackendFailureShape(current)) {
      return {
        kind: current.kind,
        status: typeof current.status === "number" ? current.status : undefined,
        errorCode: typeof current.errorCode === "string" ? current.errorCode : undefined,
        detail: typeof current.detail === "string" ? current.detail : undefined,
      };
    }
    if (typeof current !== "object") break;
    current = (current as { cause?: unknown }).cause;
  }
  return null;
}

function connectionHint(mode?: ErrorHintMode): string {
  if (mode === "nlac") return "check the NLaC backend is running with 'make dev'";
  if (mode === "dspy") return "check the DSPy backend is running";
  return "check `ollama serve` is running";
}

function hintForErrorCode(errorCode: string | undefined): string | null {
  switch (errorCode) {
    case "rate_limit_exceeded":
    case "llm_rate_limited":
      return "too many requests - wait a moment and try again";
    case "llm_authentication_failed":
      return "check your API key configuration in environment variables";
    case "llm_insufficient_balance":
      return "check your provider account balance and billing settings";
    case "llm_unavailable":
      return "the LLM provider is temporarily unavailable - try again in a moment";
    case "llm_timeout":
      return "try increasing timeout (ms)";
    case "llm_upstream_error":
      return "the LLM provider returned an error - try again or check backend logs";
    case "llm_incomplete_response":
      return "the backend returned an unexpected response format - try again or check backend logs";
    default:
      return null;
  }
}

function hintForKind(failure: BackendFailure, mode?: ErrorHintMode): string | null {
  switch (failure.kind) {
    case "timeout":
      return "try increasing timeout (ms)";
    case "schema":
      return "the backend returned an unexpected response format - try again or check backend logs";
    case "not_ready":
      return mode === "nlac" ? "NLaC is unavailable on the backend" : "legacy model is not configured on the backend";
    case "network":
      return connectionHint(mode);
    case "http": {
      const status = failure.status;
      if (status === 401) return "check your API key configuration in environment variables";
      if (status === 402) return "check your provider account balance and billing settings";
      if (status === 429) return "too many requests - wait a moment and try again";
      if (status === 504 || status === 408) return "try increasing timeout (ms)";
      if (status === 503) return connectionHint(mode);
      if (status === 400 || status === 422) {
        return "the backend rejected the request - check your prompt and mode";
      }
      if (status !== undefined && status >= 500) {
        return "the backend returned an error - try again or check backend logs";
      }
      return null;
    }
  }
}

/**
 * Builds a user-friendly hint for common error scenarios.
 *
 * @param error - The error to analyze
 * @param mode - The execution mode (dspy, nlac, or undefined for ollama)
 * @returns A user-friendly hint string, or null if no specific hint applies
 */
export function buildErrorHint(error: unknown, mode?: ErrorHintMode): string | null {
  const failure = getBackendFailure(error);
  if (failure) {
    const codeHint = hintForErrorCode(failure.errorCode);
    if (codeHint) return codeHint;
    const kindHint = hintForKind(failure, mode);
    if (kindHint) return kindHint;
  }

  const message = error instanceof Error ? error.message : String(error);
  const lower = message.toLowerCase();

  if (lower.includes("timed out")) return "try increasing timeout (ms)";

  if (lower.includes("connect") || lower.includes("econnrefused") || lower.includes("not reachable")) {
    return connectionHint(mode);
  }

  if (lower.includes("model") && lower.includes("not found")) {
    return "Pull the model first: `ollama pull <model>`";
  }

  // Additional error types
  if (lower.includes("schema") || lower.includes("validation")) {
    return "the backend returned an unexpected response format - try again or check backend logs";
  }

  if (lower.includes("json") || lower.includes("parse")) {
    return "the response could not be parsed - try a different model or check backend logs";
  }

  if (lower.includes("401") || lower.includes("unauthorized") || lower.includes("api key")) {
    return "check your API key configuration in environment variables";
  }

  if (lower.includes("429") || lower.includes("rate limit")) {
    return "too many requests - wait a moment and try again";
  }

  return null;
}
