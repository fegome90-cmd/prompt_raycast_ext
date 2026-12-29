import { beforeEach, describe, expect, it, vi } from "vitest";
import { improvePromptWithHybrid, ImprovePromptError } from "../improvePrompt";
import { DSPyBackendError } from "../dspyPromptImprover";
import * as ollamaChatModule from "../ollamaChat";

vi.mock("../ollamaChat", () => ({
  callOllamaChat: vi.fn(),
}));

const mockCallOllamaChat = ollamaChatModule.callOllamaChat as unknown as ReturnType<typeof vi.fn>;

describe("dspy hybrid config", () => {
  beforeEach(() => {
    mockCallOllamaChat.mockReset();
    vi.stubGlobal("fetch", vi.fn());
  });

  it.each([
    ["nlac", "nlac", null],
    ["legacy", "simple", 0.95],
  ] as const)(
    "preserves explicitly selected %s and its reported metadata without invented confidence",
    async (mode, strategy, confidence) => {
      const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
      fetchMock
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            status: "healthy",
            provider: "synthetic",
            model: "configured-only",
            dspy_configured: true,
          }),
        })
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({
            improved_prompt: "synthetic output",
            role: "r",
            directive: "d",
            framework: "f",
            guardrails: [],
            confidence,
            strategy,
            backend: strategy,
            strategy_meta: { mode },
          }),
        });
      const result = await improvePromptWithHybrid({
        rawInput: "synthetic input",
        preset: "default",
        options: { baseUrl: "http://localhost:11434", model: "synthetic", timeoutMs: 1000, mode },
        enableDSPyFallback: false,
      });
      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(JSON.parse(String(fetchMock.mock.calls[1][1].body)).mode).toBe(mode);
      expect(mockCallOllamaChat).not.toHaveBeenCalled();
      expect(result.confidence).toBe(confidence ?? undefined);
      expect(result._metadata?.reportedMode).toBe(mode);
      expect(result._metadata?.reportedStrategy).toBe(strategy);
      expect(result._metadata?.reportedBackend).toBe(strategy);
    },
  );

  it("propagates degradation flags, metrics warning and reported complexity metadata", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ status: "healthy", provider: "ollama", model: "x", dspy_configured: true }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          improved_prompt: "ok",
          role: "r",
          directive: "d",
          framework: "f",
          guardrails: [],
          metrics_warning: "quality metrics failed",
          degradation_flags: { metrics_failed: true, knn_disabled: true },
          strategy_meta: { mode: "legacy", strategy: "moderate", complexity: "complex" },
        }),
      });

    const result = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8001",
      },
      enableDSPyFallback: false,
    });

    expect(result._metadata?.degradationFlags).toEqual({ metrics_failed: true, knn_disabled: true });
    expect(result._metadata?.metricsWarning).toBe("quality metrics failed");
    expect(result._metadata?.reportedComplexity).toBe("complex");
  });

  it("uses dspyBaseUrl when provided", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ status: "healthy", provider: "ollama", model: "x", dspy_configured: true }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ improved_prompt: "ok", role: "r", directive: "d", framework: "f", guardrails: [] }),
      });

    const result = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8000",
      },
    });

    expect(result._metadata?.backend).toBe("dspy");
    expect(mockCallOllamaChat).not.toHaveBeenCalled();
  });

  it("falls back to Ollama when DSPy health check fails", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockResolvedValueOnce({ ok: false, status: 503, statusText: "down", json: async () => ({}) });

    mockCallOllamaChat.mockResolvedValueOnce(
      JSON.stringify({
        improved_prompt: "fallback",
        clarifying_questions: [],
        assumptions: [],
        confidence: 0.7,
      }),
    );

    const result = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8000",
      },
    });

    expect(result._metadata?.backend).toBe("ollama");
    expect(mockCallOllamaChat).toHaveBeenCalledTimes(1);
  });

  it("throws when DSPy health check fails and fallback disabled with structured cause", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockResolvedValueOnce({ ok: false, status: 503, statusText: "down", json: async () => ({}) });

    const error = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8000",
      },
      enableDSPyFallback: false,
    }).catch((e) => e);

    expect(error).toBeInstanceOf(ImprovePromptError);
    expect(error.cause).toBeInstanceOf(DSPyBackendError);
    expect(error.cause.kind).toBe("http");
    expect(error.cause.status).toBe(503);
    expect(error.cause.errorCode).toBeUndefined();
    expect(error.meta?.wrapper?.failureReason).toBe("dspy_health_check_failed");
    expect(error.message).not.toContain("backend not available");
    expect(mockCallOllamaChat).not.toHaveBeenCalled();
  });

  it("wraps health check transport errors with the matching backend error kind", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockRejectedValueOnce(new TypeError("fetch failed"));

    const error = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8001",
      },
      enableDSPyFallback: false,
    }).catch((e) => e);

    expect(error).toBeInstanceOf(ImprovePromptError);
    expect(error.cause).toBeInstanceOf(DSPyBackendError);
    expect(error.cause.kind).toBe("network");
    expect(error.meta?.wrapper?.failureReason).toBe("dspy_health_check_failed");
  });

  it("wraps request failures with dspy_request_failed and preserves status/errorCode", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ status: "healthy", provider: "synthetic", model: "x", dspy_configured: true }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 429,
        json: async () => ({ error_code: "llm_rate_limited" }),
      });

    const error = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8001",
      },
      enableDSPyFallback: false,
    }).catch((e) => e);

    expect(error).toBeInstanceOf(ImprovePromptError);
    expect(error.cause).toBeInstanceOf(DSPyBackendError);
    expect(error.cause.kind).toBe("http");
    expect(error.cause.status).toBe(429);
    expect(error.cause.errorCode).toBe("llm_rate_limited");
    expect(error.cause.detail).toBe("LLM provider rate limit exceeded. Please try again later.");
    expect(error.meta?.wrapper?.failureReason).toBe("dspy_request_failed");
    expect(error.message).not.toContain("backend not available");
  });

  it("reports dspy_not_ready when healthy server lacks the selected mode", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        status: "healthy",
        provider: "deepseek",
        model: "deepseek-flash",
        dspy_configured: false,
        legacy_available: false,
        nlac_available: true,
      }),
    });

    const error = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8001",
      },
      enableDSPyFallback: false,
    }).catch((e) => e);

    expect(error).toBeInstanceOf(ImprovePromptError);
    expect(error.cause).toBeInstanceOf(DSPyBackendError);
    expect(error.cause.kind).toBe("not_ready");
    expect(error.cause.status).toBeUndefined();
    expect(error.meta?.wrapper?.failureReason).toBe("dspy_not_ready");
    expect(error.message).not.toContain("Legacy Model Not Configured");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(mockCallOllamaChat).not.toHaveBeenCalled();
  });

  it.each([
    ["null", null],
    ["empty object", {}],
    ["wrong field types", { status: 123, dspy_configured: "yes" }],
  ])(
    "rejects malformed health payload (%s) with schema error without calling improvePrompt",
    async (_label, payload) => {
      const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
      fetchMock.mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => payload,
      });

      const error = await improvePromptWithHybrid({
        rawInput: "x",
        preset: "default",
        options: {
          baseUrl: "http://localhost:11434",
          model: "x",
          timeoutMs: 30000,
          dspyBaseUrl: "http://localhost:8001",
        },
        enableDSPyFallback: false,
      }).catch((e) => e);

      expect(error).toBeInstanceOf(ImprovePromptError);
      expect(error.cause).toBeInstanceOf(DSPyBackendError);
      expect((error.cause as DSPyBackendError).kind).toBe("schema");
      expect(error.meta?.wrapper?.failureReason).toBe("dspy_health_check_failed");
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(mockCallOllamaChat).not.toHaveBeenCalled();
    },
  );

  it("reports dspy_health_check_failed for degraded health without calling improvePrompt", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({
        status: "degraded",
        provider: "deepseek",
        model: "deepseek-flash",
        dspy_configured: false,
        nlac_available: true,
      }),
    });

    const error = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8001",
      },
      enableDSPyFallback: false,
    }).catch((e) => e);

    expect(error).toBeInstanceOf(ImprovePromptError);
    expect(error.message).toBe("Backend health is degraded.");
    expect(error.message).not.toContain("Legacy Model Not Configured");
    expect(error.cause).toBeInstanceOf(DSPyBackendError);
    expect(error.cause.kind).toBe("http");
    expect(error.cause.message).toBe("Backend health is degraded.");
    expect(error.meta?.wrapper?.failureReason).toBe("dspy_health_check_failed");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(mockCallOllamaChat).not.toHaveBeenCalled();
  });

  it("propagates mode=nlac to DSPy request body", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ status: "healthy", provider: "ollama", model: "x", dspy_configured: true }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          improved_prompt: "ok",
          role: "r",
          directive: "d",
          framework: "f",
          guardrails: [],
        }),
      });

    const result = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8000",
        mode: "nlac",
      },
    });

    expect(result._metadata?.backend).toBe("dspy");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const [, requestInit] = fetchMock.mock.calls[1] as [string, RequestInit];
    const payload = JSON.parse(String(requestInit.body));
    expect(payload.mode).toBe("nlac");
  });

  it("uses legacy as effective mode when options.mode is omitted", async () => {
    const fetchMock = globalThis.fetch as ReturnType<typeof vi.fn>;
    fetchMock
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ status: "healthy", provider: "ollama", model: "x", dspy_configured: true }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          improved_prompt: "ok",
          role: "r",
          directive: "d",
          framework: "f",
          guardrails: [],
        }),
      });

    const result = await improvePromptWithHybrid({
      rawInput: "x",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "x",
        timeoutMs: 30000,
        dspyBaseUrl: "http://localhost:8000",
      },
    });

    expect(result._metadata?.backend).toBe("dspy");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const [, requestInit] = fetchMock.mock.calls[1] as [string, RequestInit];
    const payload = JSON.parse(String(requestInit.body));
    expect(payload.mode).toBe("legacy");
  });
});
