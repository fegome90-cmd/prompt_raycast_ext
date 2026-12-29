import { promises as fs } from "fs";
import { join } from "path";
import { homedir } from "os";
import { randomUUID } from "crypto";
import { Mutex } from "async-mutex";
import type { ChatSession, ChatMessage, WizardMode, IntentType, ComplexityLevel } from "./types";

const SESSIONS_DIR = join(homedir(), ".raycast-prompt-improver", "sessions");
const SESSION_TTL_MS = 24 * 60 * 60 * 1000;

class SessionCache {
  private cache = new Map<string, ChatSession>();
  private maxSize = 10;
  private mutex = new Mutex();

  async set(session: ChatSession): Promise<void> {
    return await this.mutex.runExclusive(() => {
      if (this.cache.size >= this.maxSize) {
        const oldestKey = this.cache.keys().next().value;
        this.cache.delete(oldestKey);
      }
      this.cache.set(session.id, session);
    });
  }

  async get(id: string): Promise<ChatSession | undefined> {
    return await this.mutex.runExclusive(() => {
      return this.cache.get(id);
    });
  }

  async delete(id: string): Promise<void> {
    await this.mutex.runExclusive(() => {
      this.cache.delete(id);
    });
  }

  async getAll(): Promise<ChatSession[]> {
    return await this.mutex.runExclusive(() => {
      return Array.from(this.cache.values());
    });
  }
}

const sessionCache = new SessionCache();

export class SessionManager {
  static async createSession(
    initialInput: string,
    preset: string,
    source: "dspy" | "ollama",
    wizardMode: WizardMode,
    maxTurns: number,
    nlacAnalysis?: { intent: IntentType; complexity: ComplexityLevel; confidence: number },
  ): Promise<ChatSession> {
    const wizardEnabled = this.shouldEnableWizard(wizardMode, nlacAnalysis, maxTurns);
    const canOfferSkip = this.shouldOfferSkip(wizardMode, maxTurns, nlacAnalysis);

    const session: ChatSession = {
      id: randomUUID(),
      messages: [
        {
          role: "user",
          content: initialInput,
          timestamp: Date.now(),
          metadata: { turnNumber: 1, intent: nlacAnalysis?.intent, complexity: nlacAnalysis?.complexity },
        },
      ],
      inputContext: { originalInput: initialInput, preset, source },
      wizard: {
        enabled: wizardEnabled,
        bypassed: !wizardEnabled,
        resolved: !wizardEnabled,
        canOfferSkip,
        config: {
          mode: wizardMode,
          maxTurns: this.calculateMaxTurns(maxTurns, nlacAnalysis?.complexity),
          currentTurn: 0,
          timeoutPerTurn: 60_000,
          adaptiveTurns: true,
        },
        ambiguityScore: nlacAnalysis?.confidence ?? 0,
        nlacAnalysis,
      },
      createdAt: Date.now(),
      lastActivity: Date.now(),
    };

    await sessionCache.set(session);
    await this.saveSession(session);
    return session;
  }

  private static shouldEnableWizard(
    mode: WizardMode,
    analysis?: { intent: IntentType; complexity: ComplexityLevel; confidence: number },
    maxTurns?: number,
  ): boolean {
    if (mode === "off") return false;
    if (mode === "always") return true;
    if (!analysis) return false;

    // If user explicitly configured more than 1 turn, they want the wizard
    if (maxTurns && maxTurns > 1) return true;

    const { confidence, complexity, intent } = analysis;
    return confidence < 0.7 || complexity === "COMPLEX" || intent === "generate";
  }

