import { beforeEach, describe, expect, it, vi } from "vitest";
import { homedir } from "node:os";
import { SessionManager } from "../../conversation/SessionManager";
import { continueWizard, improvePromptWithWizard } from "../improvePromptWithWizard";
import { ImprovePromptError } from "../improvePrompt";
import { DSPyBackendError } from "../dspyPromptImprover";
import { callOllamaChat } from "../ollamaChat";

vi.mock("../ollamaChat", () => ({ callOllamaChat: vi.fn() }));

const rawInput = "Create a synthetic postcard";
const options = {
  preset: "structured" as const,
  baseUrl: "http://ollama.invalid",
  model: "synthetic-unused",
  dspyBaseUrl: "http://backend.invalid",
  dspyTimeoutMs: 120000,
};
const completedPrompt = "A heading-free synthetic prompt.";
const sampleHealth = { status: "healthy", provider: "synthetic", model: "unused", dspy_configured: true };
const sampleOutput = {
  improved_prompt: completedPrompt,
  role: "fixture role",
  directive: "fixture directive",
  framework: "fixture framework",
  guardrails: [],
  confidence: 0,
};

let requests: Array<{ method: string; url: string; body?: unknown }>;
let healthStatus: number;
let postStatus: number;

function jsonResponse(status: number, data: unknown) {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
}
function postBodies() {
  return requests.filter(({ method }) => method === "POST").map(({ body }) => body);
}
function expectedBody(clarifications: string[] = []) {
  return {
    idea: rawInput,
    context: clarifications.length ? JSON.stringify({ clarifications }) : "",
    mode: "legacy",
  };
}
async function begin(maxWizardTurns = 2) {
  return improvePromptWithWizard({ rawInput, ...options, wizardMode: "always", maxWizardTurns });
}

