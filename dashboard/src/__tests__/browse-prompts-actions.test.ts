import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { Action, Detail, List, getPreferenceValues } from "@raycast/api";
import Command from "../browse-prompts";
import { CATEGORY_NAMES, literalPreview } from "../core/privatePromptCatalog";

vi.mock("react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react") & { default?: typeof import("react") }>();
  const defaultExport = actual.default ?? actual;
  return { ...actual, default: { ...defaultExport, useState: vi.fn(), useEffect: vi.fn() } };
});
vi.mock("@raycast/api", () => {
  const Action = Object.assign(() => null, {
    CopyToClipboard: () => null,
    Paste: () => null,
    Push: () => null,
  });
  const List = Object.assign(() => null, {
    Item: () => null,
    Section: () => null,
    EmptyView: () => null,
  });
  return {
    Action,
    List,
    Detail: () => null,
    ActionPanel: Object.assign(() => null, { Section: () => null }),
    getPreferenceValues: vi.fn(),
    openCommandPreferences: vi.fn(),
  };
});
const file = "/synthetic/catalog.provenance.json";
const pin = "a".repeat(64);
const body = "  café 🧪\n```text\nsynthetic only\n```\n ";
const categories = CATEGORY_NAMES.map((name, index) => ({ id: String(index), name, order: index }));
const prompts = categories.map((category) => ({
  id: "test-" + category.id,
  title: "Synthetic " + category.name,
  description: "fixture",
  body: body + category.id,
  categoryId: category.id,
}));
const catalog = { categories, prompts, catalogSha256: "b".repeat(64) };
type Element = React.ReactElement<Record<string, unknown>>;
function element(node: unknown): Element {
  if (!React.isValidElement(node)) throw new Error("Expected element");
  return node as Element;
}
function findAction(node: unknown, title: string): Element | undefined {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findAction(child, title);
      if (found) return found;
    }
    return undefined;
  }
  if (!React.isValidElement(node)) return undefined;
  const item = node as Element;
  if (item.props.title === title) return item;
  return findAction(item.props.children, title) ?? findAction(item.props.actions, title);
}
function sections(view: Element): Element[] {
  return React.Children.toArray(view.props.children as React.ReactNode)
    .filter((x) => React.isValidElement(x) && x.type === List.Section)
    .map(element);
}
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getPreferenceValues).mockReturnValue({ catalogProvenanceFile: file, catalogProvenanceSha256: pin });
  (React.useState as unknown as ReturnType<typeof vi.fn>).mockImplementation((initial: unknown) => [
    initial === 0 ? 0 : { key: JSON.stringify([file, pin, 0]), catalog },
    vi.fn(),
  ]);
});

describe("Browse Prompts display and literal actions (synthetic only)", () => {
  it("renders six named categories and exact Copy/Paste from list and preview, without automatic model calls", () => {
    const view = element(Command());
    expect(view.props.navigationTitle).toBe("Browse Prompts (Provisional)");
    const rows = sections(view);
    expect(rows.map((row) => row.props.title)).toEqual(CATEGORY_NAMES);
    for (let i = 0; i < rows.length; i++) {
      const items = React.Children.toArray(rows[i].props.children as React.ReactNode).map(element);
      expect(items).toHaveLength(1);
      const item = items[0];
      const push = findAction(item.props.actions, "Preview Prompt");
      expect(push?.type).toBe(Action.Push);
      const target = element(push?.props.target);
      const preview = element((target.type as (args: object) => unknown)(target.props));
      expect(preview.type).toBe(Detail);
      expect(preview.props.markdown).toBe(literalPreview(prompts[i].body));
      for (const rendered of [item, preview]) {
        const copy = findAction(rendered.props.actions, "Copy Prompt");
        const paste = findAction(rendered.props.actions, "Paste Prompt");
        expect(copy?.type).toBe(Action.CopyToClipboard);
        expect(paste?.type).toBe(Action.Paste);
        expect(copy?.props.content).toBe(prompts[i].body);
        expect(paste?.props.content).toBe(prompts[i].body);
      }
    }
  });

  it("does not display old prompts when configuration changes or is absent", () => {
    vi.mocked(getPreferenceValues).mockReturnValue({});
    const view = element(Command());
    expect(sections(view)).toHaveLength(0);
    expect(
      React.Children.toArray(view.props.children as React.ReactNode).filter(
        (x) => React.isValidElement(x) && x.type === List.EmptyView,
      ),
    ).toHaveLength(1);
  });
});
