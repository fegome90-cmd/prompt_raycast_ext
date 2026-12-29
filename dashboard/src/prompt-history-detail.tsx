// dashboard/src/prompt-history-detail.tsx
import { Action, ActionPanel, Detail } from "@raycast/api";
import { formatTimestamp } from "./core/promptStorage";
import type { PromptEntry } from "./core/promptStorage";
import { literalPreview } from "./core/privatePromptCatalog";

export function PromptHistoryDetail({ entry }: { entry: PromptEntry }) {
  const meta = entry.meta;

  return (
    <Detail
      markdown={literalPreview(entry.prompt)}
      actions={
        <ActionPanel>
          <Action.CopyToClipboard
            title="Copy Prompt"
            content={entry.prompt}
            shortcut={{ modifiers: ["cmd"], key: "c" }}
          />
          <Action.Paste title="Paste Prompt" content={entry.prompt} />
        </ActionPanel>
      }
      metadata={
        <Detail.Metadata>
          <Detail.Metadata.Label
            title="Source"
            text={
              entry.source === "dspy" ? "Backend (mode not recorded)" : entry.source === "ollama" ? "Ollama" : "Unknown"
            }
          />
          <Detail.Metadata.Label title="Timestamp" text={formatTimestamp(entry.timestamp)} />
          <Detail.Metadata.Label title="Input Length" text={`${entry.inputLength} chars`} />
          <Detail.Metadata.Label title="Output Length" text={`${entry.prompt.length} chars`} />
          {entry.preset ? <Detail.Metadata.Label title="Preset" text={entry.preset} /> : null}
          {meta?.confidence != null ? (
            <Detail.Metadata.Label title="Saved confidence" text={`${Math.round(meta.confidence * 100)}%`} />
          ) : null}
          {meta?.clarifyingQuestions?.length ? (
            <Detail.Metadata.TagList title="Clarifying Questions">
              {meta.clarifyingQuestions.map((q, i) => (
                <Detail.Metadata.TagList.Item key={i} text={q} />
              ))}
            </Detail.Metadata.TagList>
          ) : null}
          {meta?.assumptions?.length ? (
            <Detail.Metadata.TagList title="Assumptions">
              {meta.assumptions.map((a, i) => (
                <Detail.Metadata.TagList.Item key={i} text={a} />
              ))}
            </Detail.Metadata.TagList>
          ) : null}
        </Detail.Metadata>
      }
    />
  );
}
