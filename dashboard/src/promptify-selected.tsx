// dashboard/src/promptify-selected.tsx
import { Action, ActionPanel, Clipboard, Detail, getPreferenceValues } from "@raycast/api";
import { useState, useEffect } from "react";
import { getInput } from "./core/input/getInput";
import { improvePromptWithHybrid } from "./core/llm/improvePrompt";
import { handleBackendError, NoInputDetail } from "./core/errors/handlers";
import { logTtvMeasurement } from "./core/metrics/ttvLogger";
import { loadConfig } from "./core/config";
import { ToastHelper } from "./core/design/toast";
import { savePrompt } from "./core/promptStorage";
import { LoadingStage, STAGE_MESSAGES } from "./core/constants";

const LOG_PREFIX = "[PromptifySelected]";

function activeDegradationFlags(
  flags: Record<string, boolean> | undefined,
  reportedComplexity: string | undefined,
): string[] {
  if (!flags) return [];
  const active: string[] = [];
  if (flags.metrics_failed === true) active.push("metrics_failed");
  if (flags.knn_disabled === true) active.push("knn_disabled");
  if (flags.persistence_failed === true) active.push("persistence_failed");
  if (flags.complex_strategy_disabled === true && reportedComplexity === "complex") {
    active.push("complex_strategy_disabled");
  }
  return active;
}

type Preferences = {
  dspyBaseUrl?: string;
  dspyEnabled?: boolean;
  timeoutMs?: string;
};

