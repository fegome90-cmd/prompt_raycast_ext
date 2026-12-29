import { Action, ActionPanel, Clipboard, Detail, Form, getPreferenceValues } from "@raycast/api";
import { useState, useEffect, useRef } from "react";
import { improvePromptWithHybrid, improvePromptWithOllama } from "./core/llm/improvePrompt";
import { ollamaHealthCheck } from "./core/llm/ollamaClient";
import { createDSPyClient, isBackendReady } from "./core/llm/dspyPromptImprover";
import { loadConfig } from "./core/config";
import { getCustomPatternSync } from "./core/templates/pattern";
import { Typography } from "./core/design/typography";
import { ToastHelper } from "./core/design/toast";
import { savePrompt } from "./core/promptStorage";
import {
  LoadingStage,
  STAGE_MESSAGES,
  ENGINE_NAMES,
  QUICK_MODE_LABELS,
  resolveQuickExecutionMode,
} from "./core/constants";
import { buildErrorHint, getBackendFailure } from "./core/errors/hints";
import { parseTimeoutMs, shouldTryFallback, getPlaceholder } from "./core/utils/parsing";

// Logging prefixes for consistent filtering in Console.app
const LOG_PREFIX = "[PromptifyQuick]";
const FALLBACK_PREFIX = "[Fallback]";

// Backend status for health check indicator
type BackendStatus = "checking" | "ready" | "not-ready" | "degraded" | "offline";

const INITIAL_BACKEND_STATUS_LABEL = "⚪ Checking backend...";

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
  ollamaBaseUrl?: string;
  model?: string;
  fallbackModel?: string;
  preset?: "default" | "specific" | "structured" | "coding";
  timeoutMs?: string;
  dspyBaseUrl?: string;
  executionMode?: "legacy" | "nlac" | "ollama";
};

