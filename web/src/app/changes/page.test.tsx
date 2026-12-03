import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ScopeProvider } from "@/lib/scope-context";
import { buildChangeReport } from "@/test/change-fixtures";

const { incidents } = vi.hoisted(() => ({ incidents: vi.fn() }));
vi.mock("@/lib/services", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/services")>(),
  operationsApi: { incidents },
}));
vi.mock("@/components/ui/CopilotInsights", () => ({
  CopilotInsights: () => <aside className="copilot-insights">Advisory insight</aside>,
}));
import ChangesPage from "./page";

describe("Changes presentation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    incidents.mockResolvedValue({ data: buildChangeReport(), evidence: [], warnings: ["Cause is unconfirmed."], scope: {} });
  });

  it("puts a paginated source-qualified stream before one insight", async () => {
    render(<ScopeProvider><ChangesPage /></ScopeProvider>);
    const stream = await screen.findByRole("region", { name: "Observed changes" });
    expect(await within(stream).findByText("Observed payments change 0")).toBeVisible();
    expect(within(stream).getAllByText("Temporal proximity only")).toHaveLength(20);
    expect(within(stream).getByText("Evidence unavailable from source")).toBeVisible();
    expect(within(stream).getByText("Source link unavailable")).toBeVisible();
    expect(within(stream).getAllByRole("link", { name: "Payments latency investigation" })[0]).toHaveAttribute("href", "/situations/INC-layout");
    expect(within(stream).getAllByRole("link", { name: "Open source record" })[0]).toHaveAttribute("href", "https://example.test/activity/1");
    expect(screen.getByText("Cause is unconfirmed.")).toBeVisible();
    expect(stream.compareDocumentPosition(document.querySelector(".copilot-insights")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(within(stream).getByRole("button", { name: "Next page" }));
    expect(within(stream).getAllByText("Temporal proximity only")).toHaveLength(3);
    expect(within(stream).getByText("Observed payments change 22")).toBeVisible();
  });

  it("keeps the named destination and unavailability distinct from an empty stream", async () => {
    incidents.mockRejectedValue(new Error("Incident source offline"));
    render(<ScopeProvider><ChangesPage /></ScopeProvider>);
    const stream = screen.getByRole("region", { name: "Observed changes" });
    expect(await within(stream).findByText("Change intelligence is unavailable")).toBeVisible();
    expect(within(stream).queryByText("No correlated changes")).not.toBeInTheDocument();
  });
});
