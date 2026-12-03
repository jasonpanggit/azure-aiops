import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ScopeProvider } from "@/lib/scope-context";
import { buildChangeAssessment, buildChangeHistory } from "@/test/change-fixtures";

const { sources, assessments, assess } = vi.hoisted(() => ({
  sources: vi.fn(), assessments: vi.fn(), assess: vi.fn(),
}));
vi.mock("@/lib/services", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/services")>(),
  predeployApi: { sources, assessments, assess },
}));
vi.mock("@/components/predeploy/BlastRadiusGraph", () => ({ default: () => <div>Blast radius graph</div> }));
vi.mock("@/components/ui/CopilotInsights", () => ({
  CopilotInsights: () => <aside className="copilot-insights">Advisory insight</aside>,
}));
import PreDeploymentPage from "./page";

const envelope = <T,>(data: T) => ({ data, evidence: [], warnings: [], scope: {} });

describe("Predeploy presentation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sources.mockResolvedValue(envelope({ sources: ["terraform_plan", "bicep_what_if"] }));
    assessments.mockResolvedValue(envelope({ assessments: buildChangeHistory(), count: 23 }));
    assess.mockResolvedValue(envelope(buildChangeAssessment()));
  });

  it("retains validation and assessment payloads with navigable, qualified results", async () => {
    render(<ScopeProvider><PreDeploymentPage /></ScopeProvider>);
    const submit = screen.getByRole("button", { name: "Assess impact" });
    expect(submit).toHaveClass("button-primary");
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Change artifact (JSON)"), { target: { value: "{" } });
    fireEvent.click(submit);
    expect(screen.getByText(/artifact is not valid JSON/)).toBeVisible();
    expect(assess).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Change artifact (JSON)"), { target: { value: '{"resource_changes":[]}' } });
    fireEvent.click(submit);
    expect(await screen.findByRole("region", { name: "Recommendation" })).toBeVisible();
    expect(assess).toHaveBeenCalledWith("terraform_plan", { resource_changes: [] });
    const unknowns = screen.getByRole("region", { name: "Confidence and unknowns" });
    const evidence = screen.getByRole("region", { name: "Risk evidence" });
    expect(unknowns.compareDocumentPosition(evidence) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(unknowns).getByText("Current traffic has not been observed.")).toBeVisible();
    expect(within(unknowns).getByText(/2 discovered resource/)).toBeVisible();
    expect(screen.getByText("Validate traffic before deployment.")).toBeVisible();
    expect(screen.getByText("Network Owner")).toBeVisible();
    for (const link of screen.getByRole("navigation", { name: "Assessment sections" }).querySelectorAll("a")) {
      expect(document.querySelector(link.getAttribute("href")!)).toBeInTheDocument();
    }
    const history = screen.getByRole("region", { name: "Recent assessments" });
    expect(history.compareDocumentPosition(document.querySelector(".copilot-insights")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const disclosure = within(history).getByText("Browse recent assessments");
    expect(disclosure.closest("details")).not.toHaveAttribute("open");
    fireEvent.click(disclosure);
    expect(within(history).getAllByRole("row")).toHaveLength(21);
    fireEvent.click(within(history).getByRole("button", { name: "Next page" }));
    expect(within(history).getAllByRole("row")).toHaveLength(4);
  });

  it("shows independent history/source failures and retries only the source catalog", async () => {
    sources.mockRejectedValue(new Error("Catalog offline"));
    assessments.mockRejectedValue(new Error("History offline"));
    render(<ScopeProvider><PreDeploymentPage /></ScopeProvider>);
    expect(await screen.findByText("Change source catalog is unavailable")).toBeVisible();
    expect(await screen.findByText("Assessment history is unavailable")).toBeVisible();
    sources.mockResolvedValue(envelope({ sources: ["terraform_plan"] }));
    fireEvent.click(screen.getByRole("button", { name: "Retry change sources" }));
    await waitFor(() => expect(sources).toHaveBeenCalledTimes(2));
    expect(assessments).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Change source catalog is unavailable")).not.toBeInTheDocument();
  });
});
