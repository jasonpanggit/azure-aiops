import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ScopeProvider } from "@/lib/scope-context";
import { buildChangeAssessment, buildChangeHistory } from "@/test/change-fixtures";
import PreDeploymentPage from "./page";

const api = vi.hoisted(() => ({
  sources: vi.fn(), assessments: vi.fn(), assess: vi.fn(), review: vi.fn(), query: "",
}));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(api.query) }));
vi.mock("@/lib/services", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/services")>(),
  predeployApi: api, networkApi: api,
}));
vi.mock("@/components/ui/CopilotInsights", () => ({ CopilotInsights: () => null }));
vi.mock("@/components/ui/CopilotDrawer", () => ({ CopilotDrawer: () => null }));
vi.mock("@/components/predeploy/BlastRadiusGraph", () => ({ default: () => null }));
const reference = { kind: "gap" as const, finding_id: "gap-a", reviewed_digest: "a".repeat(64) };
const scope = { subscription: ["sub-a", "sub-b"], region: ["eastus"] };
const linked = `network_kind=gap&network_finding=gap-a&network_digest=${reference.reviewed_digest}`;
const review = {
  ...reference, title: "Current Network gap", severity: "high", category: "inspection",
  detail: "Current source detail", recommendation: "Review the configuration.", resource_ids: [],
  basis: "configuration", flow_log_state: "not_ingested", source_observed_at: "", scope,
  policy_digest: "b".repeat(64), source_finding_digest: "c".repeat(64),
};

function reviewArtifact() {
  fireEvent.click(screen.getByRole("button", { name: "Inspect artifact locally" }));
  fireEvent.click(screen.getByRole("checkbox", { name: /I reviewed this artifact/ }));
}

