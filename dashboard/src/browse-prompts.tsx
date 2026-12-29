import { Action, ActionPanel, Detail, getPreferenceValues, List, openCommandPreferences } from "@raycast/api";
import React from "react";
import { literalPreview, readPrivateCatalog } from "./core/privatePromptCatalog";
import type { PrivateCatalog, PrivatePrompt } from "./core/privatePromptCatalog";

type CatalogPreferences = { catalogProvenanceFile?: string; catalogProvenanceSha256?: string };
type LoadResult = { key: string; catalog: PrivateCatalog | null };

function PromptPreview({ prompt }: { prompt: PrivatePrompt }) {
  return (
    <Detail
      navigationTitle={prompt.title}
      markdown={literalPreview(prompt.body)}
      actions={
        <ActionPanel>
          <Action.CopyToClipboard title="Copy Prompt" content={prompt.body} />
          <Action.Paste title="Paste Prompt" content={prompt.body} />
        </ActionPanel>
      }
    />
  );
}

export default function Command() {
  const { catalogProvenanceFile = "", catalogProvenanceSha256 = "" } = getPreferenceValues<CatalogPreferences>();
  const [refresh, setRefresh] = React.useState(0);
  const [result, setResult] = React.useState<LoadResult | null>(null);
  const configured = Boolean(catalogProvenanceFile && catalogProvenanceSha256);
  const key = JSON.stringify([catalogProvenanceFile, catalogProvenanceSha256, refresh]);

  React.useEffect(() => {
    if (!configured) return;
    let active = true;
    readPrivateCatalog(catalogProvenanceFile, catalogProvenanceSha256).then(
      (catalog) => {
        if (active) setResult({ key, catalog });
      },
      () => {
        if (active) setResult({ key, catalog: null });
      },
    );
    return () => {
      active = false;
    };
  }, [configured, key, catalogProvenanceFile, catalogProvenanceSha256]);

  // A changed preference or explicit reload invalidates the old view immediately.
  const current = configured && result?.key === key ? result : null;
  const loading = configured && current === null;
  const loaded = current?.catalog ?? null;
  const reload = () => setRefresh((n) => n + 1);

  return (
    <List
      navigationTitle={loaded ? "Browse Prompts (Provisional)" : "Browse Prompts"}
      searchBarPlaceholder="Search saved prompts"
      isLoading={loading}
      actions={
        <ActionPanel>
          <Action title="Open Catalog Preferences" onAction={openCommandPreferences} />
          <Action title="Reload Catalog" onAction={reload} />
        </ActionPanel>
      }
    >
      {!loading && !loaded && (
        <List.EmptyView
          icon="📋"
          title={configured ? "Catalog Not Verified" : "Choose Your Private Catalog"}
          description={
            configured
              ? "Check the provenance file, its SHA-256, and the matching catalog beside it. No old catalog was loaded."
              : "Extract the private catalog bundle and select its provenance JSON and approved SHA-256 in Preferences."
          }
        />
      )}
      {loaded &&
        loaded.categories.map((category) => (
          <List.Section key={category.id} title={category.name}>
            {loaded.prompts
              .filter((prompt) => prompt.categoryId === category.id)
              .map((prompt) => (
                <List.Item
                  key={prompt.id}
                  title={prompt.title}
                  subtitle={prompt.description}
                  keywords={[category.name, prompt.description]}
                  actions={
                    <ActionPanel>
                      <Action.Push title="Preview Prompt" target={<PromptPreview prompt={prompt} />} />
                      <Action.CopyToClipboard
                        title="Copy Prompt"
                        content={prompt.body}
                        shortcut={{ modifiers: ["cmd"], key: "c" }}
                      />
                      <Action.Paste title="Paste Prompt" content={prompt.body} />
                      <ActionPanel.Section>
                        <Action title="Reload Catalog" onAction={reload} />
                        <Action title="Open Catalog Preferences" onAction={openCommandPreferences} />
                      </ActionPanel.Section>
                    </ActionPanel>
                  }
                />
              ))}
          </List.Section>
        ))}
    </List>
  );
}
