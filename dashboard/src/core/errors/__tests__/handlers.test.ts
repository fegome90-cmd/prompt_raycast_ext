// dashboard/src/core/errors/__tests__/handlers.test.ts
import { describe, it, expect } from "vitest";
import { handleBackendError, NoInputDetail } from "../handlers";
import { getBackendFailure } from "../hints";
import { DSPyBackendError } from "../../llm/dspyPromptImprover";
import { ImprovePromptError } from "../../llm/improvePrompt";

/**
 * Tests for handleBackendError React component.
 * Since this function returns JSX, we verify it doesn't throw and returns defined values.
 * Detailed error classification logic is tested in buildErrorHint tests.
 */
describe("handleBackendError", () => {
  describe("AbortError (timeout)", () => {
    it("handles AbortError without throwing", () => {
      const error = new Error("Request aborted");
      error.name = "AbortError";
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });
  });

  describe("Connection errors", () => {
    it("handles ECONNREFUSED without throwing", () => {
      const error = new TypeError("fetch failed: ECONNREFUSED ::1:8000");
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });

    it("handles 'fetch failed' errors without throwing", () => {
      const error = new TypeError("fetch failed");
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });

    it("handles TypeError with fetch in message without throwing", () => {
      const error = new TypeError("network fetch error occurred");
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });
  });

  describe("Network errors", () => {
    it("handles ENOTFOUND without throwing", () => {
      const error = new Error("getaddrinfo ENOTFOUND localhost");
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });

    it("handles ERR_CONNECTION without throwing", () => {
      const error = new Error("ERR_CONNECTION_REFUSED");
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });
  });

  describe("HTTP errors", () => {
    it("handles 504 Gateway Timeout without throwing", () => {
      const error = new Error("DSPy backend error: 504");
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });

    it("handles 400 Bad Request without throwing", () => {
      const error = new Error("DSPy backend error: 400 - Invalid prompt");
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });
  });

  describe("Unknown errors", () => {
    it("handles unknown Error types without throwing", () => {
      const error = new Error("Something unexpected");
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });

    it("handles non-Error objects without throwing", () => {
      expect(() => handleBackendError("string error")).not.toThrow();
      const result = handleBackendError("string error");
      expect(result).toBeDefined();
    });

    it("handles errors with cause property without throwing", () => {
      const error = new Error("Main error");
      (error as { cause: unknown }).cause = "Root cause details";
      expect(() => handleBackendError(error)).not.toThrow();
      const result = handleBackendError(error);
      expect(result).toBeDefined();
    });

    it("unwraps Error.message when rendering fallback cause", () => {
      const error = new Error("Main error", { cause: new Error("Root cause details") });
      const result = handleBackendError(error) as { props: { markdown: string } };
      expect(result.props.markdown).toContain("Root cause details");
      expect(result.props.markdown).not.toContain("[object Object]");
    });
  });

  describe("Structured backend errors", () => {
    it("renders Legacy Model Not Configured separately from Backend Not Running", () => {
      const notReady = new ImprovePromptError(
        "Legacy model not configured on the backend.",
        new DSPyBackendError("Legacy model not configured on the backend.", "not_ready"),
      );
      const notReadyDetail = handleBackendError(notReady) as { props: { markdown: string } };
      expect(notReadyDetail.props.markdown).toContain("Legacy Model Not Configured");
      expect(notReadyDetail.props.markdown).not.toContain("Backend Not Running");

      const offline = new ImprovePromptError("fetch failed", new DSPyBackendError("fetch failed", "network"));
      const offlineDetail = handleBackendError(offline) as { props: { markdown: string } };
      expect(offlineDetail.props.markdown).toContain("Backend Not Running");
      expect(offlineDetail.props.markdown).not.toContain("Legacy Model Not Configured");
    });

    it("uses the updated timeout hint in timeout cards", () => {
      const abortError = new Error("Request aborted");
      abortError.name = "AbortError";
      const abortDetail = handleBackendError(abortError) as { props: { markdown: string } };
      expect(abortDetail.props.markdown).toContain("Try NLaC mode for local structural output");
      expect(abortDetail.props.markdown).not.toContain('Use mode:"legacy"');

      const timeoutDetail = handleBackendError(
        new DSPyBackendError("DSPy backend error: 504 — timed out", "http", 504, "llm_timeout"),
      ) as { props: { markdown: string } };
      expect(timeoutDetail.props.markdown).toContain("Backend Timeout");
      expect(timeoutDetail.props.markdown).toContain(
        "Try NLaC mode for local structural output, shorten the prompt, or raise timeout",
      );
      expect(timeoutDetail.props.markdown).not.toContain('Use mode:"legacy"');
    });

    it("extracts exact status, errorCode and kind from nested causes", () => {
      const backendError = new DSPyBackendError(
        "DSPy backend error: 502 — LLM provider authentication failed.",
        "http",
        502,
        "llm_authentication_failed",
        "LLM provider authentication failed.",
      );
      const wrapped = new ImprovePromptError("DSPy backend error: 502", backendError);
      expect(getBackendFailure(wrapped)).toEqual({
        kind: "http",
        status: 502,
        errorCode: "llm_authentication_failed",
        detail: "LLM provider authentication failed.",
      });
    });
  });
});

describe("NoInputDetail", () => {
  it("renders without throwing", () => {
    expect(() => NoInputDetail()).not.toThrow();
  });

  it("returns a valid React element", () => {
    const result = NoInputDetail();
    expect(result).toBeDefined();
    expect(result.type).toBeDefined();
  });

  it("contains expected markdown content", () => {
    const result = NoInputDetail();
    // Check props contain guidance text
    expect(result.props.markdown).toContain("No Input Found");
  });
});
