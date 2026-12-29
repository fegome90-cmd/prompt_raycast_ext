import { afterEach, describe, expect, it, vi } from "vitest";
import { createDSPyClient } from "../dspyPromptImprover";

describe("DSPy pipeline", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("uses configured DSPy baseUrl when provided", async () => {
    const fetchMock = vi
      .fn<Parameters<typeof fetch>, ReturnType<typeof fetch>>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            status: "healthy",
            provider: "deepseek",
            model: "deepseek-flash",
            dspy_configured: true,
          }),
          {
            status: 200,
            headers: { "Content-Type": "application/json" },
          },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            improved_prompt: "ok",
            role: "r",
            directive: "d",
            framework: "chain-of-thought",
            guardrails: ["Be concise"],
          }),
          {
            status: 200,
            headers: { "Content-Type": "application/json" },
          },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const client = createDSPyClient({
      baseUrl: "http://localhost:9123",
      timeoutMs: 1000,
    });

    await client.healthCheck();
    const result = await client.improvePrompt({
      idea: "idea",
      context: "ctx",
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(String(fetchMock.mock.calls[0]?.[0])).toBe("http://localhost:9123/health");
    expect(String(fetchMock.mock.calls[1]?.[0])).toBe("http://localhost:9123/api/v1/improve-prompt");
    expect(result.improved_prompt).toBe("ok");
  });
});
