import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Clipboard, getSelectedText } from "@raycast/api";
import { getInput } from "../core/input/getInput";
import { DSPyPromptImproverClient } from "../core/llm/dspyPromptImprover";

vi.mock("@raycast/api", () => ({ getSelectedText: vi.fn(), Clipboard: { readText: vi.fn() } }));
const marker = "SYNTHETIC_PRIVATE_SENTINEL_DO_NOT_LOG";
const client = () => new DSPyPromptImproverClient({ baseUrl: "http://localhost:8001", timeoutMs: 1000 });

function errorText(error: unknown): string {
  const parts: string[] = [];
  let current: unknown = error;
  for (let depth = 0; depth <= 4 && current !== undefined && current !== null; depth += 1) {
    if (current instanceof Error) {
      parts.push(current.message);
      const detail = (current as { detail?: unknown }).detail;
      if (typeof detail === "string") parts.push(detail);
      const errorCode = (current as { errorCode?: unknown }).errorCode;
      if (typeof errorCode === "string") parts.push(errorCode);
    } else {
      parts.push(String(current));
    }
    if (typeof current !== "object") break;
    current = (current as { cause?: unknown }).cause;
  }
  return parts.join("\n");
}

describe("Prompt previews never logged", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(console, "log").mockImplementation(() => {});
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function logs() {
    return JSON.stringify([
      ...vi.mocked(console.log).mock.calls,
      ...vi.mocked(console.warn).mock.calls,
      ...vi.mocked(console.error).mock.calls,
    ]);
  }

  it("preserves selected and clipboard input but logs lengths only", async () => {
    vi.mocked(getSelectedText).mockResolvedValueOnce(marker).mockResolvedValueOnce("");
    vi.mocked(Clipboard.readText).mockResolvedValue(marker);
    expect(await getInput()).toEqual({ source: "selection", text: marker });
    expect(await getInput()).toEqual({ source: "clipboard", text: marker });
    expect(logs()).not.toContain(marker);
  });

  it("does not leak non-JSON 422 text or statusText in errors or logs", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce({
        ok: false,
        status: 422,
        statusText: marker,
        text: async () => marker,
      }),
    );
    const error = await client()
      .improvePrompt({ idea: marker })
      .catch((e) => e);
    expect(error).toBeInstanceOf(Error);
    expect(error.message).toContain("422");
    expect(error.message).not.toContain(marker);
    expect(errorText(error)).not.toContain(marker);
    expect(logs()).not.toContain(marker);
  });

  it("does not leak Pydantic loc/msg/input/ctx values from a JSON 422 array", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce({
        ok: false,
        status: 422,
        statusText: marker,
        json: async () => ({
          detail: [
            {
              loc: ["body", "idea", marker],
              msg: `Invalid value: ${marker}`,
              input: marker,
              ctx: { value: marker },
            },
          ],
        }),
      }),
    );
    const error = await client()
      .improvePrompt({ idea: marker })
      .catch((e) => e);
    expect(error).toBeInstanceOf(Error);
    expect(error.message).toContain("422");
    expect(error.message).toContain("Invalid request.");
    expect(errorText(error)).not.toContain(marker);
    expect(logs()).not.toContain(marker);
  });

  it("does not leak the backend flattened 400 detail string", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce({
        ok: false,
        status: 400,
        statusText: marker,
        json: async () => ({ detail: "Validation error in 'body.idea': " + marker }),
      }),
    );
    const error = await client()
      .improvePrompt({ idea: marker })
      .catch((e) => e);
    expect(error).toBeInstanceOf(Error);
    expect(error.message).toContain("400");
    expect(error.message).toContain("Invalid request field: idea");
    expect(errorText(error)).not.toContain(marker);
    expect(logs()).not.toContain(marker);
  });

  it("does not leak a JSON 500 detail body", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce({
        ok: false,
        status: 500,
        statusText: marker,
        json: async () => ({ detail: marker }),
      }),
    );
    const error = await client()
      .improvePrompt({ idea: marker })
      .catch((e) => e);
    expect(error).toBeInstanceOf(Error);
    expect(error.message).toContain("500");
    expect(error.message).toContain("Backend internal error.");
    expect(errorText(error)).not.toContain(marker);
    expect(logs()).not.toContain(marker);
  });
});
