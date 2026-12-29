import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Clipboard } from "@raycast/api";
import { getInput } from "../core/input/getInput";
import { improvePromptWithHybrid } from "../core/llm/improvePrompt";
import { savePrompt } from "../core/promptStorage";
import { ToastHelper } from "../core/design/toast";
import { logTtvMeasurement } from "../core/metrics/ttvLogger";
import Command from "../promptify-selected";

vi.mock("react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react")>();
  return {
    ...actual,
    useState: vi.fn((initial) => [initial, vi.fn()]),
    useEffect: vi.fn((effect) => effect()),
  };
});
vi.mock("@raycast/api", () => ({
  Action: Object.assign(() => null, { CopyToClipboard: () => null, OpenInBrowser: () => null }),
  ActionPanel: () => null,
  Clipboard: { copy: vi.fn() },
  Detail: () => null,
  getPreferenceValues: () => ({ timeoutMs: "120000" }),
}));
vi.mock("../core/input/getInput", () => ({ getInput: vi.fn() }));
vi.mock("../core/llm/improvePrompt", () => ({ improvePromptWithHybrid: vi.fn() }));
vi.mock("../core/promptStorage", () => ({ savePrompt: vi.fn() }));
vi.mock("../core/errors/handlers", () => ({ handleBackendError: vi.fn(), NoInputDetail: () => null }));
vi.mock("../core/metrics/ttvLogger", () => ({ logTtvMeasurement: vi.fn().mockResolvedValue(undefined) }));
vi.mock("../core/config", () => ({
  loadConfig: () => ({
    config: {
      dspy: { baseUrl: "http://localhost:8001", enabled: true },
      ollama: { baseUrl: "http://localhost:11434", model: "synthetic" },
    },
  }),
}));
vi.mock("../core/design/toast", () => ({
  ToastHelper: { loading: vi.fn(), success: vi.fn(), error: vi.fn() },
}));

const selection = "synthetic selection, never send";
const saved = "  café 🧪\n```text\nsynthetic\n```\n  ";
const response = {
  improved_prompt: saved,
  confidence: 0,
  clarifying_questions: ["synthetic question"],
  assumptions: ["synthetic assumption"],
  _metadata: { backend: "dspy" },
};

describe("Promptify Selected local history (no real clipboard or backend)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getInput).mockResolvedValue({ source: "selection", text: selection });
    vi.mocked(improvePromptWithHybrid).mockResolvedValue(response as never);
    vi.mocked(savePrompt).mockResolvedValue(undefined);
    vi.mocked(logTtvMeasurement).mockResolvedValue(undefined);
    vi.spyOn(console, "log").mockImplementation(() => {});
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("copies and saves exactly the same successful result once with source and metadata", async () => {
    Command();
    await vi.waitFor(() => expect(ToastHelper.success).toHaveBeenCalledTimes(1));
    expect(improvePromptWithHybrid).toHaveBeenCalledTimes(1);
    expect(Clipboard.copy).toHaveBeenCalledTimes(1);
    expect(Clipboard.copy).toHaveBeenCalledWith(saved);
    expect(savePrompt).toHaveBeenCalledTimes(1);
    expect(savePrompt).toHaveBeenCalledWith({
      prompt: saved,
      meta: { confidence: 0, clarifyingQuestions: response.clarifying_questions, assumptions: response.assumptions },
      source: "dspy",
      inputLength: selection.length,
      preset: "structured",
    });
    expect(ToastHelper.success).toHaveBeenCalledWith("Prompt improved!", expect.stringContaining("Saved to history"));
    expect(JSON.stringify(vi.mocked(console.log).mock.calls)).not.toContain(selection);
  });

  it("reports a failed history save without repeating the model call or discarding copied output", async () => {
    vi.mocked(savePrompt).mockRejectedValueOnce(new Error("synthetic disk error"));
    Command();
    await vi.waitFor(() => expect(ToastHelper.success).toHaveBeenCalledTimes(1));
    expect(Clipboard.copy).toHaveBeenCalledWith(saved);
    expect(savePrompt).toHaveBeenCalledTimes(1);
    expect(improvePromptWithHybrid).toHaveBeenCalledTimes(1);
    expect(ToastHelper.success).toHaveBeenCalledWith(
      "Prompt improved!",
      expect.stringContaining("History save failed"),
    );
    expect(ToastHelper.error).not.toHaveBeenCalled();
  });

  it("never invokes backend when no input exists", async () => {
    vi.mocked(getInput).mockResolvedValue({ source: "none", text: "" });
    Command();
    await vi.waitFor(() => expect(getInput).toHaveBeenCalledTimes(1));
    await Promise.resolve();
    expect(improvePromptWithHybrid).not.toHaveBeenCalled();
    expect(Clipboard.copy).not.toHaveBeenCalled();
    expect(savePrompt).not.toHaveBeenCalled();
  });
  it("never stores or copies a failed generation", async () => {
    vi.mocked(improvePromptWithHybrid).mockRejectedValueOnce(new Error("synthetic backend failure"));
    Command();
    await vi.waitFor(() => expect(ToastHelper.error).toHaveBeenCalledTimes(1));
    expect(improvePromptWithHybrid).toHaveBeenCalledTimes(1);
    expect(Clipboard.copy).not.toHaveBeenCalled();
    expect(savePrompt).not.toHaveBeenCalled();
  });
});