  private static shouldOfferSkip(
    mode: WizardMode,
    maxTurns?: number,
    analysis?: { intent: IntentType; complexity: ComplexityLevel; confidence: number },
  ): boolean {
    // Only in auto mode with user-configured multiple turns
    if (mode !== "auto") return false;
    if (!maxTurns || maxTurns <= 1) return false;
    if (!analysis) return false;

    const { confidence, complexity, intent } = analysis;

    // Offer skip when prompt is already good (high confidence, not complex, not generation)
    return confidence >= 0.7 && complexity !== "COMPLEX" && intent !== "generate";
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  private static calculateMaxTurns(baseMaxTurns: number, _complexity?: ComplexityLevel): number {
    // Always use the user's configured maxTurns from preferences
    // Complexity is used in shouldEnableWizard() to decide IF wizard runs, not HOW LONG
    return baseMaxTurns;
  }

  static async appendUserMessage(sessionId: string, content: string): Promise<ChatSession> {
    const session = await sessionCache.get(sessionId);
    if (!session) throw new Error(`Session not found: ${sessionId}`);

    const message: ChatMessage = {
      role: "user",
      content,
      timestamp: Date.now(),
      metadata: { turnNumber: session.messages.length + 1 },
    };

    session.messages.push(message);
    session.lastActivity = Date.now();

    if (session.wizard.enabled && !session.wizard.resolved) {
      session.wizard.config.currentTurn++;
      // Reaching the turn limit permits generation, but does not mean it succeeded.
    }

    await sessionCache.set(session);
    await this.saveSession(session);
    return session;
  }

  static async appendAssistantMessage(
    sessionId: string,
    content: string,
    ambiguityInfo?: { isAmbiguous: boolean; confidence?: number; intent?: IntentType; complexity?: ComplexityLevel },
  ): Promise<ChatSession> {
    const session = await sessionCache.get(sessionId);
    if (!session) throw new Error(`Session not found: ${sessionId}`);

    const reportedConfidence = ambiguityInfo?.confidence;
    const validConfidence =
      typeof reportedConfidence === "number" &&
      Number.isFinite(reportedConfidence) &&
      reportedConfidence >= 0 &&
      reportedConfidence <= 1
        ? reportedConfidence
        : undefined;
    const message: ChatMessage = {
      role: "assistant",
      content,
      timestamp: Date.now(),
      metadata: {
        turnNumber: session.messages.length + 1,
        confidence: validConfidence,
        intent: ambiguityInfo?.intent,
        complexity: ambiguityInfo?.complexity,
      },
    };

    session.messages.push(message);
    session.lastActivity = Date.now();

    if (ambiguityInfo) {
      if (validConfidence !== undefined) session.wizard.ambiguityScore = validConfidence;
      session.wizard.resolved = !ambiguityInfo.isAmbiguous;
    }

    await sessionCache.set(session);
    await this.saveSession(session);
    return session;
  }

  static shouldContinueWizard(session: ChatSession): boolean {
    return (
      session.wizard.enabled &&
      !session.wizard.resolved &&
      session.wizard.config.currentTurn < session.wizard.config.maxTurns
    );
  }

  static getRemainingTurns(session: ChatSession): number {
    return Math.max(0, session.wizard.config.maxTurns - session.wizard.config.currentTurn);
  }

  static async completeWizard(sessionId: string): Promise<ChatSession> {
    const session = await sessionCache.get(sessionId);
    if (!session) throw new Error(`Session not found: ${sessionId}`);
    session.wizard.resolved = true;
    await sessionCache.set(session);
    await this.saveSession(session);
    return session;
  }

  static toChatFormat(session: ChatSession): Array<{ role: string; content: string }> {
    return session.messages.map((msg) => ({ role: msg.role, content: msg.content }));
  }

  static extractFinalPrompt(session: ChatSession): string | null {
    if (!session.wizard.resolved) return null;
    const lastMessage = session.messages.at(-1);
    return lastMessage?.role === "assistant" ? lastMessage.content : null;
  }

  static async getSession(sessionId: string): Promise<ChatSession | undefined> {
    return await sessionCache.get(sessionId);
  }

  static async getAllSessions(): Promise<ChatSession[]> {
    return await sessionCache.getAll();
  }

  static async deleteSession(sessionId: string): Promise<void> {
    // Delete file first, then cache
    try {
      await fs.unlink(join(SESSIONS_DIR, `${sessionId}.json`));
    } catch (error) {
      console.warn(`[SessionManager] Failed to delete session file: ${error}`);
      // Don't remove from cache if file deletion failed
      return;
    }
    await sessionCache.delete(sessionId);
  }

  private static async saveSession(session: ChatSession): Promise<void> {
    try {
      await fs.mkdir(SESSIONS_DIR, { recursive: true });
      await fs.writeFile(join(SESSIONS_DIR, `${session.id}.json`), JSON.stringify(session, null, 2), "utf-8");
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error);
      console.error("[SessionManager] Failed to save session:", errorMessage);
      // Propagate to caller so they can handle it
      throw new Error(`Failed to persist session ${session.id}: ${errorMessage}`);
    }
  }

  static async cleanupOldSessions(): Promise<void> {
    try {
      const files = await fs.readdir(SESSIONS_DIR);
      const now = Date.now();
      let cleaned = 0;

      for (const file of files) {
        if (!file.endsWith(".json")) continue;
        const sessionPath = join(SESSIONS_DIR, file);
        try {
          const content = await fs.readFile(sessionPath, "utf-8");
          const session: ChatSession = JSON.parse(content);
          if (now - session.lastActivity > SESSION_TTL_MS) {
            await fs.unlink(sessionPath);
            await sessionCache.delete(session.id);
            cleaned++;
          }
        } catch (error) {
          console.warn(`[SessionManager] Failed to clean ${file}:`, error);
        }
      }

      if (cleaned > 0) {
        console.log(`[SessionManager] Cleaned up ${cleaned} old sessions`);
      }
    } catch (error) {
      console.error("[SessionManager] Cleanup failed:", error);
    }
  }
}
