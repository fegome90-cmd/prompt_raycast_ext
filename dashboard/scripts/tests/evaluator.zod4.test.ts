import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../src/core/llm/improvePrompt", () => ({
  improvePromptWithHybrid: vi.fn(),
  improvePromptWithOllama: vi.fn(),
}));
vi.mock("../../src/core/llm/ollamaClient", () => ({
  ollamaHealthCheck: vi.fn(),
}));

type EvaluatorModule = typeof import("../eval/evaluator");

const validMetricsInput = (): Record<string, unknown> => ({
  timestamp: "2026-01-01T00:00:00.000Z",
  totalCases: 3,
  buckets: {
    good: { total: 1, jsonValidPass1: 1, copyableRate: 1, reviewRate: 0 },
    bad: { total: 1, jsonValidPass1: 0.5, copyableRate: 0.5, reviewRate: 0.5 },
    ambiguous: { total: 1, jsonValidPass1: 1, copyableRate: 1, reviewRate: 0 },
  },
  jsonValidPass1: 0.83,
  jsonValidPass2: 0.9,
  copyableRate: 0.83,
  reviewRate: 0.17,
  latencyP50: 120,
  latencyP95: 300,
  patternsDetected: 0,
  failureReasons: {
    invalidJson: 0,
    schemaMismatch: 0,
    emptyFinalPrompt: 0,
    unfilledPlaceholders: 0,
    chattyOutput: 0,
    bannedContent: 0,
    tooManyQuestions: 0,
    other: 0,
  },
  failures: [],
});

describe("Zod 4 migration - evaluator schemas", () => {
  let TestCaseSchema: EvaluatorModule["TestCaseSchema"];
  let MetricsSchema: EvaluatorModule["MetricsSchema"];

  beforeEach(async () => {
    vi.resetModules();
    const evaluator = await import("../eval/evaluator");
    TestCaseSchema = evaluator.TestCaseSchema;
    MetricsSchema = evaluator.MetricsSchema;
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("imports and exports schemas without executing CLI main side effects", async () => {
    const exitSpy = vi.spyOn(process, "exit").mockImplementation((() => undefined) as never);
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    vi.resetModules();

    const evaluator = await import("../eval/evaluator");

    expect(evaluator.TestCaseSchema).toBeDefined();
    expect(evaluator.MetricsSchema).toBeDefined();
    expect(exitSpy).not.toHaveBeenCalled();
    expect(errorSpy).not.toHaveBeenCalledWith(expect.stringContaining("Usage: npm run eval"));
  });

  it("prefaults omitted nested metrics objects with every nested default, including stabilityScore", () => {
    const metrics = MetricsSchema.parse(validMetricsInput());

    expect(metrics.extractionUsedRate).toBe(0);
    expect(metrics.extractionMethodBreakdown).toEqual({ fence: 0, tag: 0, scan: 0 });
    expect(metrics.repairTriggerRate).toBe(0);
    expect(metrics.repairSuccessRate).toBe(0);
    expect(metrics.repairJsonParseOkRate).toBe(0);
    expect(metrics.repairSchemaValidRate).toBe(0);
    expect(metrics.attempt2Rate).toBe(0);
    expect(metrics.ambiguity).toEqual({
      totalAmbiguousCases: 0,
      ambiguitySpread: 0,
      dominantSenseRate: 0,
      stabilityScore: 1,
    });
    expect(metrics.skillUsed).toBe("core");
  });

  it("prefaults nested defaults for partially provided nested objects", () => {
    const metrics = MetricsSchema.parse({
      ...validMetricsInput(),
      extractionMethodBreakdown: { fence: 2 },
      ambiguity: { totalAmbiguousCases: 4 },
    });

    expect(metrics.extractionMethodBreakdown).toEqual({ fence: 2, tag: 0, scan: 0 });
    expect(metrics.ambiguity).toEqual({
      totalAmbiguousCases: 4,
      ambiguitySpread: 0,
      dominantSenseRate: 0,
      stabilityScore: 1,
    });
  });

  it("preserves explicit nested and top-level metrics values", () => {
    const metrics = MetricsSchema.parse({
      ...validMetricsInput(),
      extractionMethodBreakdown: { fence: 1, tag: 2, scan: 3 },
      ambiguity: {
        totalAmbiguousCases: 2,
        ambiguitySpread: 0.5,
        dominantSenseRate: 0.75,
        stabilityScore: 0.25,
      },
      skillUsed: "custom-skill",
    });

    expect(metrics.extractionMethodBreakdown).toEqual({ fence: 1, tag: 2, scan: 3 });
    expect(metrics.ambiguity).toEqual({
      totalAmbiguousCases: 2,
      ambiguitySpread: 0.5,
      dominantSenseRate: 0.75,
      stabilityScore: 0.25,
    });
    expect(metrics.skillUsed).toBe("custom-skill");
  });

  it("populates nested TestCase defaults when asserts is provided as an empty object", () => {
    const testCase = TestCaseSchema.parse({
      id: "case-defaults",
      input: "Write a concise summary",
      asserts: {},
    });

    expect(testCase.tags).toEqual([]);
    expect(testCase.ambiguityHints).toEqual([]);
    expect(testCase.asserts).toEqual({
      minFinalPromptLength: 50,
      maxQuestions: 5,
      minConfidence: 0.5,
      mustNotContain: [],
      mustNotHavePlaceholders: true,
      mustNotBeChatty: true,
      shouldContain: [],
    });
    expect(testCase.asserts.appropriateLength).toBeUndefined();
  });

  it("preserves explicit TestCase values", () => {
    const testCase = TestCaseSchema.parse({
      id: "case-explicit",
      input: "Write a concise summary",
      tags: ["good"],
      ambiguityHints: ["hint"],
      asserts: {
        minFinalPromptLength: 10,
        maxQuestions: 2,
        minConfidence: 0.2,
        mustNotContain: ["bad"],
        mustNotHavePlaceholders: false,
        mustNotBeChatty: false,
        shouldContain: ["good"],
        appropriateLength: 500,
      },
    });

    expect(testCase.tags).toEqual(["good"]);
    expect(testCase.ambiguityHints).toEqual(["hint"]);
    expect(testCase.asserts).toEqual({
      minFinalPromptLength: 10,
      maxQuestions: 2,
      minConfidence: 0.2,
      mustNotContain: ["bad"],
      mustNotHavePlaceholders: false,
      mustNotBeChatty: false,
      shouldContain: ["good"],
      appropriateLength: 500,
    });
  });

  it("rejects non-safe integers at minFinalPromptLength", () => {
    const result = TestCaseSchema.safeParse({
      id: "case-unsafe-int",
      input: "Write a concise summary",
      asserts: {
        minFinalPromptLength: Number.MAX_SAFE_INTEGER + 1,
      },
    });

    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0]).toMatchObject({
        code: "too_big",
        path: ["asserts", "minFinalPromptLength"],
      });
      expect(result.error.issues[0].message).toContain("9007199254740991");
    }
  });
});