export default function Command() {
  const [isLoading, setIsLoading] = useState(true);
  const [loadingStage, setLoadingStage] = useState<LoadingStage>("idle");
  const [result, setResult] = useState<{
    prompt: string;
    source: "selection" | "clipboard";
    ttv_ms: number;
    degradationFlags?: Record<string, boolean>;
    metricsWarning?: string;
    reportedComplexity?: string;
  } | null>(null);
  const [error, setError] = useState<React.ReactNode>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    (async () => {
      // Let synchronous effect cleanup/replay settle before reading user input.
      await Promise.resolve();
      if (signal.aborted) return;
      const t0 = Date.now();
      console.log(`${LOG_PREFIX} 🚀 Starting prompt improvement...`);

      try {
        // Stage 1: Validation
        setLoadingStage("validating");
        console.log(`${LOG_PREFIX} 📥 Getting input...`);
        const input = await getInput(signal);
        if (signal.aborted) return;

        if (input.source === "none") {
          console.log(`${LOG_PREFIX} ❌ No input detected`);
          setError(<NoInputDetail />);
          setIsLoading(false);
          setLoadingStage("idle");
          return;
        }

        console.log(`${LOG_PREFIX} ✅ Input received: ${input.source} (${input.text.length} chars)`);

        setIsLoading(true);

        // Stage 2: Connection
        setLoadingStage("connecting");
        await ToastHelper.loading("Improving prompt...");
        if (signal.aborted) return;

        // Load config
        console.log(`${LOG_PREFIX} ⚙️ Loading configuration...`);
        const configState = loadConfig();
        const config = configState.config;
        console.log(
          `${LOG_PREFIX} ⚙️ Config loaded - DSPy baseUrl: ${config.dspy.baseUrl}, enabled: ${config.dspy.enabled}`,
        );

        // Get preferences
        const preferences = getPreferenceValues<Preferences>();
        const dspyBaseUrl = preferences.dspyBaseUrl?.trim() || config.dspy.baseUrl;
        const dspyEnabled = preferences.dspyEnabled ?? config.dspy.enabled;
        const timeoutMs = Number.parseInt(preferences.timeoutMs || "120000", 10);

        console.log(
          `${LOG_PREFIX} 🔧 Final config: dspyBaseUrl=${dspyBaseUrl}, dspyEnabled=${dspyEnabled}, timeoutMs=${timeoutMs}`,
        );

        // Call backend
        if (!dspyEnabled) {
          console.error(`${LOG_PREFIX} ❌ DSPy backend is disabled in preferences`);
          throw new Error("DSPy backend is disabled in preferences");
        }

        // Stage 3: Analysis
        setLoadingStage("analyzing");
        console.log(`${LOG_PREFIX} 🌐 Calling backend: ${dspyBaseUrl}/api/v1/improve-prompt`);

        // Stage 4: Improvement
        setLoadingStage("improving");
        const response = await improvePromptWithHybrid({
          rawInput: input.text,
          preset: "structured",
          options: {
            baseUrl: config.ollama.baseUrl,
            model: config.ollama.model,
            timeoutMs,
            dspyBaseUrl,
            dspyTimeoutMs: timeoutMs,
            mode: "legacy",
          },
          enableDSPyFallback: false, // Require DSPy backend
        });

        if (signal.aborted) return;
        const t_copy = Date.now();
        const ttv_ms = t_copy - t0;

        console.log(`${LOG_PREFIX} ✅ Backend response received in ${ttv_ms}ms`);
        console.log(`${LOG_PREFIX} 📊 Output length: ${response.improved_prompt.length} chars`);

        // Copy to clipboard
        await Clipboard.copy(response.improved_prompt);
        if (signal.aborted) return;
        console.log(`${LOG_PREFIX} 📋 Copied to clipboard`);
        const historySaved = await savePrompt({
          prompt: response.improved_prompt,
          meta: {
            confidence: response.confidence,
            clarifyingQuestions: response.clarifying_questions,
            assumptions: response.assumptions,
          },
          source: "dspy",
          inputLength: input.text.length,
          preset: "structured",
        }).then(
          () => true,
          () => false,
        );

        if (signal.aborted) return;
        // Log TTV (fire-and-forget, but log failures)
        logTtvMeasurement({
          t0,
          t_copy,
          ttv_ms,
          source: input.source,
          output_length: response.improved_prompt.length,
          error: null,
        }).catch((error) => {
          // Log with context - don't silently fail
          console.warn(`${LOG_PREFIX} ⚠️ Failed to log TTV measurement:`, error);
        });

        // Stage 5: Success
        setLoadingStage("success");
        setResult({
          prompt: response.improved_prompt,
          source: input.source,
          ttv_ms,
          degradationFlags: response._metadata?.degradationFlags,
          metricsWarning: response._metadata?.metricsWarning,
          reportedComplexity: response._metadata?.reportedComplexity,
        });

        console.log(`${LOG_PREFIX} 🎉 Success! TTV: ${ttv_ms}ms, Source: ${input.source}`);
        await ToastHelper.success(
          "Prompt improved!",
          `TTV: ${ttv_ms}ms • ${input.source} • ${historySaved ? "Saved to history" : "History save failed"}`,
        );
      } catch (e) {
        if (signal.aborted) return;
        setLoadingStage("error");
        const errorDetail = handleBackendError(e);
        console.error(`${LOG_PREFIX} ❌ Error:`, e);
        setError(errorDetail);
        await ToastHelper.error("Failed to improve prompt", e instanceof Error ? e.message : String(e));
      } finally {
        if (!signal.aborted) setIsLoading(false);
      }
    })();
    return () => controller.abort();
  }, []);

  if (error) {
    return error as React.ReactElement;
  }

  if (result) {
    return (
      <Detail
        markdown={result.prompt}
        actions={
          <ActionPanel>
            <Action.CopyToClipboard
              title="Copy Prompt"
              content={result.prompt}
              shortcut={{ modifiers: ["cmd"], key: "c" }}
            />
            <Action.OpenInBrowser
              title="Copy Stats"
              url={`data:text/plain,${encodeURIComponent(
                `TTV: ${result.ttv_ms}ms\nSource: ${result.source}\nLength: ${result.prompt.length} chars`,
              )}`}
            />
          </ActionPanel>
        }
        metadata={
          <Detail.Metadata>
            <Detail.Metadata.Label title="TTV" text={`${result.ttv_ms}ms`} />
            <Detail.Metadata.Label title="Source" text={result.source} />
            <Detail.Metadata.Label title="Length" text={`${result.prompt.length} chars`} />
            {activeDegradationFlags(result.degradationFlags, result.reportedComplexity).map((flag) => (
              <Detail.Metadata.Label key={flag} title="Degradation" text={flag} />
            ))}
            {result.metricsWarning && <Detail.Metadata.Label title="Metrics warning" text={result.metricsWarning} />}
          </Detail.Metadata>
        }
      />
    );
  }

  return (
    <Detail
      markdown={`## ${STAGE_MESSAGES[loadingStage] || "Loading..."}${
        loadingStage !== "idle" ? `\n\n_${loadingStage}_` : ""
      }`}
      isLoading={isLoading}
    />
  );
}
