import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ScopeProvider } from "@/lib/scope-context";
import { buildCostSignals } from "@/test/accountability-fixtures";

const mocks = vi.hoisted(() => ({
  finopsSummary: vi.fn(), finopsOpportunities: vi.fn(),
  finopsWaste: vi.fn(), finopsAttribution: vi.fn(),
}));
vi.mock("@/lib/services", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/services")>(), governanceApi: mocks,
}));
vi.mock("@/components/ui/CopilotInsights", () => ({
  CopilotInsights: () => <aside className="copilot-insights">Cost insight</aside>,
}));
import FinOpsPage from "./page";

const envelope = <T,>(data: T) => ({ data, evidence: [], warnings: [], scope: {} });

describe("FinOps presentation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    const signals = buildCostSignals();
    mocks.finopsSummary.mockResolvedValue(envelope(signals.summary));
    mocks.finopsOpportunities.mockResolvedValue(envelope({ opportunities: signals.opportunities, count: 23 }));
    mocks.finopsWaste.mockResolvedValue(envelope({ waste: signals.waste, count: 23 }));
    mocks.finopsAttribution.mockResolvedValue(envelope({ groups: signals.groups, count: 23 }));
  });

  it("keeps quantified and unquantified savings distinct with navigable paginated tasks", async () => {
    render(<ScopeProvider><FinOpsPage /></ScopeProvider>);
    const opportunities = await screen.findByRole("region", { name: "Savings opportunities" });
    expect(within(opportunities).getByText("Not quantified")).toBeVisible();
    expect(within(opportunities).getAllByRole("row")).toHaveLength(21);
    expect(screen.getByText("A forecast has not been returned for this scope.")).toBeVisible();
    expect(screen.getByText(/2026-09-01 to 2026-09-20 from Cost Management/)).toBeVisible();
    expect(opportunities.compareDocumentPosition(document.querySelector(".copilot-insights")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    for (const link of screen.getByRole("navigation", { name: "Cost sections" }).querySelectorAll("a")) {
      expect(document.querySelector(link.getAttribute("href")!)).toBeInTheDocument();
    }
    fireEvent.click(within(opportunities).getByRole("button", { name: "Next page" }));
    expect(within(opportunities).getAllByRole("row")).toHaveLength(4);
    const modes = screen.getByRole("group", { name: "Attribution dimension" });
    fireEvent.click(within(modes).getByRole("button", { name: "Owner" }));
    expect(within(modes).getByRole("button", { name: "Owner" })).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(mocks.finopsAttribution).toHaveBeenLastCalledWith("owner", {}));
  });

  it("shows attribution failure rather than a successful empty grouping and retries independently", async () => {
    mocks.finopsAttribution.mockRejectedValue(new Error("Attribution offline"));
    render(<ScopeProvider><FinOpsPage /></ScopeProvider>);
    expect(await screen.findByText("Attribution is unavailable")).toBeVisible();
    expect(screen.queryByText("No attributed savings")).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Savings opportunities" })).toBeVisible();
    mocks.finopsAttribution.mockResolvedValue(envelope({ groups: [], count: 0 }));
    fireEvent.click(screen.getByRole("button", { name: "Retry attribution" }));
    expect(await screen.findByText("No attributed savings")).toBeVisible();
    expect(mocks.finopsSummary).toHaveBeenCalledTimes(1);
  });
});