function PromptPreview(props: {
  prompt: string;
  meta?: {
    confidence?: number;
    clarifyingQuestions?: string[];
    assumptions?: string[];
    degradationFlags?: Record<string, boolean>;
    metricsWarning?: string;
    reportedComplexity?: string;
  };
  source?: "dspy" | "ollama";
  reportedMode?: "legacy" | "nlac";
  reportedStrategy?: string;
  onReset?: () => void;
}) {
  const activeFlags = activeDegradationFlags(props.meta?.degradationFlags, props.meta?.reportedComplexity);
  // Build markdown content with better formatting
  const sections: string[] = [];

  // Header
  sections.push("## Improved Prompt");
  const knownStrategy = ["nlac", "simple", "moderate", "complex"].find((name) => name === props.reportedStrategy);
  const consistentReportedMode =
    props.reportedMode === "nlac"
      ? knownStrategy === "nlac"
      : props.reportedMode === "legacy" && knownStrategy !== undefined && knownStrategy !== "nlac";
  const engineName =
    props.source === "dspy" && props.reportedMode && consistentReportedMode
      ? QUICK_MODE_LABELS[props.reportedMode]
      : props.source
      ? ENGINE_NAMES[props.source]
      : "Unknown source";

  // Metadata line: source + confidence (Apple-style minimal)
  if (props.meta?.confidence !== undefined || props.source) {
    const metaLine = [
      engineName,
      props.meta?.confidence !== undefined ? `${Math.round(props.meta.confidence * 100)}% reported confidence` : null,
    ]
      .filter(Boolean)
      .join(" • ");

    sections.push("", `*${metaLine}*`);
  }

  // Main prompt in code block
  sections.push("```text", props.prompt, "```");

  // Metadata sections
  if (props.meta?.clarifyingQuestions?.length) {
    sections.push("", "### Clarifying Questions", "");
    props.meta.clarifyingQuestions.forEach((q) => {
      sections.push(`- ${q}`);
    });
  }

  if (props.meta?.assumptions?.length) {
    sections.push("", "### Assumptions", "");
    props.meta.assumptions.forEach((a) => {
      sections.push(`- ${a}`);
    });
  }

  // Visual separator at end
  const hasMetadataSections = props.meta?.clarifyingQuestions?.length || props.meta?.assumptions?.length;
  if (hasMetadataSections) {
    sections.push("", "---", "");
  }

  // Stats for "Copy with stats" action
  const stats = [
    props.meta?.confidence !== undefined ? `Confidence: ${Typography.confidence(props.meta.confidence)}` : null,
    `Length: ${props.prompt.length} chars`,
    `Words: ${props.prompt.split(/\s+/).length} words`,
    `Source: ${engineName}`,
  ].filter(Boolean);

  return (
    <Detail
      markdown={sections.join("\n")}
      metadata={
        <Detail.Metadata>
          {/* Group 1: Quality Metrics (measures prompt quality) */}
          {props.meta?.confidence !== undefined && (
            <Detail.Metadata.Label
              title="Confidence"
              text={`${Math.round(props.meta.confidence * 100)}%`}
              icon={Typography.confidenceIcon(props.meta.confidence)}
            />
          )}

          {/* Group 2: Prompt Metadata (content about the prompt) */}
          <Detail.Metadata.Separator />

          {props.meta?.clarifyingQuestions && props.meta.clarifyingQuestions.length > 0 && (
            <Detail.Metadata.Label
              title="Questions"
              text={Typography.count("Questions", props.meta.clarifyingQuestions.length)}
            />
          )}

          {props.meta?.assumptions && props.meta.assumptions.length > 0 && (
            <Detail.Metadata.Label
              title="Assumptions"
              text={Typography.count("Assumptions", props.meta.assumptions.length)}
            />
          )}

          {/* Group 3: Technical Stats (implementation details) */}
          <Detail.Metadata.Separator />

          <Detail.Metadata.Label
            title="Length"
            text={`${props.prompt.length} chars`}
            icon={Typography.countSymbol("Characters")}
          />

          <Detail.Metadata.Label
            title="Words"
            text={`${props.prompt.split(/\s+/).length}`}
            icon={Typography.countSymbol("Words")}
          />

          <Detail.Metadata.Label
            title="Reported mode"
            text={engineName}
            icon={props.source ? Typography.engine(props.source) : undefined}
          />
          {knownStrategy && <Detail.Metadata.Label title="Reported strategy" text={knownStrategy} />}
          {activeFlags.map((flag) => (
            <Detail.Metadata.Label key={flag} title="Degradation" text={flag} />
          ))}
          {props.meta?.metricsWarning && (
            <Detail.Metadata.Label title="Metrics warning" text={props.meta.metricsWarning} />
          )}
        </Detail.Metadata>
      }
      actions={
        <ActionPanel>
          <ActionPanel.Section title="Primary Actions">
            <Action
              title="Copy Prompt"
              onAction={async () => {
                await Clipboard.copy(props.prompt);
                await ToastHelper.success("Copied", `${props.prompt.length} characters`);
              }}
              shortcut={{ modifiers: ["cmd"], key: "c" }}
            />

            <Action
              title="Try Again"
              shortcut={{ modifiers: ["cmd", "shift"], key: "r" }}
              onAction={() => {
                props.onReset?.();
                ToastHelper.loading("Ready to improve again");
              }}
            />
          </ActionPanel.Section>

          <ActionPanel.Section title="Advanced">
            <Action
              title="Copy with Stats"
              onAction={async () => {
                const withStats = [`# Improved Prompt`, "", props.prompt, "", "---", ...stats].join("\n");
                await Clipboard.copy(withStats);
                await ToastHelper.success("Copied with stats", "Includes metadata");
              }}
            />
          </ActionPanel.Section>

          <ActionPanel.Section title="Settings">
            <Action.OpenInBrowser
              title="Open Preferences"
              url="raycast://extensions/preferences/thomas.prompt-renderer-local"
              shortcut={{ modifiers: ["ctrl"], key: "," }}
            />
          </ActionPanel.Section>
        </ActionPanel>
      }
    />
  );
}