describe("C: wizard preserves exact user clarifications and uses only explicit Legacy", () => {
  beforeEach(() => {
    expect(homedir()).toMatch(/raycast-wizard-c-[^/]+\/fixture-home$/);
    requests = [];
    healthStatus = 200;
    postStatus = 200;
    vi.mocked(callOllamaChat).mockReset();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        requests.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
        if (url === "http://backend.invalid/health" && method === "GET") {
          return jsonResponse(healthStatus, sampleHealth);
        }
        if (url === "http://backend.invalid/api/v1/improve-prompt" && method === "POST") {
          return jsonResponse(postStatus, sampleOutput);
        }
        throw new Error("Unexpected HTTP request (blocked by test)");
      }),
    );
  });

  it("wizard off sends exactly one Legacy POST, no context, and copies the exact completion candidate", async () => {
    const result = await improvePromptWithWizard({ rawInput, ...options, wizardMode: "off", maxWizardTurns: 2 });
    expect(result.isComplete).toBe(true);
    expect(postBodies()).toEqual([expectedBody()]);
    expect(requests.map(({ method }) => method)).toEqual(["GET", "POST"]);
    expect(SessionManager.extractFinalPrompt(result.session)).toBe(completedPrompt);
    expect(result.session.messages.at(-1)?.metadata?.confidence).toBe(0);
    expect(callOllamaChat).not.toHaveBeenCalled();
  });

  it("two answers are retained with exact Unicode and line breaks; intermediate questions never enter context", async () => {
    const first = await begin();
    expect(first.isComplete).toBe(false);
    expect(requests).toEqual([]);
    expect(SessionManager.extractFinalPrompt(first.session)).toBeNull();
    const a1 = "  Use red and azul.\nInclude a star 🌟.  ";
    const a2 = "Address it to fixture recipient.";
    const intermediate = await continueWizard(first.session.id, a1, options);
    expect(intermediate.isComplete).toBe(false);
    expect(requests).toEqual([]);
    const final = await continueWizard(first.session.id, a2, options);
    expect(final.isComplete).toBe(true);
    expect(final.prompt).toBe(completedPrompt);
    expect(postBodies()).toEqual([expectedBody([a1, a2])]);
    expect(final.session.messages.filter((m) => m.role === "user").map((m) => m.content)).toEqual([rawInput, a1, a2]);
    expect(callOllamaChat).not.toHaveBeenCalled();
  });

  it("skip before any answer generates immediately without an extra question or user turn", async () => {
    const first = await begin(3);
    const before = first.session.messages.length;
    const final = await continueWizard(first.session.id, "", options);
    expect(final.isComplete).toBe(true);
    expect(postBodies()).toEqual([expectedBody()]);
    expect(final.session.messages.length).toBe(before + 1);
    expect(final.session.wizard.config.currentTurn).toBe(0);
  });

  it("skip after a single answer uses that saved answer and does not append an empty turn", async () => {
    const first = await begin(3);
    const a1 = "Use synthetic stars.";
    const intermediate = await continueWizard(first.session.id, a1, options);
    const before = intermediate.session.messages.length;
    const final = await continueWizard(first.session.id, "  ", options);
    expect(final.isComplete).toBe(true);
    expect(postBodies()).toEqual([expectedBody([a1])]);
    expect(final.session.messages.length).toBe(before + 1);
    expect(final.session.wizard.config.currentTurn).toBe(1);
  });

  it("context exactly 5000 codepoints passes unchanged including Unicode", async () => {
    const first = await begin(1);
    const overhead = [...JSON.stringify({ clarifications: [""] })].length;
    const answer = "🌟".repeat(5000 - overhead);
    const final = await continueWizard(first.session.id, answer, options);
    expect(final.isComplete).toBe(true);
    expect([...JSON.stringify({ clarifications: [answer] })]).toHaveLength(5000);
    expect(postBodies()).toEqual([expectedBody([answer])]);
  });

  it("context 5001 codepoints is rejected before answer persistence or any HTTP", async () => {
    const first = await begin(1);
    const overhead = [...JSON.stringify({ clarifications: [""] })].length;
    const answer = "x".repeat(5001 - overhead);
    const before = first.session.messages.length;
    await expect(continueWizard(first.session.id, answer, options)).rejects.toThrow(/context limit/);
    expect(requests).toEqual([]);
    const current = await SessionManager.getSession(first.session.id);
    expect(current?.messages).toHaveLength(before);
    expect(current?.wizard.resolved).toBe(false);
  });

  it("unavailable health retains the saved last answer; explicit retry skips without duplicating it", async () => {
    const first = await begin(1);
    const answer = "Use synthetic details.";
    healthStatus = 503;
    const healthFailure = await continueWizard(first.session.id, answer, options).catch((e) => e);
    expect(healthFailure).toBeInstanceOf(ImprovePromptError);
    expect(healthFailure.message).toContain("503");
    expect(healthFailure.message).not.toMatch(/backend not available/);
    expect(healthFailure.cause).toBeInstanceOf(DSPyBackendError);
    expect(healthFailure.cause.kind).toBe("http");
    expect(healthFailure.cause.status).toBe(503);
    expect(healthFailure.meta?.wrapper?.failureReason).toBe("dspy_health_check_failed");
    expect(requests.map((r) => r.method)).toEqual(["GET"]);
    expect(callOllamaChat).not.toHaveBeenCalled();
    const failed = await SessionManager.getSession(first.session.id);
    expect(failed?.wizard.resolved).toBe(false);
    expect(failed?.wizard.config.currentTurn).toBe(1);
    expect(failed?.messages.filter((m) => m.role === "user").map((m) => m.content)).toEqual([rawInput, answer]);
    expect(SessionManager.extractFinalPrompt(failed!)).toBeNull();
    healthStatus = 200;
    const retry = await continueWizard(first.session.id, "", options);
    expect(retry.isComplete).toBe(true);
    expect(postBodies()).toEqual([expectedBody([answer])]);
    expect(retry.session.messages.filter((m) => m.role === "user").map((m) => m.content)).toEqual([rawInput, answer]);
    expect(callOllamaChat).not.toHaveBeenCalled();
  });

  it("a 504 after POST produces no fallback or automatic repeat and does not mark ready", async () => {
    const first = await begin(1);
    const answer = "Synthetic final answer.";
    postStatus = 504;
    const requestFailure = await continueWizard(first.session.id, answer, options).catch((e) => e);
    expect(requestFailure).toBeInstanceOf(ImprovePromptError);
    expect(requestFailure.message).toContain("504");
    expect(requestFailure.message).toContain("timed out");
    expect(requestFailure.message).not.toMatch(/backend not available/);
    expect(requestFailure.cause).toBeInstanceOf(DSPyBackendError);
    expect(requestFailure.cause.kind).toBe("http");
    expect(requestFailure.cause.status).toBe(504);
    expect(requestFailure.meta?.wrapper?.failureReason).toBe("dspy_request_failed");
    expect(requests.map((r) => r.method)).toEqual(["GET", "POST"]);
    expect(postBodies()).toEqual([expectedBody([answer])]);
    expect(callOllamaChat).not.toHaveBeenCalled();
    const failed = await SessionManager.getSession(first.session.id);
    expect(failed?.wizard.resolved).toBe(false);
    expect(SessionManager.extractFinalPrompt(failed!)).toBeNull();
  });

  it("completed session cannot silently submit another request", async () => {
    const first = await begin(1);
    await continueWizard(first.session.id, "", options);
    await expect(continueWizard(first.session.id, "", options)).rejects.toThrow(/already complete/);
    expect(postBodies()).toEqual([expectedBody()]);
  });
});
