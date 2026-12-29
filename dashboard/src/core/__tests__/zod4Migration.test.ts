import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { z } from "zod";
import { DspyConfigSchema, OllamaConfigSchema, PresetsConfigSchema, validateConfig } from "../config/schema";
import { DSPyResponseSchema } from "../llm/dspyPromptImprover";
import { ImprovePromptError, improvePromptWithOllama } from "../llm/improvePrompt";
import { validateExtractedJson } from "../llm/jsonExtractor";
import { ollamaGenerateStructured, resetTransport, setTransport, TEST_HELPERS } from "../llm/ollamaStructured";
import type { OllamaTransport } from "../llm/ollamaRaw";

const mocks = vi.hoisted(() => ({
  callOllamaChat: vi.fn(),
}));

vi.mock("../llm/ollamaChat", () => ({
  callOllamaChat: mocks.callOllamaChat,
}));

const validOllamaConfig = () => ({
  baseUrl: "http://localhost:11434",
  model: "llama3:8b",
  fallbackModel: "qwen2.5:7b",
  timeoutMs: 30000,
  temperature: 0.7,
  healthCheckTimeoutMs: 2000,
});

const validPartialConfig = () => ({
  ollama: validOllamaConfig(),
  dspy: { baseUrl: "http://localhost:8001", timeoutMs: 30000, enabled: true },
  pipeline: { maxQuestions: 3, maxAssumptions: 5, enableAutoRepair: true },
  quality: { minConfidence: 0.7, bannedSnippets: ["x"], metaLineStarters: ["task:"] },
  features: {
    safeMode: false,
    patternsEnabled: true,
    personalityEnabled: true,
    evalEnabled: false,
    autoUpdateKnowledge: false,
  },
  presets: { default: "default", available: ["default"] },
  wizard: { mode: "auto", maxTurns: 2, adaptiveTurns: true },
  patterns: { maxScanChars: 1000, severityPolicy: "warn" },
  eval: {
    gates: {
      jsonValidPass1: 0.9,
      copyableRate: 0.9,
      reviewRateMax: 0.2,
      latencyP95Max: 60000,
      patternsDetectedMin: 0,
    },
    dataset: { path: "x", baseline: "y" },
  },
});

const validDspyResponse = () => ({
  improved_prompt: "Test improved prompt",
  role: "Senior Assistant",
  directive: "Help the user",
  framework: "chain-of-thought",
  guardrails: ["Be concise"],
});

const validImproverOutput = (overrides: Record<string, unknown> = {}) => ({
  improved_prompt: "Genera un resumen claro del texto proporcionado.",
  clarifying_questions: [],
  assumptions: [],
  confidence: 0.8,
  ...overrides,
});

