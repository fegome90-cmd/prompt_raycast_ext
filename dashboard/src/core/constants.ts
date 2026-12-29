// dashboard/src/core/constants.ts
/**
 * Shared constants for Raycast extension
 */

// Loading stage type for progressive status updates
export type LoadingStage = "idle" | "validating" | "connecting" | "analyzing" | "improving" | "success" | "error";

// Stage messages for user-facing status display
export const STAGE_MESSAGES: Record<LoadingStage, string> = {
  idle: "",
  validating: "Validating input...",
  connecting: "Connecting to backend...",
  analyzing: "Analyzing prompt structure...",
  improving: "Improving prompt...",
  success: "Complete!",
  error: "Failed",
} as const;

// Engine display names (used in metadata across commands)
export function resolveQuickExecutionMode(mode?: "legacy" | "nlac" | "ollama"): "legacy" | "nlac" | "ollama" {
  return mode ?? "nlac";
}

export const QUICK_MODE_LABELS = {
  nlac: "NLaC (local structure, no model)",
  legacy: "DSPy Legacy (configured model)",
  ollama: "Ollama (local model)",
} as const;

export const ENGINE_NAMES = {
  dspy: "Backend (mode not reported)",
  ollama: "Ollama",
} as const;