export default function Command() {
  const preferences = getPreferenceValues<Preferences>();
  const executionMode = resolveQuickExecutionMode(preferences.executionMode);

  // Load config and check safe mode
  const configState = loadConfig();
  const isInSafeMode = configState.safeMode;

  const [inputText, setInputText] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [loadingStage, setLoadingStage] = useState<LoadingStage>("idle");
  const [preview, setPreview] = useState<{
    prompt: string;
    meta?: {
      confidence?: number;
      clarifyingQuestions?: string[];
      assumptions?: string[];
      degradationFlags?: Record<string, boolean>;
      metricsWarning?: string;
      reportedComplexity?: string;
    };
    source?: "dspy" | "ollama";
    reportedMode?: "legacy" | "nlac";
    reportedStrategy?: string;
  } | null>(null);

  // Backend health check status
  const [backendStatus, setBackendStatus] = useState<BackendStatus>("checking");
  const [backendStatusLabel, setBackendStatusLabel] = useState<string>(INITIAL_BACKEND_STATUS_LABEL);

  // Show diagnostic toast if safe mode activated automatically
  const [safeModeToastShown, setSafeModeToastShown] = useState(false);

  // Both submit actions share one synchronous reservation per mounted view.
  const view = useRef<{ signal: AbortSignal; busy: boolean } | null>(null);

  // Health check on component load (only for backend modes)
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    view.current = { signal, busy: false };
    const HEALTH_CHECK_TIMEOUT_MS = 5000; // 5s for health checks (slower networks)

    const checkHealth = async () => {
      const useBackend = executionMode !== "ollama";

      // Ollama mode uses its own readiness check and never needs the backend.
      if (!useBackend) {
        const ollamaBaseUrl = preferences.ollamaBaseUrl?.trim() || configState.config.ollama.baseUrl;
        try {
          const res = await ollamaHealthCheck({ baseUrl: ollamaBaseUrl, timeoutMs: HEALTH_CHECK_TIMEOUT_MS });
          if (signal.aborted) return;
          if (res.ok) {
            setBackendStatus("ready");
            setBackendStatusLabel("🟢 Ollama ready");
          } else {
            setBackendStatus("offline");
            setBackendStatusLabel("🔴 Ollama offline");
          }
        } catch (error) {
          if (signal.aborted) return;
          console.error(`${LOG_PREFIX} Ollama health check failed:`, {
            error: error instanceof Error ? error.message : String(error),
            ollamaBaseUrl,
          });
          setBackendStatus("offline");
          setBackendStatusLabel("🔴 Ollama offline");
        }
        return;
      }

      try {
        const dspyBaseUrl = preferences.dspyBaseUrl?.trim() || configState.config.dspy.baseUrl;
        const client = createDSPyClient({ baseUrl: dspyBaseUrl, timeoutMs: HEALTH_CHECK_TIMEOUT_MS });
        const health = await client.healthCheck();
        if (signal.aborted) return;
        if (health.status !== "healthy") {
          setBackendStatus("degraded");
          setBackendStatusLabel(`🟠 Backend degraded (${health.status})`);
          return;
        }
        const mode = executionMode === "nlac" ? "nlac" : "legacy";
        if (isBackendReady(health, mode)) {
          setBackendStatus("ready");
          setBackendStatusLabel("🟢 Backend ready");
        } else {
          setBackendStatus("not-ready");
          setBackendStatusLabel(
            mode === "nlac" ? "🟠 Backend up — NLaC unavailable" : "🟠 Backend up — Legacy model not configured",
          );
        }
      } catch (error) {
        if (signal.aborted) return;
        console.error(`${LOG_PREFIX} Health check failed:`, {
          error: error instanceof Error ? error.message : String(error),
          dspyBaseUrl: preferences.dspyBaseUrl?.trim() || configState.config.dspy.baseUrl,
        });
        setBackendStatus("offline");
        setBackendStatusLabel("🔴 Backend offline");
      }
    };

    checkHealth();
    return () => controller.abort();
    // Intentionally runs only on mount - config/preference changes require component remount
  }, []);

  useEffect(() => {
    if (isInSafeMode && !safeModeToastShown && configState.source === "defaults") {
      setSafeModeToastShown(true);
      ToastHelper.error("Invalid Configuration", "Using safe mode (defaults). Check logs for details.");
    }
  }, [isInSafeMode, safeModeToastShown, configState.source]);

  async function handleGenerateFinal(values: { inputText: string }) {
    const owner = view.current;
    if (!owner || owner.signal.aborted || owner.busy) return;
    const { signal } = owner;
    owner.busy = true;
    try {
      console.log(`${LOG_PREFIX} 🚀 Starting prompt improvement (manual input)...`);
      const text = values.inputText.trim();

      // Stage 1: Validation
      setLoadingStage("validating");
      if (!text.length) {
        await ToastHelper.error("Empty Input", "Paste or type some text first");
        return;
      }
      if (text.length < 5) {
        await ToastHelper.error("Input Too Short", "Please enter at least 5 characters");
        return;
      }

      setIsLoading(true);

      const config = configState.config;
      const baseUrl = preferences.ollamaBaseUrl?.trim() || config.ollama.baseUrl;
      const model = preferences.model?.trim() || config.ollama.model;
      const fallbackModel = preferences.fallbackModel?.trim() || config.ollama.fallbackModel || config.ollama.model;
      const preset = preferences.preset ?? config.presets.default;
      const timeoutMs = parseTimeoutMs(preferences.timeoutMs, config.ollama.timeoutMs);
      const temperature = config.ollama.temperature ?? 0.1;
      const dspyBaseUrl = preferences.dspyBaseUrl?.trim() || config.dspy.baseUrl;
      const useBackend = executionMode !== "ollama"; // legacy or nlac requires backend

      // Stage 2: Connection
      setLoadingStage("connecting");
      console.log(`${LOG_PREFIX} 🔌 Connecting to ${useBackend ? "backend" : "Ollama"}...`);

      // Stage 3: Analysis
      setLoadingStage("analyzing");
      console.log(`${LOG_PREFIX} 🔍 Analyzing prompt structure and complexity...`);

      // Progress happens automatically - Form.isLoading shows native progress bar
      if (!useBackend) {
        const health = await ollamaHealthCheck({ baseUrl, timeoutMs: Math.min(2_000, timeoutMs) });
        if (signal.aborted) return;
        console.log(`${LOG_PREFIX} 🏥 Ollama health check result: ${health.ok ? "OK" : `FAILED - ${health.error}`}`);
        if (!health.ok) {
          setLoadingStage("error");
          await ToastHelper.error("Ollama is not reachable", health.error);
          return;
        }
      }

      // ⚡ INVARIANT: Frontend timeout synchronization with DSPy backend
      //
      // The timeoutMs variable (from preferences.timeoutMs) MUST be used for BOTH:
      // - options.timeoutMs (Ollama/local LM timeout)
      // - options.dspyTimeoutMs (DSPy backend timeout - forwards to Anthropic Haiku)
      //
      // Previous bug (2025-01-05):
      // - Used config.dspy.timeoutMs (30s) for dspyTimeoutMs
      // - Frontend aborted at 28s with AbortError before Haiku completed (~40s)
      // - Fix: Use preferences.timeoutMs (120s) for BOTH timeout values
      //
      // See defaults.ts:58-80 for CRITICAL comment about 3-layer synchronization
      //
      // ⚡ DO NOT use config.dspy.timeoutMs here - it's a fallback default only
      // ⚡ DO NOT use different values for timeoutMs and dspyTimeoutMs

      console.log(
        `${LOG_PREFIX} 🌐 Using ${useBackend ? `${executionMode} backend` : "Ollama"} path ${
          useBackend ? `(dspyBaseUrl: ${dspyBaseUrl})` : `(model: ${model})`
        }`,
      );

      // Stage 4: Improvement
      setLoadingStage("improving");
      console.log(`${LOG_PREFIX} ⚙️ Generating improved prompt with ${useBackend ? executionMode : "Ollama"}...`);

      const result = useBackend
        ? await improvePromptWithHybrid({
            rawInput: text,
            preset,
            options: {
              baseUrl,
              model,
              timeoutMs,
              temperature,
              systemPattern: getCustomPatternSync(),
              dspyBaseUrl,
              dspyTimeoutMs: timeoutMs, // Use same timeout from preferences, not config.dspy.timeoutMs
              mode: (useBackend ? executionMode : undefined) as "legacy" | "nlac" | undefined, // legacy or nlac when using backend
            },
            enableDSPyFallback: false,
          })
        : await runWithModelFallback({
            signal,
            baseUrl,
            model,
            fallbackModel,
            timeoutMs,
            temperature,
            rawInput: text,
            preset,
            systemPattern: getCustomPatternSync(),
          });

      if (signal.aborted) return;
      // Stage 5: Finalizing
      setLoadingStage("success");
      console.log(`${LOG_PREFIX} 🎨 Finalizing result and copying to clipboard...`);

      const finalPrompt = result.improved_prompt.trim();
      await Clipboard.copy(finalPrompt);
      if (signal.aborted) return;

      // Save to local history for persistence
      let historySaveFailed = false;
      await savePrompt({
        prompt: finalPrompt,
        meta: {
          confidence: result.confidence,
          clarifyingQuestions: result.clarifying_questions,
          assumptions: result.assumptions,
        },
        source: useBackend ? "dspy" : "ollama",
        inputLength: text.length,
        preset,
      }).catch((error) => {
        console.error(`${LOG_PREFIX} ❌ Failed to save prompt:`, error);
        historySaveFailed = true;
      });

      if (signal.aborted) return;
      const historyMessage = historySaveFailed
        ? `${finalPrompt.length} characters (history save failed)`
        : `${finalPrompt.length} characters • Saved to history`;
      await ToastHelper.success("Copied to clipboard", historyMessage);
      if (signal.aborted) return;

      // Clear loading stage on success
      setLoadingStage("idle");
      console.log(
        `${LOG_PREFIX} ✅ Prompt improved successfully (${finalPrompt.length} chars, source: ${
          useBackend ? executionMode : "Ollama"
        })`,
      );

      setPreview({
        prompt: finalPrompt,
        meta: {
          confidence: result.confidence,
          clarifyingQuestions: result.clarifying_questions,
          assumptions: result.assumptions,
          degradationFlags: result._metadata?.degradationFlags,
          metricsWarning: result._metadata?.metricsWarning,
          reportedComplexity: result._metadata?.reportedComplexity,
        },
        source: useBackend ? "dspy" : "ollama",
        reportedMode: result._metadata?.reportedMode,
        reportedStrategy: result._metadata?.reportedStrategy,
      });
    } catch (e) {
      if (signal.aborted) return;
      // Note: setLoadingStage("error") is intentionally NOT called here
      // because the finally block always resets to "idle". The toast
      // provides the error feedback to the user.
      const config = configState.config;
      const baseUrl = preferences.ollamaBaseUrl?.trim() || config.ollama.baseUrl;
      const model = preferences.model?.trim() || config.ollama.model;
      const dspyBaseUrl = preferences.dspyBaseUrl?.trim() || config.dspy.baseUrl;
      const useBackend = executionMode !== "ollama";
      const hint = buildErrorHint(e, useBackend ? (executionMode === "nlac" ? "nlac" : "dspy") : undefined);

      // Debug logging
      console.error(`${LOG_PREFIX} ❌ Error details:`, {
        error: e instanceof Error ? e.message : String(e),
        preferencesModel: preferences.model,
        configModel: config.ollama.model,
        finalModel: model,
        executionMode,
      });

      if (useBackend) {
        const failure = getBackendFailure(e);
        let title: string;
        if (failure?.kind === "not_ready") {
          title = executionMode === "nlac" ? "NLaC unavailable" : "Legacy model not configured";
        } else if (failure?.kind === "timeout" || failure?.errorCode === "llm_timeout") {
          title = "Request timed out";
        } else if (failure?.kind === "schema") {
          title = "Invalid backend response";
        } else if (failure?.errorCode === "llm_authentication_failed") {
          title = "Provider authentication failed";
        } else if (failure?.errorCode === "llm_insufficient_balance") {
          title = "Provider account has insufficient balance";
        } else if (failure?.errorCode === "llm_rate_limited" || failure?.errorCode === "rate_limit_exceeded") {
          title = "Rate limit exceeded";
        } else if (failure?.kind === "http") {
          title = "Backend request failed";
        } else {
          title = `${executionMode === "nlac" ? "NLaC" : "Legacy"} backend offline`;
        }
        const message = failure?.detail ?? (e instanceof Error ? e.message : String(e));
        await ToastHelper.error(title, message, `${dspyBaseUrl}${hint ? ` — ${hint}` : ""}`);
      } else {
        await ToastHelper.error(
          "Prompt improvement failed",
          e instanceof Error ? e.message : String(e),
          `(${model} @ ${baseUrl})${hint ? ` — ${hint}` : ""}`,
        );
      }
    } finally {
      owner.busy = false;
      if (!signal.aborted) {
        setIsLoading(false);
        setLoadingStage("idle");
      }
    }
  }

  if (preview) {
    return (
      <PromptPreview
        prompt={preview.prompt}
        meta={preview.meta}
        source={preview.source}
        reportedMode={preview.reportedMode}
        reportedStrategy={preview.reportedStrategy}
        onReset={() => setPreview(null)}
      />
    );
  }

  return (
    <Form
      isLoading={isLoading}
      navigationTitle={`Prompt Improver${loadingStage !== "idle" ? ` — ${STAGE_MESSAGES[loadingStage]}` : ""}`}
      actions={
        <ActionPanel>
          <ActionPanel.Section title="Improve">
            <Action.SubmitForm
              title={isLoading ? "Improving…" : "Improve Prompt"}
              onSubmit={handleGenerateFinal}
              shortcut={{ modifiers: ["cmd", "shift"], key: "enter" }}
            />
            <Action
              title="Quick Improve"
              shortcut={{ modifiers: ["cmd"], key: "i" }}
              onAction={() => {
                if (inputText.trim() && !isLoading) {
                  handleGenerateFinal({ inputText });
                }
              }}
            />
          </ActionPanel.Section>

          <ActionPanel.Section title="Edit">
            <Action
              title="Clear Input"
              onAction={() => {
                if (!isLoading) {
                  setInputText("");
                }
              }}
              shortcut={{ modifiers: ["cmd"], key: "backspace" }}
              style={Action.Style.Destructive}
            />
          </ActionPanel.Section>

          <ActionPanel.Section title="Settings">
            <Action.OpenInBrowser
              title="Open Preferences"
              url="raycast://extensions/preferences/thomas.prompt-renderer-local"
              shortcut={{ modifiers: ["ctrl"], key: "," }}
            />
          </ActionPanel.Section>
        </ActionPanel>
      }
    >
      <Form.Description text={`Mode: ${QUICK_MODE_LABELS[executionMode]}`} />
      {loadingStage !== "idle" && <Form.Description text={`${STAGE_MESSAGES[loadingStage]}`} />}
      {loadingStage === "idle" && backendStatus !== "ready" && <Form.Description text={backendStatusLabel} />}
      <Form.TextArea
        id="inputText"
        title="Prompt"
        placeholder={getPlaceholder(preferences.preset)}
        value={inputText}
        onChange={setInputText}
        enableMarkdown={true}
      />
    </Form>
  );
}

