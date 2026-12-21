import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ScopeSelection } from "@/lib/scope";

const mocks = vi.hoisted(() => ({
  scope: {} as ScopeSelection,
  accessReview: vi.fn(),
  auditExport: vi.fn(),
  settings: vi.fn(),
}));
vi.mock("@/lib/scope-context", () => ({ useScope: () => ({ scope: mocks.scope }) }));
vi.mock("@/lib/services", () => ({
  governanceApi: {
    accessReviewKinds: async () => ({ data: { audiences: ["security"] } }),
    exportKinds: async () => ({ data: { kinds: ["identity"] } }),
    settings: mocks.settings,
    accessReview: mocks.accessReview,
    auditExport: mocks.auditExport,
  },
}));
vi.mock("@/lib/copilot/page-adapters", () => ({
  buildGovernanceCopilotContext: () => ({
    snapshot: {}, requestedScope: {}, starterQuestions: [],
  }),
}));
vi.mock("@/components/ui/CopilotInsights", () => ({ CopilotInsights: () => null }));
vi.mock("@/components/ui/CopilotDrawer", () => ({ CopilotDrawer: () => null }));

import GovernancePage from "./page";

async function downloadedJson(button: HTMLElement) {
  let blob: Blob | undefined;
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL(value: Blob | MediaSource) {
      blob = value as Blob;
      return "blob:test";
    }
    static revokeObjectURL() {}
  });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  fireEvent.click(button);
  expect(blob).toBeDefined();
  const text = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob!);
  });
  return JSON.parse(text);
}

describe("Governance pack scope continuity", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.scope = {};
    mocks.settings.mockResolvedValue({ data: { roles: [] }, evidence: [], warnings: [] });
  });

  it("does not publish a pack generated for a previous scope", async () => {
    let resolve!: (value: unknown) => void;
    mocks.accessReview.mockImplementationOnce(() => new Promise(value => { resolve = value; }));
    const view = render(<GovernancePage />);
    fireEvent.click(await screen.findByRole("button", { name: "Generate" }));
    mocks.scope = { subscription: ["sub-b"] };
    view.rerender(<GovernancePage />);
    await act(async () => { resolve({ data: { marker: "previous scope pack" } }); });
    expect(screen.queryByText("previous scope pack")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Generate" })).toBeEnabled();
  });

  it("shows qualifications and offers the unchanged response without changing the existing pack download", async () => {
    const pack = {
      audience: "security",
      coverage_note: "Only onboarded subscriptions are covered.",
      warnings: ["Pack warning"],
      provenance: { generated_at: "2026-12-01T10:00:00Z", warnings: ["Shared warning"] },
    };
    const response = {
      data: pack, warnings: ["Envelope warning", "Shared warning"],
      evidence: [{ source_engine: "identity_risk" }], scope: { subscription: ["sub-a"] },
    };
    mocks.accessReview.mockResolvedValue(response);
    const view = render(<GovernancePage />);
    await act(async () => {});
    fireEvent.click(await screen.findByRole("button", { name: "Generate" }));
    const region = await screen.findByRole("region", { name: "Security pack" });
    expect(within(region).getByText(/Generated 2026-12-01T10:00:00Z/)).toBeVisible();
    expect(within(region).getByText(pack.coverage_note)).toBeVisible();
    const alert = within(region).getByRole("alert");
    expect(alert).toHaveTextContent("Envelope warning");
    expect(alert).toHaveTextContent("Pack warning");
    expect(alert.textContent?.split("Shared warning")).toHaveLength(2);
    expect(within(region).getByText(/standalone pack does not include response metadata/i)).toBeVisible();
    expect(await downloadedJson(within(region).getByRole("button", { name: "Download JSON" }))).toEqual(pack);
    expect(await downloadedJson(within(region).getByRole("button", { name: "Download response envelope JSON" }))).toEqual(response);
    await act(async () => {
      mocks.scope = { subscription: ["sub-b"] };
      view.rerender(<GovernancePage />);
    });
    expect(screen.queryByRole("region", { name: "Security pack" })).not.toBeInTheDocument();
  });

  it("warns about malformed warning metadata while retaining the unchanged downloads", async () => {
    const response = { data: { audience: "security", provenance: { warnings: [null] } }, warnings: null, evidence: [] };
    mocks.accessReview.mockResolvedValue(response);
    render(<GovernancePage />);
    await act(async () => {});
    fireEvent.click(await screen.findByRole("button", { name: "Generate" }));
    const region = await screen.findByRole("region", { name: "Security pack" });
    expect(within(region).getByText("Pack warnings could not be interpreted")).toBeVisible();
    expect(within(region).getByText(/Generated at an unreported time/)).toBeVisible();
    expect(await downloadedJson(within(region).getByRole("button", { name: "Download JSON" }))).toEqual(response.data);
    expect(await downloadedJson(within(region).getByRole("button", { name: "Download response envelope JSON" }))).toEqual(response);
  });

  it("preserves audit export metadata and clears the previous response after a failed regeneration", async () => {
    const response = {
      data: { kind: "identity", provenance: { warnings: ["Source unavailable"] } },
      warnings: [], evidence: [], scope: {},
    };
    mocks.auditExport.mockResolvedValueOnce(response).mockRejectedValueOnce(new Error("Export failed"));
    render(<GovernancePage />);
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "Audit evidence" }));
    fireEvent.click(await screen.findByRole("button", { name: "Generate" }));
    const region = await screen.findByRole("region", { name: "Identity pack" });
    expect(within(region).getByRole("alert")).toHaveTextContent("Source unavailable");
    expect(await downloadedJson(within(region).getByRole("button", { name: "Download response envelope JSON" }))).toEqual(response);
    fireEvent.click(screen.getByRole("button", { name: "Generate" }));
    expect(await screen.findByText("Export failed")).toBeVisible();
    expect(screen.queryByRole("region", { name: "Identity pack" })).not.toBeInTheDocument();
  });
});