describe("Zod 4 migration - config schema", () => {
  it("accepts a valid Ollama config", () => {
    expect(OllamaConfigSchema.safeParse(validOllamaConfig()).success).toBe(true);
  });

  it("reports invalid Ollama and DSPy URLs with their field path", () => {
    const ollamaResult = OllamaConfigSchema.safeParse({
      ...validOllamaConfig(),
      baseUrl: "not-a-url",
    });
    expect(ollamaResult.success).toBe(false);
    if (!ollamaResult.success) {
      expect(ollamaResult.error.issues[0]).toMatchObject({
        code: "invalid_format",
        path: ["baseUrl"],
      });
      expect(ollamaResult.error.issues[0].message).toContain("baseUrl must be a valid URL");
    }

    const dspyResult = DspyConfigSchema.safeParse({
      baseUrl: "not-a-url",
      timeoutMs: 30000,
      enabled: true,
    });
    expect(dspyResult.success).toBe(false);
    if (!dspyResult.success) {
      expect(dspyResult.error.issues[0]).toMatchObject({
        code: "invalid_format",
        path: ["baseUrl"],
      });
      expect(dspyResult.error.issues[0].message).toContain("dspy.baseUrl must be a valid URL");
    }
  });

  it("enforces both refinements with their configured paths", () => {
    const ollamaResult = OllamaConfigSchema.safeParse({
      ...validOllamaConfig(),
      model: "same-model",
      fallbackModel: "same-model",
    });
    expect(ollamaResult.success).toBe(false);
    if (!ollamaResult.success) {
      const refinement = ollamaResult.error.issues.find(
        (issue) => issue.message === "fallbackModel must be different from primary model",
      );
      expect(refinement?.path).toEqual(["fallbackModel"]);
    }

    const presetsResult = PresetsConfigSchema.safeParse({
      default: "coding",
      available: ["default", "specific"],
    });
    expect(presetsResult.success).toBe(false);
    if (!presetsResult.success) {
      const refinement = presetsResult.error.issues.find(
        (issue) => issue.message === "default preset must be in available list",
      );
      expect(refinement?.path).toEqual(["default"]);
    }
  });

  it("rejects unknown keys on strict schemas", () => {
    const result = OllamaConfigSchema.safeParse({
      ...validOllamaConfig(),
      unexpectedKey: true,
    });

    expect(result.success).toBe(false);
    if (!result.success) {
      const issue = result.error.issues[0];
      expect(issue.code).toBe("unrecognized_keys");
      if (issue.code === "unrecognized_keys") {
        expect(issue.keys).toEqual(["unexpectedKey"]);
      }
    }
  });

  it("throws configuration errors with the expected prefix and dotted paths", () => {
    const invalidConfig = {
      ...validPartialConfig(),
      ollama: {
        ...validOllamaConfig(),
        timeoutMs: 500,
      },
    };

    let caught: unknown;
    try {
      validateConfig(invalidConfig);
    } catch (error) {
      caught = error;
    }

    expect(caught).toBeInstanceOf(Error);
    const message = (caught as Error).message;
    expect(message.startsWith("Configuration validation failed:\n")).toBe(true);
    expect(message).toContain("ollama.timeoutMs: ");
    expect(message).toContain("at least 1s");
  });
});

describe("Zod 4 migration - jsonExtractor issues", () => {
  const testSchema = z.object({
    name: z.string(),
    value: z.number(),
    nested: z.object({ count: z.number().int() }).optional(),
  });

  it("returns a structured failure for an invalid type without throwing", () => {
    const result = validateExtractedJson('{"name":"test","value":"not a number"}', testSchema);

    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.startsWith("value: ")).toBe(true);
      expect(result.error).toContain("expected number");
    }
  });

  it("returns a structured failure for a missing required field without throwing", () => {
    const result = validateExtractedJson('{"name":"test"}', testSchema);

    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.startsWith("value: ")).toBe(true);
      expect(result.error).toContain("received undefined");
    }
  });

  it("uses dotted issue paths for nested failures", () => {
    const result = validateExtractedJson('{"name":"test","value":1,"nested":{"count":"x"}}', testSchema);

    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.startsWith("nested.count: ")).toBe(true);
      expect(result.error).toContain("expected number");
    }
  });
});

describe("Zod 4 migration - DSPyResponseSchema", () => {
  it("accepts boolean degradation_flags records", () => {
    const parsed = DSPyResponseSchema.parse({
      ...validDspyResponse(),
      degradation_flags: { latency_degraded: true, provider_degraded: false },
    });

    expect(parsed.degradation_flags).toEqual({
      latency_degraded: true,
      provider_degraded: false,
    });
  });

  it("rejects non-boolean degradation_flags values with the key path", () => {
    const stringFlag = DSPyResponseSchema.safeParse({
      ...validDspyResponse(),
      degradation_flags: { latency_degraded: "true" },
    });
    expect(stringFlag.success).toBe(false);
    if (!stringFlag.success) {
      expect(stringFlag.error.issues[0].path).toEqual(["degradation_flags", "latency_degraded"]);
    }

    const numberFlag = DSPyResponseSchema.safeParse({
      ...validDspyResponse(),
      degradation_flags: { latency_degraded: 1 },
    });
    expect(numberFlag.success).toBe(false);
  });

  it("preserves missing and null confidence as undefined", () => {
    const missing = DSPyResponseSchema.parse(validDspyResponse());
    expect(missing.confidence).toBeUndefined();

    const nulled = DSPyResponseSchema.parse({
      ...validDspyResponse(),
      confidence: null,
    });
    expect(nulled.confidence).toBeUndefined();
  });
});

