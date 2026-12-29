/**
 * DSPy Prompt Improver Client for Raycast Extension
 *
 * This client integrates with the Python DSPy backend to provide
 * enhanced prompt improvement capabilities following HemDov patterns.
 */

import { z } from "zod";
import { fetchWithTimeout } from "./fetchWrapper";

export interface DSPyPromptImproverRequest {
  idea: string;
  context?: string;
  mode?: "legacy" | "nlac";
}

export type BackendErrorKind = "http" | "network" | "timeout" | "schema" | "not_ready";

export class DSPyBackendError extends Error {
  readonly kind: BackendErrorKind;
  readonly status?: number;
  readonly errorCode?: string;
  readonly detail?: string;
  readonly cause?: unknown;

  constructor(
    message: string,
    kind: BackendErrorKind,
    status?: number,
    errorCode?: string,
    detail?: string,
    cause?: unknown,
  ) {
    super(message);
    this.name = "DSPyBackendError";
    this.kind = kind;
    this.status = status;
    this.errorCode = errorCode;
    this.detail = detail;
    this.cause = cause;
  }
}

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

export async function readSafeErrorBody(response: Response): Promise<Record<string, unknown>> {
  try {
    if (typeof response.json === "function") {
      const body = await response.json();
      if (body && typeof body === "object") {
        return body as Record<string, unknown>;
      }
    }
  } catch {
    // Malformed, missing, or non-JSON error bodies are treated as empty.
  }
  return {};
}

function deriveSafeError(body: Record<string, unknown>, status: number): { safeReason: string; errorCode?: string } {
  let errorCode: string | undefined;

  if (typeof body.error_code === "string" && Object.hasOwn(ERROR_CODE_MESSAGES, body.error_code)) {
    errorCode = body.error_code;
    return { safeReason: ERROR_CODE_MESSAGES[errorCode], errorCode };
  }

  if (status === 400 || status === 422) {
    const detail = body.detail;
    if (Array.isArray(detail)) {
      const fields: string[] = [];
      for (const item of detail) {
        if (!item || typeof item !== "object") continue;
        const loc = (item as { loc?: unknown }).loc;
        if (!Array.isArray(loc) || loc.length === 0) continue;
        const last = loc[loc.length - 1];
        if (typeof last === "string" && ALLOWED_VALIDATION_FIELDS.has(last) && !fields.includes(last)) {
          fields.push(last);
          if (fields.length >= 3) break;
        }
      }
      return {
        safeReason: fields.length > 0 ? `Invalid request field: ${fields.join(", ")}` : "Invalid request.",
      };
    }
    if (typeof detail === "string") {
      const match = detail.match(/^Validation error in '(?:body\.)?(idea|context|mode|profile)':/);
      return { safeReason: match ? `Invalid request field: ${match[1]}` : "Invalid request." };
    }
    return { safeReason: "Invalid request." };
  }

  if (status === 504) return { safeReason: "LLM provider request timed out. Please try again." };
  if (status === 503) return { safeReason: "Backend temporarily unavailable." };
  if (status === 429) return { safeReason: "Rate limit exceeded. Please try again later." };
  if (status >= 500) return { safeReason: "Backend internal error." };
  return { safeReason: "Request failed." };
}

async function createHttpBackendError(response: Response, logPrefix: string): Promise<DSPyBackendError> {
  const body = await readSafeErrorBody(response);
  const { safeReason, errorCode } = deriveSafeError(body, response.status);
  console.error(`${logPrefix} ❌ Backend error:`, {
    status: response.status,
    hasErrorCode: Boolean(errorCode),
    errorCode,
  });
  return new DSPyBackendError(
    `DSPy backend error: ${response.status} — ${safeReason}`,
    "http",
    response.status,
    errorCode,
    safeReason,
  );
}

function wrapTransportError(error: unknown): DSPyBackendError {
  if (error instanceof DSPyBackendError) return error;
  const message = error instanceof Error ? error.message : String(error);
  if (error instanceof Error && error.name === "AbortError") {
    return new DSPyBackendError(message, "timeout", undefined, undefined, undefined, error);
  }
  return new DSPyBackendError(message, "network", undefined, undefined, undefined, error);
}

/**
 * Zod schema for validating DSPy backend responses.
 * Prevents silent failures when backend returns malformed or unexpected data.
 */
