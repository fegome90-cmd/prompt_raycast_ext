import { SessionManager } from "../conversation/SessionManager";
import type { ChatSession, WizardMode, IntentType, ComplexityLevel } from "../conversation/types";
import { improvePromptWithHybrid, type ImprovePromptPreset } from "./improvePrompt";

// Complexity thresholds for heuristic analysis
const COMPLEXITY_THRESHOLDS = {
  SIMPLE_MAX_WORDS: 10,
  MODERATE_MAX_WORDS: 20,
  LOW_CONFIDENCE_MAX_WORDS: 5,
} as const;

interface WizardOptions {
  rawInput: string;
  preset: ImprovePromptPreset;
  wizardMode: WizardMode;
  maxWizardTurns: number;
  baseUrl: string;
  model: string;
  dspyBaseUrl: string;
  dspyTimeoutMs: number;
  temperature?: number;
  systemPattern?: string;
}

interface NLaCAnalysis {
  intent: IntentType;
  complexity: ComplexityLevel;
  confidence: number;
}

// Match the existing ImprovePromptRequest.context limit; never truncate an answer.
const MAX_CONTEXT_CODEPOINTS = 5000;
const pendingWizardSessions = new Set<string>();

function clarificationContext(session: ChatSession, additionalAnswer?: string): string {
  const clarifications = session.messages
    .slice(1)
    .filter((message) => message.role === "user" && message.content.trim().length > 0)
    .map((message) => message.content);
  if (additionalAnswer?.trim()) clarifications.push(additionalAnswer);
  const context = clarifications.length ? JSON.stringify({ clarifications }) : "";
  if ([...context].length > MAX_CONTEXT_CODEPOINTS) {
    throw new Error("Clarifications exceed the backend context limit. Shorten your response.");
  }
  return context;
}

async function generateFinalPrompt(
  session: ChatSession,
  options: Omit<WizardOptions, "rawInput" | "wizardMode" | "maxWizardTurns">,
): Promise<{ session: ChatSession; prompt: string }> {
  const result = await improvePromptWithHybrid({
    rawInput: session.inputContext.originalInput,
    context: clarificationContext(session),
    preset: session.inputContext.preset as ImprovePromptPreset,
    options: {
      baseUrl: options.baseUrl,
      model: options.model,
      timeoutMs: options.dspyTimeoutMs,
      temperature: options.temperature,
      systemPattern: options.systemPattern,
      dspyBaseUrl: options.dspyBaseUrl,
      dspyTimeoutMs: options.dspyTimeoutMs,
      mode: "legacy",
    },
    enableDSPyFallback: false,
  });
  const completedSession = await SessionManager.appendAssistantMessage(session.id, result.improved_prompt, {
    isAmbiguous: false,
    confidence: result.confidence,
  });
  return { session: completedSession, prompt: result.improved_prompt };
}

export async function improvePromptWithWizard(options: WizardOptions): Promise<{
  session: ChatSession;
  isComplete: boolean;
  needsClarification: boolean;
}> {
  // Step 1: Analyze input (placeholder for now, will call NLaC backend)
  const nlacAnalysis: NLaCAnalysis = await analyzeInput(options.rawInput);

  // Step 2: Create session
  const session = await SessionManager.createSession(
    options.rawInput,
    options.preset,
    "dspy",
    options.wizardMode,
    options.maxWizardTurns,
    nlacAnalysis,
  );

  // Step 3: If wizard disabled, generate directly.
  if (!session.wizard.enabled) {
    try {
      const result = await generateFinalPrompt(session, options);
      return { session: result.session, isComplete: true, needsClarification: false };
    } catch (error) {
      await SessionManager.deleteSession(session.id);
      throw error;
    }
  }

  // Step 4: Generate clarification questions
  const questions = generateClarificationQuestions(nlacAnalysis);

  const clarificationText =
    `I need clarification on your request:\n\n` +
    questions.map((q, i) => `${i + 1}. ${q}`).join("\n") +
    "\n\nPlease respond to continue, or press Enter to generate with current information.";

  await SessionManager.appendAssistantMessage(session.id, clarificationText, {
    confidence: nlacAnalysis.confidence,
    isAmbiguous: true,
  });

  const updatedSession = await SessionManager.getSession(session.id);
  if (!updatedSession) {
    throw new Error(`Session ${session.id} was lost from cache`);
  }
  return { session: updatedSession, isComplete: false, needsClarification: true };
}