describe("Zod 4 migration - ollamaStructured helpers", () => {
  afterEach(() => {
    resetTransport();
  });

  it("describes required, optional, bounded, and unbounded fields via getSchemaFields", () => {
    const schema = z.object({
      improved_prompt: z.string(),
      confidence: z.number().min(0).max(1).optional(),
      clarifying_questions: z.array(z.string()).max(3),
      assumptions: z.array(z.string()),
      scores: z.array(z.number()).max(2),
      note: z.string().optional(),
      enabled: z.boolean(),
    });

    const fields = JSON.parse(TEST_HELPERS.getSchemaFields(schema)) as Record<string, string>;

    expect(fields).toEqual({
      improved_prompt: "string (required)",
      confidence: "number (optional)",
      clarifying_questions: "array of string (max items: 3)",
      assumptions: "array of string (max items: unlimited)",
      scores: "array of number (max items: 2)",
      note: "string (optional)",
      enabled: "boolean (required)",
    });
    expect(fields.clarifying_questions).not.toContain("unlimited");
  });

  it("summarizes issue paths, numeric limits, and caps summaries at 3 issues", () => {
    const limited = z.object({
      confidence: z.number().min(0).max(1),
      nested: z.object({ age: z.number().int() }),
    });
    const limitedResult = limited.safeParse({
      confidence: 2,
      nested: { age: 1.5 },
    });
    expect(limitedResult.success).toBe(false);
    if (!limitedResult.success) {
      const summary = TEST_HELPERS.summarizeZodError(limitedResult.error);
      expect(summary).toContain("confidence: ");
      expect(summary).toContain("<=1");
      expect(summary).toContain("nested.age: ");
      expect(summary).toContain("int");
    }

    const many = z.object({
      a: z.string(),
      b: z.number(),
      c: z.boolean(),
      d: z.string(),
    });
    const manyResult = many.safeParse({ a: 1, b: "x", c: 1, d: 2 });
    expect(manyResult.success).toBe(false);
    if (!manyResult.success) {
      const summary = TEST_HELPERS.summarizeZodError(manyResult.error);
      expect(summary).toContain("a: ");
      expect(summary).toContain("b: ");
      expect(summary).toContain("c: ");
      expect(summary).not.toContain("d: ");
      expect(summary.split("; ")).toHaveLength(3);
    }

    const rootResult = z.number().safeParse("x");
    expect(rootResult.success).toBe(false);
    if (!rootResult.success) {
      expect(TEST_HELPERS.summarizeZodError(rootResult.error)).toMatch(/^root: /);
    }
  });

  it("includes schema descriptions and validation errors in repair prompts", async () => {
    const schema = z.object({
      improved_prompt: z.string(),
      confidence: z.number().min(0).max(1),
      clarifying_questions: z.array(z.string()).max(3),
      assumptions: z.array(z.string()),
    });
    const prompts: string[] = [];
    let callCount = 0;
    const transport: OllamaTransport = async (request) => {
      callCount++;
      prompts.push(request.prompt);
      const raw =
        callCount === 1
          ? JSON.stringify({
              improved_prompt: "Generate a summary.",
              confidence: "bad",
              clarifying_questions: [],
              assumptions: [],
            })
          : JSON.stringify({
              improved_prompt: "Generate a summary.",
              confidence: 0.8,
              clarifying_questions: [],
              assumptions: [],
            });
      return { raw, latencyMs: 5, model: request.model };
    };
    setTransport(transport);

    const result = await ollamaGenerateStructured({
      schema,
      prompt: "Write a prompt.",
      mode: "extract+repair",
      baseUrl: "http://localhost:11434",
      model: "test-model",
      timeoutMs: 30000,
    });

    expect(result.ok).toBe(true);
    expect(result.attempt).toBe(2);
    expect(result.usedRepair).toBe(true);
    expect(prompts).toHaveLength(2);

    const repairPrompt = prompts[1];
    expect(repairPrompt).toContain("VALIDATION ERROR:");
    expect(repairPrompt).toContain("confidence: Invalid input: expected number, received string");
    expect(repairPrompt).toContain("SCHEMA (MUST match exactly):");
    expect(repairPrompt).toContain('"clarifying_questions": "array of string (max items: 3)"');
    expect(repairPrompt).toContain('"assumptions": "array of string (max items: unlimited)"');
    expect(repairPrompt).toContain('"confidence": "number (required)"');
  });
});

