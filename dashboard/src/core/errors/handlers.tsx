// dashboard/src/core/errors/handlers.tsx
import { ActionPanel, Action, Detail, Clipboard, showHUD } from "@raycast/api";
import { tokens } from "../design/tokens";
import { getBackendFailure } from "./hints";

// Start command for the backend
const BACKEND_START_COMMAND = "make dev  # Run from project root";

/** Shared action for copying backend start command */
function CopyStartCommandAction() {
  return (
    <Action
      title="Copy Start Command"
      onAction={async () => {
        await Clipboard.copy(BACKEND_START_COMMAND);
        await showHUD("✓ Command copied! Paste in terminal");
      }}
    />
  );
}

function formatCause(cause: unknown): string | null {
  if (cause === undefined || cause === null) return null;
  if (cause instanceof Error) return cause.message;
  if (typeof cause === "string") return cause;
  if (typeof cause === "object") {
    if ("message" in cause && typeof (cause as { message?: unknown }).message === "string") {
      return (cause as { message: string }).message;
    }
    try {
      return JSON.stringify(cause);
    } catch {
      return "Unknown error";
    }
  }
  return String(cause);
}

export function handleBackendError(error: unknown) {
  const failure = getBackendFailure(error);
  const errorMessage =
    error instanceof Error ? error.message : typeof error === "string" ? error : formatCause(error) ?? "Unknown error";
  const legacyStatusMatch = error instanceof Error ? error.message.match(/DSPy backend error: (\d+)/) : null;
  const status = failure?.status ?? (legacyStatusMatch ? parseInt(legacyStatusMatch[1], 10) : null);
  const errorCode = failure?.errorCode;

  // Timeout errors
  if ((error instanceof Error && error.name === "AbortError") || failure?.kind === "timeout") {
    return (
      <Detail
        markdown={`## ${tokens.semantic.error.icon} Request Timed Out\n\nThe backend took too long to respond.\n\n**Try:**\n- Try NLaC mode for local structural output, shorten the prompt, or raise timeout\n- Shorten your prompt\n- Check if the backend is overloaded\n\n**Current timeout:** 120s`}
        actions={
          <ActionPanel>
            <CopyStartCommandAction />
            <Action.OpenInBrowser title="Open Documentation" url="https://developers.raycast.com" />
          </ActionPanel>
        }
      />
    );
  }

  // Legacy model not configured (backend is up but the selected mode is not ready)
  if (failure?.kind === "not_ready") {
    const isNlac = /nlac/i.test(errorMessage) || /nlac/i.test(failure.detail ?? "");
    const title = isNlac ? "NLaC Unavailable" : "Legacy Model Not Configured";
    return (
      <Detail
        markdown={`## ${
          tokens.semantic.error.icon
        } ${title}\n\nThe backend is running, but this mode is not configured.\n\n**Try:**\n- Configure the selected model on the backend\n- Restart the backend with \`make dev\`\n- Or use NLaC local structural mode\n\n**Error:** \`${
          failure.detail ?? errorMessage
        }\``}
        actions={
          <ActionPanel>
            <CopyStartCommandAction />
            <Action.OpenInBrowser title="Open Documentation" url="https://developers.raycast.com" />
          </ActionPanel>
        }
      />
    );
  }

  // Connection refused errors
  if (
    failure?.kind === "network" ||
    (error instanceof Error &&
      (error.message.includes("ECONNREFUSED") ||
        error.message.includes("fetch failed") ||
        (error.message.includes("fetch") && error instanceof TypeError)))
  ) {
    return (
      <Detail
        markdown={`## ${tokens.semantic.error.icon} Backend Not Running\n\nStart the backend from the project root:\n\`\`\`bash\nmake dev\n\`\`\`\n\nThen verify:\n\`\`\`bash\ncurl http://localhost:8001/health\n\`\`\``}
        actions={
          <ActionPanel>
            <CopyStartCommandAction />
            <Action.OpenInBrowser title="Open Documentation" url="https://developers.raycast.com" />
          </ActionPanel>
        }
      />
    );
  }

  // Network errors
  if (error instanceof Error && (error.message.includes("ENOTFOUND") || error.message.includes("ERR_CONNECTION"))) {
    return (
      <Detail
        markdown={`## ${tokens.semantic.error.icon} Network Error\n\nCannot reach the backend server.\n\n**Troubleshooting:**\n- Check your internet connection\n- Verify localhost is resolving\n- Check if a firewall is blocking port 8001\n\n**Error:** \`${error.message}\``}
        actions={
          <ActionPanel>
            <Action.OpenInBrowser title="Open Documentation" url="https://developers.raycast.com" />
          </ActionPanel>
        }
      />
    );
  }

  // HTTP errors with status codes
  if (status === 504 || errorCode === "llm_timeout") {
    return (
      <Detail
        markdown={`## ${tokens.semantic.error.icon} Backend Timeout\n\nThe backend request timed out.\n\n**Try:**\n- Try NLaC mode for local structural output, shorten the prompt, or raise timeout\n- Shorten your prompt\n- Check backend logs: \`make logs\``}
        actions={
          <ActionPanel>
            <CopyStartCommandAction />
            <Action.OpenInBrowser title="Open Documentation" url="https://developers.raycast.com" />
          </ActionPanel>
        }
      />
    );
  }

  if (status === 400 || status === 422) {
    return (
      <Detail
        markdown={`## ${tokens.semantic.error.icon} Invalid Request\n\nThe backend rejected the request.\n\n**Common issues:**\n- Prompt must be at least 5 characters\n- Mode must be "legacy" or "nlac"\n\n**Error:** \`${errorMessage}\``}
        actions={
          <ActionPanel>
            <Action.OpenInBrowser title="Open Documentation" url="https://developers.raycast.com" />
          </ActionPanel>
        }
      />
    );
  }

  // Extract error details
  const cause =
    error && typeof error === "object" && "cause" in error ? (error as { cause: unknown }).cause : undefined;
  const causeText = formatCause(cause);
  const causeMessage = causeText ? `\n\n**Cause:**\n\`\`\`\n${causeText}\n\`\`\`` : "";

  return <Detail markdown={`## ${tokens.semantic.error.icon} Error\n\n${errorMessage}${causeMessage}`} />;
}

export function NoInputDetail() {
  return (
    <Detail
      markdown={`## ${tokens.semantic.info.icon} No Input Found\n\nSelect text in any app, or copy text to clipboard, then run this command.`}
      actions={
        <ActionPanel>
          <Action.OpenInBrowser title="Learn About Raycast Extensions" url="https://developers.raycast.com" />
        </ActionPanel>
      }
    />
  );
}
