import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CopilotPageSnapshot } from "@/lib/types";
import { TopologyInsights } from "./TopologyInsights";

const { investigateContext } = vi.hoisted(() => ({
  investigateContext: vi.fn(),
}));

vi.mock("@/lib/services", async () => {
  const actual = await vi.importActual<typeof import("@/lib/services")>(
    "@/lib/services",
  );
  return {
    ...actual,
    copilotApi: {
      ...actual.copilotApi,
      investigateContext,
    },
  };
});

const snapshot: CopilotPageSnapshot = {
  version: "1",
  page_kind: "network",
  page_id: "network-topology",
  selected_resources: [],
  filters: { tab: ["topology"] },
  freshness: [],
  scope: { declared: {}, authorized: true },
  evidence: [{
    evidence_id: "network:visible:0",
    section: "network",
    status: "ok",
    data: { hub_count: 1 },
  }],
  question: "default",
  rechecks: [],
};

describe("TopologyInsights", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("surfaces grounded Foundry narration for the selected topology subject", async () => {
    investigateContext.mockResolvedValue({
      data: {
        findings: [],
        tool_calls: [],
        synthesis_mode: "foundry",
        synthesis_agent: "Operations Copilot",
        synthesis: {
          mode: "foundry",
          narration: "Hub A concentrates three spoke dependencies and one inspection risk.",
        },
        warnings: [],
      },
      evidence: [],
      warnings: [],
    });

    render(
      <TopologyInsights
        snapshot={snapshot}
        selectedSubject={{
          label: "Hub A",
          kind: "node",
          resourceId: "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/hub-a",
        }}
        onOpenCopilot={vi.fn()}
      />,
    );

    expect(
      await screen.findByText(
        "Hub A concentrates three spoke dependencies and one inspection risk.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Grounded LLM insight")).toBeInTheDocument();
    expect(investigateContext).toHaveBeenCalledWith(
      expect.objectContaining({
        question: expect.stringContaining("selected topology node Hub A"),
      }),
    );
  });

  it("shows an explicit evidence-only fallback and refreshes on demand", async () => {
    investigateContext.mockResolvedValue({
      data: {
        findings: [{
          summary: "The scoped topology has two unhealthy peerings.",
        }],
        tool_calls: [],
        synthesis_mode: "deterministic",
        synthesis_agent: "",
        synthesis: null,
        warnings: ["Foundry narration unavailable"],
      },
      evidence: [],
      warnings: [],
    });

    render(
      <TopologyInsights
        snapshot={snapshot}
        onOpenCopilot={vi.fn()}
      />,
    );

    expect(
      await screen.findByText("The scoped topology has two unhealthy peerings."),
    ).toBeInTheDocument();
    expect(screen.getByText("Evidence-only fallback")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Refresh insights" }));
    await waitFor(() => expect(investigateContext).toHaveBeenCalledTimes(2));
  });
});