describe("Zod 4 migration - improvePrompt schema", () => {
  beforeEach(() => {
    mocks.callOllamaChat.mockReset();
  });

  const runImprove = async (output: Record<string, unknown>) => {
    mocks.callOllamaChat.mockResolvedValue(JSON.stringify(output));
    return improvePromptWithOllama({
      rawInput: "texto de entrada",
      preset: "default",
      options: {
        baseUrl: "http://localhost:11434",
        model: "test-model",
        timeoutMs: 30000,
      },
    });
  };

  it("normalizes percentage values and numeric strings for confidence", async () => {
    const percentString = await runImprove(validImproverOutput({ confidence: "85%" }));
    expect(percentString.confidence).toBeCloseTo(0.85);

    const percentNumber = await runImprove(validImproverOutput({ confidence: 85 }));
    expect(percentNumber.confidence).toBeCloseTo(0.85);

    const decimalString = await runImprove(validImproverOutput({ confidence: "0.7" }));
    expect(decimalString.confidence).toBeCloseTo(0.7);

    const numericStringPercent = await runImprove(validImproverOutput({ confidence: "70" }));
    expect(numericStringPercent.confidence).toBeCloseTo(0.7);
  });

  it("rejects invalid confidence values with a schema validation failure", async () => {
    await expect(runImprove(validImproverOutput({ confidence: "high" }))).rejects.toMatchObject({
      name: "ImprovePromptError",
      message: "Failed to generate valid response: JSON structure invalid",
      meta: {
        wrapper: {
          failureReason: "schema_validation_failed",
        },
      },
    });
  });

  it("rejects unknown keys through the strict schema", async () => {
    const promise = runImprove(validImproverOutput({ extra_key: true }));

    await expect(promise).rejects.toBeInstanceOf(ImprovePromptError);
    await expect(promise).rejects.toMatchObject({
      meta: {
        wrapper: {
          failureReason: "schema_validation_failed",
        },
      },
    });
    expect(mocks.callOllamaChat).toHaveBeenCalledTimes(1);
  });

  it("enforces clarifying_questions and assumptions array bounds", async () => {
    const fourQuestions = ["Q1?", "Q2?", "Q3?", "Q4?"];
    const sixAssumptions = ["A1", "A2", "A3", "A4", "A5", "A6"];

    await expect(runImprove(validImproverOutput({ clarifying_questions: fourQuestions }))).rejects.toMatchObject({
      name: "ImprovePromptError",
      meta: { wrapper: { failureReason: "schema_validation_failed" } },
    });
    await expect(runImprove(validImproverOutput({ assumptions: sixAssumptions }))).rejects.toMatchObject({
      name: "ImprovePromptError",
      meta: { wrapper: { failureReason: "schema_validation_failed" } },
    });

    const atBounds = await runImprove(
      validImproverOutput({
        clarifying_questions: ["Q1", "Q2", "Q3"],
        assumptions: ["A1", "A2", "A3", "A4", "A5"],
      }),
    );
    expect(atBounds.clarifying_questions).toEqual(["Q1", "Q2", "Q3"]);
    expect(atBounds.assumptions).toEqual(["A1", "A2", "A3", "A4", "A5"]);
  });
});
