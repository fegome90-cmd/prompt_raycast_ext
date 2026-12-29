import { describe, expect, it } from "vitest";
import { resolveQuickExecutionMode, QUICK_MODE_LABELS } from "../constants";

describe("Quick execution mode preference", () => {
  it("uses the documented no-model structural mode when no preference is supplied", () => {
    expect(resolveQuickExecutionMode(undefined)).toBe("nlac");
    expect(QUICK_MODE_LABELS.nlac).toContain("no model");
  });
  it("does not redirect an explicit mode (including paid model Legacy)", () => {
    for (const mode of ["legacy", "nlac", "ollama"] as const) expect(resolveQuickExecutionMode(mode)).toBe(mode);
  });
});
