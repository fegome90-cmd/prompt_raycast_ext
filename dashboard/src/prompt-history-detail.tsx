// dashboard/src/prompt-history-detail.tsx
import { Action, ActionPanel, Detail } from "@raycast/api";
import { formatTimestamp } from "./core/promptStorage";
import type { PromptEntry } from "./core/promptStorage";

export function PromptHistoryDetail({ entry }: { entry: PromptEntry }) {
  const meta = entry.meta;

  return (
    <Detail
      markdown={entry.prompt}
      actions={
        <ActionPanel>
          <Action.CopyToClipboard
            title="Copy Prompt"
            content={entry.prompt}
            shortcut={{ modifiers: ["cmd"], key: "c" }}
          />
        </ActionPanel>
      }
      metadata={
        <Detail.Metadata>
          <Detail.Metadata.Label title="Source" text={entry.source === "dspy" ? "DSPy" : "Ollama"} />
          <Detail.Metadata.Label title="Timestamp" text={formatTimestamp(entry.timestamp)} />
          <Detail.Metadata.Label title="Input Length" text={`${entry.inputLength} chars`} />
          <Detail.Metadata.Label title="Output Length" text={`${entry.prompt.length} chars`} />
          {entry.preset ? <Detail.Metadata.Label title="Preset" text={entry.preset} /> : null}
          {meta?.confidence != null ? (
            <Detail.Metadata.Label title="Confidence" text={`${Math.round(meta.confidence)}%`} />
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