async function runWithModelFallback(args: {
  signal: AbortSignal;
  baseUrl: string;
  model: string;
  fallbackModel: string;
  timeoutMs: number;
  temperature: number;
  rawInput: string;
  preset: "default" | "specific" | "structured" | "coding";
  systemPattern?: string;
}) {
  try {
    return await improvePromptWithOllama({
      rawInput: args.rawInput,
      preset: args.preset,
      options: {
        baseUrl: args.baseUrl,
        model: args.model,
        timeoutMs: args.timeoutMs,
        temperature: args.temperature,
        systemPattern: args.systemPattern,
      },
    });
  } catch (e) {
    if (args.signal.aborted || !args.fallbackModel || args.fallbackModel === args.model) throw e;
    if (!shouldTryFallback(e)) throw e;

    console.log(`${FALLBACK_PREFIX} ⚠️ Primary model (${args.model}) failed, attempting fallback...`);
    console.log(`${FALLBACK_PREFIX} 🔄 Retrying with model: ${args.fallbackModel}`);
    await ToastHelper.loading("Retrying with fallback model…", args.fallbackModel);
    if (args.signal.aborted) throw e;

    const result = await improvePromptWithOllama({
      rawInput: args.rawInput,
      preset: args.preset,
      options: {
        baseUrl: args.baseUrl,
        model: args.fallbackModel,
        timeoutMs: args.timeoutMs,
        temperature: args.temperature,
        systemPattern: args.systemPattern,
      },
    });

    console.log(`${FALLBACK_PREFIX} ✅ Fallback successful with ${args.fallbackModel}`);
    return result;
  }
}