export async function continueWizard(
  sessionId: string,
  userResponse: string,
  options: Omit<WizardOptions, "rawInput" | "wizardMode" | "maxWizardTurns">,
): Promise<{ session: ChatSession; isComplete: boolean; prompt?: string }> {
  if (pendingWizardSessions.has(sessionId)) throw new Error("Conversation already in progress");
  pendingWizardSessions.add(sessionId);
  try {
    let session = await SessionManager.getSession(sessionId);
    if (!session) throw new Error("Session not found");
    if (session.wizard.resolved) throw new Error("Conversation is already complete.");

    const trimmedResponse = userResponse.trim();
    if (trimmedResponse.length > 0 && trimmedResponse.length < 3) {
      throw new Error("Response too short - please provide more details or press Enter to skip");
    }

    const isSkipping = trimmedResponse === "";
    if (!isSkipping) {
      if (!SessionManager.shouldContinueWizard(session)) {
        throw new Error("The clarification limit is reached. Generate using the saved answers.");
      }
      // Validate the exact prospective wire context before committing the new answer.
      clarificationContext(session, userResponse);
      session = await SessionManager.appendUserMessage(sessionId, userResponse);
    }

    if (!isSkipping && SessionManager.shouldContinueWizard(session)) {
      const updatedSession = await SessionManager.appendAssistantMessage(
        session.id,
        "What specific details can you provide?",
        {
          confidence: 0.5,
          isAmbiguous: true,
        },
      );
      return { session: updatedSession, isComplete: false };
    }

    // Skip or a reached turn limit: make exactly one final backend request.
    // A failure keeps the saved user answers and leaves the wizard unresolved.
    const result = await generateFinalPrompt(session, options);
    return { session: result.session, isComplete: true, prompt: result.prompt };
  } finally {
    pendingWizardSessions.delete(sessionId);
  }
}

// Placeholder for NLaC analysis (will call backend in Phase 2)
async function analyzeInput(input: string): Promise<NLaCAnalysis> {
  const trimmed = input.trim();
  if (!trimmed) {
    return { intent: "explain", complexity: "SIMPLE", confidence: 0 };
  }

  const tokenCount = trimmed.split(/\s+/).length;
  const complexity =
    tokenCount < COMPLEXITY_THRESHOLDS.SIMPLE_MAX_WORDS
      ? "SIMPLE"
      : tokenCount < COMPLEXITY_THRESHOLDS.MODERATE_MAX_WORDS
      ? "MODERATE"
      : "COMPLEX";

  // Proper type guards instead of 'as any'
  let intent: IntentType = "explain";
  const lowerInput = trimmed.toLowerCase();
  if (lowerInput.includes("create") || lowerInput.includes("build")) {
    intent = "generate";
  } else if (lowerInput.includes("debug") || lowerInput.includes("fix")) {
    intent = "debug";
  } else if (lowerInput.includes("refactor") || lowerInput.includes("improve")) {
    intent = "refactor";
  }

  const confidence = tokenCount < COMPLEXITY_THRESHOLDS.LOW_CONFIDENCE_MAX_WORDS ? 0.4 : 0.8;

  return { intent, complexity, confidence };
}

function generateClarificationQuestions(analysis: NLaCAnalysis): string[] {
  if (analysis.intent === "generate") {
    return ["What specific components or features do you need?", "What are the key requirements or constraints?"];
  }
  if (analysis.complexity === "COMPLEX") {
    return ["What is your primary goal or objective?", "Who is the intended audience?"];
  }
  return ["Can you provide more details about what you need?"];
}