export const DSPyResponseSchema = z.object({
  improved_prompt: z.string().min(1, "improved_prompt cannot be empty"),
  role: z.string(),
  directive: z.string(),
  framework: z.string(),
  guardrails: z.array(z.string()),
  reasoning: z.string().nullish(),
  // Missing or null confidence is unknown, not an estimated score.
  confidence: z
    .number()
    .min(0)
    .max(1)
    .nullish()
    .transform((val) => val ?? undefined),
  // Existing optional backend metadata; do not infer a provider or model.
  backend: z.string().nullish(),
  strategy: z.string().nullish(),
  metrics_warning: z.string().nullish(),
  degradation_flags: z.record(z.string(), z.boolean()).optional(),
  strategy_meta: z
    .object({
      mode: z.string().nullish(),
      strategy: z.string().nullish(),
      complexity: z.string().nullish(),
    })
    .nullish(),
});

// Derive TypeScript type from Zod schema for type safety
export type DSPyPromptImproverResponse = z.infer<typeof DSPyResponseSchema>;

export interface DSPyHealth {
  status: string;
  provider: string;
  model: string;
  dspy_configured: boolean;
  legacy_available?: boolean;
  nlac_available?: boolean;
  provider_auth_status?: "not_verified";
}

// Non-strict so extra fields (e.g. degradation_flags from ?simulate=degraded) pass cleanly.
export const DSPyHealthSchema = z.object({
  status: z.string().min(1),
  provider: z.string(),
  model: z.string(),
  dspy_configured: z.boolean(),
  legacy_available: z.boolean().optional(),
  nlac_available: z.boolean().optional(),
  provider_auth_status: z.literal("not_verified").optional(),
});

export function isBackendReady(health: DSPyHealth, mode?: "legacy" | "nlac"): boolean {
  const legacyReady =
    health.legacy_available === undefined ? health.dspy_configured === true : health.legacy_available === true;
  const nlacReady = health.nlac_available === undefined ? legacyReady : health.nlac_available === true;
  return health.status === "healthy" && (mode === "nlac" ? nlacReady : legacyReady);
}

export interface DSPyBackendConfig {
  baseUrl: string;
  timeoutMs: number;
}

/**
 * Client for DSPy Prompt Improver backend API
 */
export class DSPyPromptImproverClient {
  private config: DSPyBackendConfig;

  constructor(config: DSPyBackendConfig) {
    this.config = config;
  }

