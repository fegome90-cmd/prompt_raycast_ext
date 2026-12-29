import { describe, expect, it } from "vitest";
import { isBackendReady, type DSPyHealth } from "../dspyPromptImprover";
const cases = [
  { case: "legacy configured", status: "healthy", legacy: true, nlac: false, mode: "legacy", want: true },
  { case: "legacy unavailable", status: "healthy", legacy: false, nlac: true, mode: "legacy", want: false },
  { case: "NLaC independent", status: "healthy", legacy: false, nlac: true, mode: "nlac", want: true },
  { case: "NLaC explicitly unavailable", status: "healthy", legacy: true, nlac: false, mode: "nlac", want: false },
  { case: "old server NLaC ready", status: "healthy", legacy: true, mode: "nlac", want: true },
  { case: "old server absent LM", status: "healthy", legacy: false, mode: "nlac", want: false },
  { case: "default remains Legacy", status: "healthy", legacy: false, nlac: true, want: false },
  { case: "unhealthy", status: "degraded", legacy: true, nlac: true, mode: "nlac", want: false },
  { case: "malformed legacy readiness", status: "healthy", legacy: "true", nlac: true, mode: "legacy", want: false },
  { case: "malformed NLaC readiness", status: "healthy", legacy: true, nlac: "true", mode: "nlac", want: false },
  { case: "null NLaC readiness", status: "healthy", legacy: true, nlac: null, mode: "nlac", want: false },
];
describe("backend readiness", () => {
  for (const c of cases) {
    it(c.case, () => {
      const h: Record<string, unknown> = {
        status: c.status,
        provider: "synthetic",
        model: "synthetic",
        dspy_configured: c.legacy,
      };
      if ("nlac" in c) h.nlac_available = c.nlac;
      expect(isBackendReady(h as unknown as DSPyHealth, c.mode as "legacy" | "nlac" | undefined)).toBe(c.want);
    });
  }
});