describe("Predeployment exact Network attachment", () => {
  beforeEach(() => {
    vi.clearAllMocks(); api.query = linked;
    api.sources.mockResolvedValue({ data: { sources: ["terraform_plan"] } });
    api.assessments.mockResolvedValue({ data: [] });
    api.review.mockResolvedValue({ data: review });
    api.assess.mockRejectedValue(new Error("Fixture assessment unavailable"));
  });

  it("retries the source catalog without retrying failed assessment history", async () => {
    api.query = "";
    api.sources.mockRejectedValue(new Error("Catalog offline"));
    api.assessments.mockRejectedValue(new Error("History offline"));
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    expect(await screen.findByText("Change source catalog is unavailable")).toBeVisible();
    expect(await screen.findByText("Assessment history is unavailable")).toBeVisible();
    api.sources.mockResolvedValue({ data: { sources: ["terraform_plan"] } });
    vi.useFakeTimers();
    try {
      fireEvent.click(screen.getByRole("button", { name: "Retry change sources" }));
      await act(async () => { await vi.advanceTimersByTimeAsync(800); });
      expect(api.sources).toHaveBeenCalledTimes(2);
      expect(within(screen.getByLabelText("Change source")).getAllByRole("option")).toHaveLength(1);
      expect(screen.queryByText("Change source catalog is unavailable")).not.toBeInTheDocument();
      await act(async () => { await vi.advanceTimersByTimeAsync(800); });
      expect(screen.getByText("Assessment history is unavailable")).toBeVisible();
      expect(api.assessments).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("filters scoped assessment history after paging without refetching or showing an empty page", async () => {
    api.query = "";
    const history = buildChangeHistory().map((row, index) => ({
      ...row,
      risk_level: index >= 20 ? "low" : "high",
    }));
    api.assessments.mockResolvedValue({ data: history });
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);

    const section = await screen.findByRole("region", { name: "Recent assessments" });
    fireEvent.click(within(section).getByText("Browse recent assessments"));
    expect(api.assessments).toHaveBeenCalledWith(scope);
    expect(within(section).getByText("Recorded assessment 0")).toBeVisible();
    fireEvent.click(within(section).getByRole("button", { name: "Next page" }));
    expect(within(section).getByText("Recorded assessment 20")).toBeVisible();
    expect(within(section).queryByText("Recorded assessment 0")).not.toBeInTheDocument();

    fireEvent.change(within(section).getByRole("combobox", { name: "Filter by Risk" }), {
      target: { value: "high" },
    });
    expect(within(section).getByText("20 of 23 shown")).toBeVisible();
    expect(within(section).getByText("Recorded assessment 0")).toBeVisible();
    expect(within(section).queryByText("Recorded assessment 20")).not.toBeInTheDocument();
    expect(within(section).getByText("Showing 1–20 of 20 assessments")).toBeVisible();

    fireEvent.click(within(section).getByRole("button", { name: "Clear filters" }));
    expect(within(section).getByText("23 of 23 shown")).toBeVisible();
    expect(within(section).getByText("Recorded assessment 0")).toBeVisible();
    expect(api.assessments).toHaveBeenCalledTimes(1);
    expect(api.assess).not.toHaveBeenCalled();
  });

  it("requires an explicit attachment and keeps a separately entered artifact", async () => {
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    await screen.findByText(review.title);
    const artifact = screen.getByRole("textbox", { name: "Change artifact (JSON)" });
    expect(artifact).toHaveValue("");
    fireEvent.change(artifact, { target: { value: '{"resource_changes":[]}' } });
    reviewArtifact();
    expect(screen.getByRole("button", { name: "Assess impact" })).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox", { name: /Attach this exact Network finding context/ }));
    fireEvent.click(screen.getByRole("button", { name: "Assess impact" }));
    await screen.findByText("Assessment failed");
    expect(api.assess).toHaveBeenCalledWith("terraform_plan", { resource_changes: [] }, "", {
      scope, networkReview: reference, signal: expect.any(AbortSignal),
    });
    expect(screen.getByRole("button", { name: "Assess impact" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Reload exact Network evidence before retrying" }));
    await waitFor(() => expect(api.review).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("checkbox", { name: /Attach this exact Network finding context/ })).not.toBeChecked();
    expect(api.assess).toHaveBeenCalledTimes(1);
  });

  it("shows a successful attached assessment as qualified advice after local review", async () => {
    const selectedScope = { subscription: ["sub-layout"], region: ["australiaeast"] };
    const assessment = buildChangeAssessment();
    const resourceId = assessment.change.resource_changes[0].resource_id;
    const plan = {
      resource_changes: [{
        address: "azurerm_network_security_group.payments",
        mode: "managed", type: "azurerm_network_security_group", name: "payments",
        provider_name: "registry.terraform.io/hashicorp/azurerm",
        change: {
          actions: ["update"],
          before: { id: resourceId, security_rule: [] },
          after: { id: resourceId, security_rule: [{ name: "payments", priority: 100 }] },
          before_sensitive: false, after_sensitive: false,
        },
      }],
    };
    assessment.scope = selectedScope;
    assessment.network_review = { ...review, scope: selectedScope, resource_ids: [resourceId] };
    api.review.mockResolvedValue({ data: assessment.network_review });
    api.assess.mockResolvedValue({ data: assessment, evidence: [], warnings: [], scope: selectedScope });
    render(<ScopeProvider initialScope={selectedScope}><PreDeploymentPage /></ScopeProvider>);
    await screen.findByText(review.title);

    const artifact = screen.getByRole("textbox", { name: "Change artifact (JSON)" });
    const submit = screen.getByRole("button", { name: "Assess impact" });
    fireEvent.change(artifact, { target: { value: "{" } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect artifact locally" }));
    expect(screen.getByRole("alert")).toHaveTextContent("not valid JSON");
    expect(submit).toBeDisabled();
    expect(api.assess).not.toHaveBeenCalled();

    fireEvent.change(artifact, { target: { value: JSON.stringify(plan) } });
    reviewArtifact();
    expect(submit).toBeDisabled();
    expect(api.assess).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox", { name: /Attach this exact Network finding context/ }));
    fireEvent.click(submit);
    expect(await screen.findByRole("region", { name: "Recommendation" })).toBeVisible();
    expect(api.assess).toHaveBeenCalledWith("terraform_plan", plan, "", {
      scope: selectedScope, networkReview: reference, signal: expect.any(AbortSignal),
    });

    const recommendation = screen.getByRole("region", { name: "Recommendation" });
    expect(within(recommendation).getByText(/not authorization to deploy/)).toBeVisible();
    expect(within(recommendation).getByText("Validate traffic before deployment.")).toBeVisible();
    expect(within(recommendation).getByText("Network Owner")).toBeVisible();
    const unknowns = screen.getByRole("region", { name: "Confidence and unknowns" });
    expect(within(unknowns).getByText("Current traffic has not been observed.")).toBeVisible();
    expect(within(unknowns).getByText(/2 discovered resource/)).toBeVisible();
    const handoff = screen.getByText(/Network finding gap-a retained with assessment/);
    expect(handoff).toHaveTextContent(reference.reviewed_digest);
    expect(handoff).toHaveTextContent("Advisory context only; the artifact-to-finding relationship is not verified.");
    expect(api.assess).toHaveBeenCalledTimes(1);
  });

  it("blocks incomplete references without acquiring Network or silently dropping them", async () => {
    api.query = "network_kind=gap";
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    await screen.findByRole("alert");
    fireEvent.change(screen.getByRole("textbox", { name: "Change artifact (JSON)" }), { target: { value: "{}" } });
    expect(screen.getByRole("button", { name: "Assess impact" })).toBeDisabled();
    expect(api.review).not.toHaveBeenCalled();
    expect(api.assess).not.toHaveBeenCalled();
  });

  it("preserves unlinked review while sending its actual selected scope", async () => {
    api.query = "";
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    await waitFor(() => expect(api.assessments).toHaveBeenCalled());
    fireEvent.change(screen.getByRole("textbox", { name: "Change artifact (JSON)" }), { target: { value: "{}" } });
    reviewArtifact();
    fireEvent.click(screen.getByRole("button", { name: "Assess impact" }));
    await screen.findByText("Assessment failed");
    expect(api.assess).toHaveBeenCalledWith("terraform_plan", {}, "", { scope, signal: expect.any(AbortSignal) });
    expect(api.review).not.toHaveBeenCalled();
  });

  it("aborts late submissions and clears artifact/context on bookmark change", async () => {
    let reject: (reason: Error) => void = () => {};
    api.assess.mockReturnValueOnce(new Promise((_resolve, fail) => { reject = fail; }));
    const view = render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    await screen.findByText(review.title);
    fireEvent.change(screen.getByRole("textbox", { name: "Change artifact (JSON)" }), { target: { value: "{}" } });
    reviewArtifact();
    fireEvent.click(screen.getByRole("checkbox", { name: /Attach this exact Network finding context/ }));
    fireEvent.click(screen.getByRole("button", { name: "Assess impact" }));
    const signal: AbortSignal = api.assess.mock.calls[0][3].signal;
    api.query = "";
    view.rerender(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    expect(signal.aborted).toBe(true);
    expect(screen.getByRole("textbox", { name: "Change artifact (JSON)" })).toHaveValue("");
    await act(async () => reject(new Error("Old request failed")));
    expect(screen.queryByText("Assessment failed")).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("requires renewed local inspection and review after edits or source changes", async () => {
    api.query = "";
    api.sources.mockResolvedValue({ data: { sources: ["terraform_plan", "arm_diff"] } });
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    await screen.findByRole("option", { name: "ARM deployment diff" });
    const artifact = screen.getByRole("textbox", { name: "Change artifact (JSON)" });
    fireEvent.change(artifact, { target: { value: "{}" } });
    expect(screen.getByRole("button", { name: "Assess impact" })).toBeDisabled();
    reviewArtifact();
    expect(screen.getByRole("button", { name: "Assess impact" })).toBeEnabled();
    fireEvent.change(artifact, { target: { value: '{"resource_changes":[]}' } });
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    reviewArtifact();
    fireEvent.change(screen.getByRole("combobox", { name: "Change source" }), { target: { value: "arm_diff" } });
    expect(screen.getByRole("button", { name: "Assess impact" })).toBeDisabled();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(api.assess).not.toHaveBeenCalled();
  });

  it("blocks invalid roots and detected credentials without any assessment write", async () => {
    api.query = "";
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    const artifact = screen.getByRole("textbox", { name: "Change artifact (JSON)" });
    fireEvent.change(artifact, { target: { value: "[]" } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect artifact locally" }));
    expect(screen.getByRole("alert")).toHaveTextContent("must be a JSON object");
    fireEvent.change(artifact, { target: { value: '{"password":"fixture-private-value"}' } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect artifact locally" }));
    expect(screen.getByRole("button", { name: "Assess impact" })).toBeDisabled();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Redact detected values locally" }));
    expect(artifact).toHaveValue(JSON.stringify({ password: "[REDACTED]" }, null, 2));
    reviewArtifact();
    fireEvent.click(screen.getByRole("button", { name: "Assess impact" }));
    await screen.findByText("Assessment failed");
    expect(api.assess).toHaveBeenCalledWith("terraform_plan", { password: "[REDACTED]" }, "", { scope, signal: expect.any(AbortSignal) });
  });

  it("rejects oversized files and ignores a late file read after a newer paste", async () => {
    api.query = "";
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    const input = screen.getByLabelText("Choose a JSON artifact (maximum 2 MiB)");
    const oversized = new File([""], "large.json");
    Object.defineProperty(oversized, "size", { value: 2 * 1024 * 1024 + 1 });
    fireEvent.change(input, { target: { files: [oversized] } });
    expect(screen.getByRole("alert")).toHaveTextContent("2 MiB");
    let finish: (bytes: ArrayBuffer) => void = () => {};
    const file = new File([""], "plan.json");
    Object.defineProperty(file, "arrayBuffer", { value: () => new Promise<ArrayBuffer>(resolve => { finish = resolve; }) });
    fireEvent.change(input, { target: { files: [file] } });
    expect(screen.getByText("Reading local JSON file…")).toBeInTheDocument();
    const artifact = screen.getByRole("textbox", { name: "Change artifact (JSON)" });
    fireEvent.change(artifact, { target: { value: '{"new":"paste"}' } });
    await act(async () => finish(new TextEncoder().encode('{"old":"file"}').buffer));
    expect(artifact).toHaveValue('{"new":"paste"}');
    expect(api.assess).not.toHaveBeenCalled();
  });

  it("loads a local UTF-8 file without submitting and invalidates existing review", async () => {
    api.query = "";
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    const artifact = screen.getByRole("textbox", { name: "Change artifact (JSON)" });
    fireEvent.change(artifact, { target: { value: "{}" } });
    reviewArtifact();
    const file = new File([""], "plan.json");
    Object.defineProperty(file, "arrayBuffer", { value: async () => new TextEncoder().encode('{"resource_changes":[]}').buffer });
    fireEvent.change(screen.getByLabelText("Choose a JSON artifact (maximum 2 MiB)"), { target: { files: [file] } });
    await waitFor(() => expect(artifact).toHaveValue('{"resource_changes":[]}'));
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Assess impact" })).toBeDisabled();
    expect(api.assess).not.toHaveBeenCalled();
  });

  it("fails explicitly on invalid UTF-8 and never silently replaces the artifact", async () => {
    api.query = "";
    render(<ScopeProvider initialScope={scope}><PreDeploymentPage /></ScopeProvider>);
    const file = new File([""], "invalid.json");
    Object.defineProperty(file, "arrayBuffer", { value: async () => new Uint8Array([0xff]).buffer });
    fireEvent.change(screen.getByLabelText("Choose a JSON artifact (maximum 2 MiB)"), { target: { files: [file] } });
    await screen.findByText("Could not read UTF-8 JSON. Choose a valid JSON file again.");
    expect(screen.getByRole("button", { name: "Assess impact" })).toBeDisabled();
    expect(api.assess).not.toHaveBeenCalled();
  });
});
