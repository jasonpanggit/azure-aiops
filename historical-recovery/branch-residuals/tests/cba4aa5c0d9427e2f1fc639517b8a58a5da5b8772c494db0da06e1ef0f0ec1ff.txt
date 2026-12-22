import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ScopeProvider } from "@/lib/scope-context";
import { buildEnterpriseSettings, buildEvidencePack } from "@/test/accountability-fixtures";

const mocks = vi.hoisted(() => ({
  accessReviewKinds: vi.fn(), exportKinds: vi.fn(), settings: vi.fn(),
  accessReview: vi.fn(), auditExport: vi.fn(), updateSettings: vi.fn(),
}));
vi.mock("@/lib/services", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/services")>(), governanceApi: mocks,
}));
vi.mock("@/components/ui/CopilotInsights", () => ({
  CopilotInsights: () => <aside className="copilot-insights">Governance insight</aside>,
}));
import GovernancePage from "./page";

const envelope = <T,>(data: T) => ({ data, evidence: [], warnings: [], scope: {} });

describe("Governance presentation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.accessReviewKinds.mockResolvedValue(envelope({ audiences: ["executive"] }));
    mocks.exportKinds.mockResolvedValue(envelope({ kinds: ["identity"] }));
    mocks.settings.mockResolvedValue(envelope(buildEnterpriseSettings()));
    mocks.accessReview.mockResolvedValue(envelope(buildEvidencePack()));
    mocks.auditExport.mockResolvedValue(envelope(buildEvidencePack("identity")));
    mocks.updateSettings.mockResolvedValue(envelope(buildEnterpriseSettings()));
  });

  it("keeps pack qualifications outside the JSON disclosure and generation non-AI", async () => {
    render(<ScopeProvider><GovernancePage /></ScopeProvider>);
    const generate = await screen.findByRole("button", { name: "Generate" });
    expect(generate).toHaveClass("button-primary");
    expect(generate).not.toHaveClass("button-ai");
    fireEvent.click(generate);
    const pack = await screen.findByRole("region", { name: "Executive pack" });
    expect(within(pack).getByText("This pack excludes assignments outside the authorized subscription.", { exact: true })).toBeVisible();
    expect(within(pack).getByText("Inspect generated JSON").closest("details")).not.toHaveAttribute("open");
    expect(within(pack).getByRole("button", { name: "Download JSON" })).toHaveClass("button-secondary");
    expect(mocks.accessReview).toHaveBeenCalledWith("executive", {});
    expect(pack.compareDocumentPosition(document.querySelector(".copilot-insights")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const views = screen.getByRole("group", { name: "Governance section" });
    fireEvent.click(within(views).getByRole("button", { name: "Audit evidence" }));
    expect(within(views).getByRole("button", { name: "Audit evidence" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("region", { name: "Audit evidence" })).toHaveAttribute("id", "governance-task");
  });

  it("preserves explicit policy edits and the complete save payload", async () => {
    render(<ScopeProvider><GovernancePage /></ScopeProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Administration" }));
    const reviewDays = await screen.findByRole("spinbutton", { name: "Review Days" });
    expect(reviewDays).toHaveClass("form-control");
    fireEvent.change(reviewDays, { target: { value: "45" } });
    const save = screen.getByRole("button", { name: "Save policy settings" });
    expect(save).toHaveClass("button-primary");
    expect(mocks.updateSettings).not.toHaveBeenCalled();
    fireEvent.click(save);
    await waitFor(() => expect(mocks.updateSettings).toHaveBeenCalledWith({
      onboarding_policy: { require_owner: true, review_days: 45 },
      architecture_policy: { require_review: true }, vulnerability_policy: { exception_days: 7 },
      agent_policy: { allow_execution: false }, retention_policy: { retention_days: 365 },
    }));
    expect(await screen.findByText("Policy settings saved.")).toBeVisible();
  });
});
