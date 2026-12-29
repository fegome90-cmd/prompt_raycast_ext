import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { Action, Detail } from "@raycast/api";
import Command from "../prompt-history";
import { ToastHelper } from "../core/design/toast";
import { literalPreview } from "../core/privatePromptCatalog";
import type { PromptEntry } from "../core/promptStorage";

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
    Style: { Destructive: "destructive" },
  });
  const Item = Object.assign(() => null, { Detail: () => null });
  const List = Object.assign(() => null, { Item, EmptyView: () => null });
  const ActionPanel = Object.assign(() => null, { Section: () => null });
  const TagList = Object.assign(() => null, { Item: () => null });
  const Metadata = Object.assign(() => null, { Label: () => null, TagList });
  const Detail = Object.assign(() => null, { Metadata });
  return { Action, List, ActionPanel, Detail };
});

vi.mock("../core/promptStorage", () => ({
  getPromptHistory: vi.fn(),
  formatTimestamp: () => "Just now",
  clearHistory: vi.fn(),
}));

vi.mock("../core/design/toast", () => ({
  ToastHelper: { success: vi.fn(), error: vi.fn() },
}));

const embeddedFence = String.fromCharCode(96).repeat(4);
const prompt =
  "  Texto sintético: café, e\u0301 y 🧪\n" +
  embeddedFence +
  "markdown\n# raw *prompt*\n" +
  embeddedFence +
  "\n  fin con espacios  \n";
const entry: PromptEntry = {
  id: "synthetic-history-1",
  timestamp: 1700000000000,
  source: "dspy",
  prompt,
  inputLength: 20,
  meta: {
    confidence: 0,
    clarifyingQuestions: ["¿Pregunta?"],
    assumptions: ["No abrir [enlace](https://example.invalid)"],
  },
  preset: "structured",
};

type Element = React.ReactElement<Record<string, unknown>>;

function element(node: unknown): Element {
  if (!React.isValidElement(node)) throw new Error("Expected React element");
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

function historyItem(): Element {
  const root = element(Command());
  const list = element(root.props.children);
  const rendered = element((list.type as (props: object) => unknown)(list.props));
  const children = React.Children.toArray(rendered.props.children as React.ReactNode);
  expect(children).toHaveLength(1);
  return element(children[0]);
}

function detailView(item: Element): Element {
  const action = findAction(item.props.actions, "View Details");
  expect(action?.type).toBe(Action.Push);
  const target = element(action?.props.target);
  return element((target.type as (props: object) => unknown)(target.props));
}

beforeEach(() => {
  vi.clearAllMocks();
  (React.useState as unknown as ReturnType<typeof vi.fn>).mockImplementation((initial: unknown) => [
    Array.isArray(initial) ? [entry] : initial === true ? false : initial,
    vi.fn(),
  ]);
});

describe("Prompt History saved text actions", () => {
  it("opens an actual native Detail view instead of a copy-success-only toast", () => {
    const detail = detailView(historyItem());
    expect(detail.type).toBe(Detail);
    expect(detail.props.markdown).toContain(prompt);
    expect(ToastHelper.success).not.toHaveBeenCalled();
  });

  it("copies and pastes the saved text byte-for-byte from both views", () => {
    const item = historyItem();
    for (const view of [item, detailView(item)]) {
      const copy = findAction(view.props.actions, "Copy Prompt");
      expect(copy?.type).toBe(Action.CopyToClipboard);
      expect(copy?.props.content).toBe(prompt);
      const paste = findAction(view.props.actions, "Paste Prompt");
      expect(paste?.type).toBe(Action.Paste);
      expect(paste?.props.content).toBe(prompt);
    }
  });

  it("renders literal prompts with a fence longer than embedded code fences", () => {
    const detail = detailView(historyItem());
    const fence = String.fromCharCode(96).repeat(5);
    expect(detail.props.markdown).toBe(literalPreview(prompt));
    expect(detail.props.markdown).toBe(fence + "text\n" + prompt + fence);
    expect(findAction(detail.props.metadata, "Source")?.props.text).toBe("Backend (mode not recorded)");
    expect(findAction(detail.props.metadata, "Saved confidence")?.props.text).toBe("0%");
    expect((historyItem().props.accessories as Array<{ text?: string }>).some((x) => x.text === "0%")).toBe(true);
    expect(findAction(detail.props.metadata, "Clarifying Questions")).toBeDefined();
    expect(findAction(detail.props.metadata, "Assumptions")).toBeDefined();
  });
});