  /**
   * Improve a raw idea using DSPy backend
   */
  /**
   * ⚠️ RISK: Network operation with multiple failure modes
   *
   * This method makes HTTP calls to DSPy backend. Common failures:
   * - Network errors: ECONNREFUSED, timeout, DNS failure
   * - Backend errors: 5xx, rate limits, malformed JSON
   * - Edge cases: Empty responses, missing fields, schema changes
   *
   * Mitigations in place:
   * - fetchWithTimeout enforces timeout (prevents hangs)
   * - Response validation (checks response.ok)
   * - Comprehensive logging (request/response/latency)
   *
   * 🔴 DO NOT remove try/catch - errors must be caught and logged
   * 🔴 DO NOT remove console.log statements - critical for debugging
   * 🔴 DO NOT reduce timeout without checking defaults.ts:58-80 CRITICAL comment
   * 🔴 DO NOT change this to NOT use fetchWithTimeout wrapper
   */
  async improvePrompt(request: DSPyPromptImproverRequest): Promise<DSPyPromptImproverResponse> {
    const url = `${this.config.baseUrl}/api/v1/improve-prompt`;
    console.log(`[DSPy improvePrompt] 🌐 Calling POST ${url}`);

    // Contract: mode travels end-to-end; when omitted we keep legacy as safe default.
    const mode = request.mode ?? "legacy";

    console.log(`[DSPy improvePrompt] 📤 Request payload:`, {
      idea_length: request.idea.length,
      context_length: request.context?.length || 0,
      mode,
      timeoutMs: this.config.timeoutMs,
    });

    const startTime = Date.now();
    let response: Response;
    try {
      response = await fetchWithTimeout(url, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          idea: request.idea,
          context: request.context || "",
          mode,
        }),
        timeout: this.config.timeoutMs,
        operation: "DSPy improvePrompt (/api/v1/improve-prompt)",
      });
    } catch (error) {
      throw wrapTransportError(error);
    }
    const latencyMs = Date.now() - startTime;

    console.log(
      `[DSPy improvePrompt] 📥 Response: status=${response.status}, ok=${response.ok}, latency=${latencyMs}ms`,
    );

    if (!response.ok) {
      throw await createHttpBackendError(response, "[DSPy improvePrompt]");
    }

    let rawData: unknown;
    try {
      rawData = await response.json();
    } catch (error) {
      throw new DSPyBackendError(
        "Backend returned invalid response structure.",
        "schema",
        response.status,
        undefined,
        undefined,
        error,
      );
    }

    // Validate response structure with Zod to catch schema mismatches
    try {
      const validatedData = DSPyResponseSchema.parse(rawData);
      console.log(`[DSPy improvePrompt] ✅ Success - improved_prompt length: ${validatedData.improved_prompt.length}`);
      return validatedData;
    } catch (zodError) {
      console.error(
        `[DSPy improvePrompt] ❌ Schema validation failed:`,
        zodError instanceof z.ZodError
          ? zodError.issues.map(({ code, path }) => ({ code, path }))
          : "Unknown schema error",
      );
      throw new DSPyBackendError(
        `Backend returned invalid response structure. ${
          zodError instanceof z.ZodError ? zodError.issues.map((i) => i.message).join(", ") : ""
        }`,
        "schema",
        response.status,
        undefined,
        undefined,
        zodError,
      );
    }
  }

  /**
   * Check if DSPy backend is healthy
   */
  async healthCheck(): Promise<DSPyHealth> {
    const url = `${this.config.baseUrl}/health`;
    console.log(`[DSPy HealthCheck] 🌐 Attempting: ${url}`);
    console.log(`[DSPy HealthCheck] ⚙️ Config:`, this.config);

    let response: Response;
    try {
      response = await fetchWithTimeout(url, {
        method: "GET",
        timeout: 30000, // Increased to 30s for slow Anthropic responses
        operation: "DSPy health check (/health)",
      });
    } catch (error) {
      throw wrapTransportError(error);
    }

    console.log(`[DSPy HealthCheck] 📥 Response status: ${response.status}, ok: ${response.ok}`);

    if (!response.ok) {
      throw await createHttpBackendError(response, "[DSPy HealthCheck]");
    }

    let raw: unknown;
    try {
      raw = await response.json();
    } catch (error) {
      throw new DSPyBackendError(
        "Backend returned invalid response structure.",
        "schema",
        response.status,
        undefined,
        undefined,
        error,
      );
    }

    const parsed = DSPyHealthSchema.safeParse(raw);
    if (!parsed.success) {
      throw new DSPyBackendError(
        "Backend returned invalid response structure.",
        "schema",
        response.status,
        undefined,
        undefined,
        parsed.error,
      );
    }

    const data = parsed.data;
    console.log(`[DSPy HealthCheck] ✅ Success:`, {
      status: data.status,
      provider: data.provider,
      model: data.model,
    });
    return data;
  }

  /**
   * Get backend information
   */
  async getBackendInfo(): Promise<{
    message: string;
    version: string;
    endpoints: Record<string, string>;
  }> {
    const response = await fetchWithTimeout(`${this.config.baseUrl}/`, {
      method: "GET",
      timeout: 5000,
      operation: "DSPy getBackendInfo (/)",
    });

    if (!response.ok) {
      throw new Error(`Failed to get backend info: ${response.status}`);
    }

    return await response.json();
  }
}

/**
 * Factory to create DSPy client with default configuration
 */
export function createDSPyClient(overrideConfig?: Partial<DSPyBackendConfig>): DSPyPromptImproverClient {
  const defaultConfig: DSPyBackendConfig = {
    baseUrl: "http://localhost:8001",
    // ⚡ INVARIANT: Default timeout MUST match frontend preference (120s)
    // See: dashboard/src/core/config/defaults.ts:58-80 for three-layer sync invariant
    // If caller doesn't specify timeoutMs, use 120s to prevent AbortError
    timeoutMs: 120000,
  };

  const config = { ...defaultConfig, ...overrideConfig };
  return new DSPyPromptImproverClient(config);
}

/**
 * Integration function that can be used in existing improvePrompt.ts
 */
export async function improvePromptWithDSPy(
  rawInput: string,
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  _preset: string = "default",
  context?: string,
): Promise<DSPyPromptImproverResponse> {
  try {
    const client = createDSPyClient();

    // Check if backend is healthy
    await client.healthCheck();

    // Call DSPy backend
    const result = await client.improvePrompt({
      idea: rawInput,
      context: context || "",
    });

    return result;
  } catch (error) {
    console.error("DSPy prompt improvement failed:", error);
    throw error;
  }
}
