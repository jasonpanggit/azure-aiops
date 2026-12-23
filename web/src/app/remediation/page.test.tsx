import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";

import { ScopeProvider, useScope } from "@/lib/scope-context";
import { SCOPE_DIMENSIONS, type ScopeSelection } from "@/lib/scope";
import {
  buildRemediationEvidenceExport,
  validateRemediationEvidenceReview,
} from "@/lib/remediation-evidence";
import type { RemediationExecution, RemediationWorkflow } from "@/lib/services";

const {
  abandon,
  acceptRisk,
  approve,
  approveProviderReview,
  cancel,
  createExposureHandoff,
  execute,
  execution,
  exposureHandoffs,
  remediationPlans,
  retry,
  searchParams,
  supersede,
  workflow,
} = vi.hoisted(() => ({
  abandon: vi.fn(),
  acceptRisk: vi.fn(),
  approve: vi.fn(),
  approveProviderReview: vi.fn(),
  cancel: vi.fn(),
  createExposureHandoff: vi.fn(),
  execute: vi.fn(),
  execution: vi.fn(),
  exposureHandoffs: vi.fn(),
  remediationPlans: vi.fn(),
  retry: vi.fn(),
  searchParams: { current: new URLSearchParams() },
  supersede: vi.fn(),
  workflow: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useSearchParams: () => searchParams.current,
}));

vi.mock("@/lib/services", async () => {
  const actual = await vi.importActual<typeof import("@/lib/services")>("@/lib/services");
  return {
    ...actual,
    operationsApi: { remediationPlans },
    remediationApi: {
      abandon,
      approve,
      approveProviderReview,
      cancel,
      createExposureHandoff,
      execute,
      execution,
      exposureHandoffs,
      retry,
      supersede,
      workflow,
    },
    vulnerabilityApi: { acceptRisk },
  };
});

import RemediationPage from "./page";
import { usePollingBackoff } from "./polling";
import { ApiError } from "@/lib/types";

const TARGET = "/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-payroll";
const OTHER_TARGET = "/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-other";
const PRIVATE_ENDPOINT_TARGET = "/subscriptions/sub-1/resourceGroups/rg-network/providers/Microsoft.Network/privateEndpoints/cosmos-pe";

const envelope = <T,>(data: T) => ({
  data,
  evidence: [{
    source_engine: "ARG",
    source_table: "securityresources",
    timestamp: "2026-09-03T00:00:00Z",
    confidence: "high",
    freshness: "fresh",
  }],
  scope: {},
  knowledge_version: "graph-1",
});

function executionRecord(overrides: Record<string, unknown> = {}) {
  return {
    execution_id: "RME-1",
    plan_id: "plan-1",
    status: "running",
    requested_by: "operator@example.com",
    approved_by: "approver@example.com",
    created_at: "2026-09-03T00:00:00Z",
    updated_at: "2026-09-03T00:01:00Z",
    provider_job_id: "arm-job-1",
    message: "Accepted; verification pending",
    attempt_count: 1,
    rollback_guidance: ["Restore the last known-good image"],
    verified_state: "InProgress",
    failure_details: "",
    outcome: "",
    execution_snapshot: {
      target_id: TARGET,
      patch_ids: ["KB600001"],
      target_kind: "Azure VM",
      operation: "install_patches",
      action_version: "version-1",
      snapshot_hash: "snapshot-hash-1",
    },
    attempts: [{
      attempt_number: 1,
      status: "running",
      actor: "operator@example.com",
      transitions: [{
        sequence: 1,
        status: "running",
        actor: "operator@example.com",
        timestamp: "2026-09-03T00:01:00Z",
        message: "Provider accepted the operation",
      }],
    }],
    history: [],
    retryable: false,
    cancellable: false,
    remaining_attempts: 2,
    ineligibility_reason: "provider_not_cancellable",
    ...overrides,
  };
}

function workflowFixture(overrides: Record<string, unknown> = {}) {
  const execution = overrides.execution ?? null;
  return {
    plan: {
      plan_id: "plan-1",
      action_id: "controlled-patch-recovery",
      action_version: "version-1",
      title: "Patch payroll database",
      status: "Draft - Approval Required",
      resource: { id: TARGET, name: "vm-payroll" },
      business_service: "Payroll",
      risk_assessment: { overall_risk: { level: "high" } },
      remediation_context: { target_id: TARGET, cve_ids: ["CVE-2026-0001"], patch_ids: ["KB600001", "KB600002"] },
      dependencies: { affected_services: ["Payroll"] },
      rollback_plan: { rollback_actions: ["Restore the last known-good image"] },
      executable: Boolean(overrides.approvalCurrent),
      ineligibility_reason: overrides.approvalCurrent ? "" : "not_approved",
    },
    action: {
      action_id: "controlled-patch-recovery",
      family: "patch",
      executable: true,
      manual_review_reason: "",
      can_operate: overrides.canOperate ?? true,
    },
    preview: {
      target: { resource: { id: TARGET }, resource_key: TARGET },
      operation: "install_patches",
      preconditions: ["Backup verified"],
      expected_effect: { risk: "reduced" },
      collateral_impact: { reboot: "possible" },
      execution_snapshot: {
        target_id: TARGET,
        patch_ids: ["KB600001"],
        available_patches: overrides.availablePatches ?? [
          { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
        ],
        target_kind: "Azure VM",
        operation: "install_patches",
        action_version: "version-1",
        snapshot_hash: "snapshot-hash-1",
      },
      executable: Boolean(overrides.approvalCurrent),
      ineligibility_reason: overrides.approvalCurrent ? "" : "not_approved",
    },
    preview_error: "",
    business_decision: {
      disposition: "schedule",
      business_impact: { status: "known", service: "Payroll" },
      cost_of_action: "15 minute maintenance window",
      cost_of_inaction: "Continued critical exposure",
      review_requirements: [],
      unknowns: [],
      urgency_rationale: { evidence_citations: ["assessment:assessment-1"] },
    },
    approval: {
      requirements: overrides.approvalRequirements ?? [
        {
          policy_id: "change-control",
          role: "Change Manager",
          stage: "Planning",
          satisfied: Boolean(overrides.approvalCurrent),
          unmet_reason: overrides.approvalCurrent ? undefined : "pending",
          approval_evidence_required: ["Plan evidence reviewed"],
        },
      ],
      decisions: overrides.approvalCurrent ? [{ decision: "approved", approver: "approver@example.com", decided_at: "2026-09-03T00:00:00Z", execution_snapshot: { snapshot_hash: "snapshot-hash-1" }, self_approved: false }] : [],
      latest: overrides.approvalCurrent ? { decision: "approved", approver: "approver@example.com", decided_at: "2026-09-03T00:00:00Z", execution_snapshot: { snapshot_hash: "snapshot-hash-1" }, self_approved: false } : null,
      current: Boolean(overrides.approvalCurrent),
      status: overrides.approvalStatus ?? (overrides.approvalCurrent ? "current" : "none"),
      stale_reasons: overrides.staleReasons ?? [],
      can_approve: overrides.canApprove ?? true,
      allow_self_approval: overrides.allowSelfApproval ?? false,
    },
    execution,
    executions: execution ? [execution] : [],
    steps: [
      { id: "select", label: "Select fix", status: "complete" },
      { id: "review", label: "Review impact", status: "complete" },
      { id: "approve", label: "Approve", status: overrides.approvalCurrent ? "complete" : "current" },
      { id: "run", label: "Run", status: execution ? "complete" : overrides.approvalCurrent ? "current" : "pending" },
      { id: "verify", label: "Verify", status: execution ? "current" : "pending" },
    ],
    recommended_step: execution ? "verify" : overrides.approvalCurrent ? "run" : "approve",
    blockers: overrides.blockers ?? [],
    degradation: overrides.degradation ?? [],
    evidence: [{ source_type: "assessment", source_id: "assessment-1", summary: "Missing critical update" }],
    audit: {
      decisions: overrides.approvalCurrent ? [{ decision: "approved", approver: "approver@example.com" }] : [],
      executions: execution ? [execution] : [],
    },
    ...overrides,
  };
}

function renderPage() {
  return render(
    <ScopeProvider>
      <RemediationPage />
    </ScopeProvider>,
  );
}

function fillRunReason(reason = "Operator confirmed this exact test snapshot.") {
  fireEvent.change(screen.getByLabelText("Run authorization reason"), {
    target: { value: reason },
  });
}

function ChangeScope({ scope }: { scope: ScopeSelection }) {
  const { setScope } = useScope();
  return <button onClick={() => setScope(scope)}>Change test scope</button>;
}

describe("Governed remediation workflow", () => {
  it("shows one compact empty workflow without a duplicate selection panel", async () => {
    remediationPlans.mockResolvedValue(envelope({ plans: [] }));
    const { container } = renderPage();

    expect(await screen.findByText("No fixes generated")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Select a fix" })).not.toBeInTheDocument();
    expect(container.querySelector(".remediation-workflow-main")).not.toBeInTheDocument();
    expect(container.querySelector(".remediation-workflow-empty")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Remediation workflow" })).toBeInTheDocument();
    expect(workflow).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  beforeEach(() => {
    vi.clearAllMocks();
    searchParams.current = new URLSearchParams();
    remediationPlans.mockResolvedValue(envelope({
      plans: [
        {
          plan_id: "plan-other",
          action_version: "version-1",
          action_id: "configuration-baseline-recovery",
          title: "Review configuration baseline",
          status: "Draft",
          resource: { id: OTHER_TARGET, name: "vm-other" },
        },
        {
          plan_id: "plan-1",
          action_version: "version-1",
          action_id: "controlled-patch-recovery",
          title: "Patch payroll database",
          status: "Draft",
          resource: { id: TARGET, name: "vm-payroll" },
          business_service: "Payroll",
          remediation_context: { target_id: TARGET, cve_ids: ["CVE-2026-0001"], patch_ids: ["KB600001", "KB600002"] },
        },
      ],
    }));
    workflow.mockImplementation((planId: string) => Promise.resolve(envelope(
      planId === "plan-1"
        ? workflowFixture()
        : workflowFixture({
            plan: {
              ...workflowFixture().plan,
              plan_id: "plan-other",
              action_id: "configuration-baseline-recovery",
              title: "Review configuration baseline",
              resource: { id: OTHER_TARGET },
            },
            action: {
              action_id: "configuration-baseline-recovery",
              family: "configuration",
              executable: false,
              manual_review_reason: "No bounded provider handler is allowlisted for this action.",
            },
            preview: { ...workflowFixture().preview, execution_snapshot: null, executable: false, ineligibility_reason: "action_not_executable" },
            steps: workflowFixture().steps.map((step) => (
              ["approve", "run", "verify"].includes(step.id)
                ? { ...step, status: "blocked" }
                : step
            )),
            recommended_step: "manual_review",
          }),
    )));
    approve.mockResolvedValue(envelope({ decision_id: "RMD-1", decision: "approved" }));
    approveProviderReview.mockResolvedValue(envelope(executionRecord({ status: "running" })));
    execute.mockResolvedValue(envelope(executionRecord()));
    execution.mockResolvedValue(envelope(executionRecord()));
    retry.mockResolvedValue(envelope(executionRecord({ status: "running" })));
    cancel.mockResolvedValue(envelope(executionRecord({ status: "cancelled" })));
    supersede.mockResolvedValue(envelope(executionRecord({ status: "queued" })));
    exposureHandoffs.mockResolvedValue(envelope({
      cases: [],
      read_only: true,
      execution_transition: false,
    }));
    createExposureHandoff.mockResolvedValue(envelope({
      handoff_id: "exposure-handoff:generation-17:exposure-image-1",
      exposure_id: "exposure-image-1",
      target_kind: "container_image",
      direct_execution_supported: false,
      created_by: "operator@example.com",
      created_at: "2026-09-06T08:00:00Z",
      execution_transition: false,
    }));
    acceptRisk.mockResolvedValue(envelope({
      exception_id: "risk-audit-1",
      cve_id: "CVE-2026-0001",
      server_id: TARGET,
      reason: "Compensating control verified",
      approved_by: "operator@example.com",
      created_at: "2026-09-06T08:00:00Z",
      expires_at: "",
    }));
  });

  it("shows the simplified five-step workflow and generated fixes only", async () => {
    renderPage();

    expect(await screen.findByRole("heading", { name: "Fix safely, one step at a time" })).toBeInTheDocument();
    for (const label of ["Select fix", "Review impact", "Approve", "Run", "Verify"]) {
      expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    }
    expect(screen.getByText("Patch payroll database")).toBeInTheDocument();
    expect(screen.queryByText("Unified remediation backlog")).not.toBeInTheDocument();
    expect(await screen.findByText("Evidence and audit history")).toBeInTheDocument();
  });

  it("does not substitute another plan when an exact linked plan is unavailable", async () => {
    searchParams.current = new URLSearchParams({ plan_id: "absent-plan", subscription: "sub-1", region: "west", resource_key: TARGET });
    renderPage();
    expect(await screen.findByText("Requested plan unavailable")).toBeVisible();
    const clear = screen.getByRole("link", { name: "Clear exact plan selection" });
    const query = new URL(clear.getAttribute("href")!, "http://localhost").searchParams;
    expect(query.has("plan_id")).toBe(false);
    expect(query.get("subscription")).toBe("sub-1");
    expect(query.get("region")).toBe("west");
    expect(query.get("resource_key")).toBe(TARGET);
    expect(workflow).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  it("retains and locks a rollout's exact subset without silently selecting all available updates", async () => {
    const current = workflowFixture({
      availablePatches: [
        { patch_id: "KB600001", title: "Selected security update" },
        { patch_id: "KB600002", title: "Unselected update" },
      ],
    });
    workflow.mockResolvedValue(envelope({
      ...current, preview: { ...current.preview, execution_snapshot: {
        ...current.preview.execution_snapshot,
        rollout: { rollout_id: "RMO-" + "a".repeat(32), terms_hash: "b".repeat(64), wave: 1 },
      } },
    }));
    searchParams.current = new URLSearchParams({ plan_id: "plan-1", resource_key: TARGET, step: "review" });
    renderPage();
    const boxes = await screen.findAllByRole("checkbox");
    expect(boxes[0]).toBeChecked();
    expect(boxes[1]).not.toBeChecked();
    expect(boxes[0]).toBeDisabled();
    expect(boxes[1]).toBeDisabled();
    expect(screen.getByText(/1 patches fixed by the immutable rollout/)).toBeVisible();
    expect(workflow).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: /^3 Approve/ }));
    expect(screen.queryByText(/Review the pending update selection/)).not.toBeInTheDocument();
  });

  it("keeps exact read-time decision context across all five steps without mutations", async () => {
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    const summary = await screen.findByRole("region", { name: "Decision summary" });
    const navigation = within(screen.getByRole("navigation", { name: "Remediation workflow" }));
    for (const step of ["Select fix", "Review impact", "Approve", "Run", "Verify"]) {
      fireEvent.click(navigation.getByRole("button", { name: new RegExp(step) }));
      expect(summary).toBeVisible();
      expect(within(summary).getByText(TARGET)).toBeVisible();
      expect(within(summary).getByText("Install Patches")).toBeVisible();
      expect(summary).toHaveTextContent("No approval recorded");
    }
    fireEvent.click(within(summary).getByText("Preview binding: 1 selected update"));
    expect(within(summary).getByText("snapshot-hash-1")).toBeVisible();
    expect(within(summary).getByText("KB600001")).toBeVisible();
    expect(approve).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  it.each([
    [{}, "Review approval requirements"],
    [{ canApprove: false }, "Ask an authorized approver"],
    [{ approvalCurrent: true }, "Review the approved operation"],
    [{ approvalCurrent: true, canOperate: false }, "Ask an authorized operator"],
    [{ preview: null }, "Resolve the executable preview"],
    [{ business_decision: { unknowns: ["Ownership missing"] } }, "Resolve decision evidence"],
    [{ execution: executionRecord({ status: "succeeded" }) }, "Inspect recorded execution"],
    [{ action: { ...workflowFixture().action, executable: false, can_operate: false } }, "Review with the resource owner"],
  ])("uses current capabilities and evidence for navigation only: %s", async (changes, label) => {
    workflow.mockResolvedValue(envelope(workflowFixture(changes)));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    const summary = await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(within(summary).getByRole("button", { name: label }));
    expect(approve).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
    expect(retry).not.toHaveBeenCalled();
    expect(cancel).not.toHaveBeenCalled();
    if ("preview" in changes && changes.preview === null) {
      expect(summary).toHaveTextContent("No executable target in this preview");
      expect(within(summary).queryByText(TARGET)).not.toBeInTheDocument();
    }
  });

  it("distinguishes a recorded execution target and hash from the current preview", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "succeeded",
        execution_snapshot: { target_id: OTHER_TARGET, operation: "install_patches", snapshot_hash: "old-recorded-hash" },
      }),
      blockers: [
        { code: "stale_approval", step: "approve", next_action: "Review the changed version" },
        { code: "decision_evidence_missing", step: "review", next_action: "Acquire missing source evidence" },
        { code: "already_succeeded", step: "verify" },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    const summary = await screen.findByRole("region", { name: "Decision summary" });
    expect(within(summary).getByText(TARGET)).toBeVisible();
    fireEvent.click(within(summary).getByText(/Recorded execution binding:/));
    expect(within(summary).getByText(OTHER_TARGET)).toBeVisible();
    expect(within(summary).getByText("old-recorded-hash")).toBeVisible();
    fireEvent.click(within(summary).getByText(/2 reported blockers/));
    expect(summary).toHaveTextContent("Review the changed version");
    expect(summary).toHaveTextContent("Acquire missing source evidence");
    expect(summary).not.toHaveTextContent("Already Succeeded");
  });

  it.each(SCOPE_DIMENSIONS)("discards approval drafts and context on %s scope change", async dimension => {
    workflow.mockResolvedValue(envelope(workflowFixture()));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    render(<ScopeProvider><ChangeScope scope={{ [dimension]: ["changed"] }} /><RemediationPage /></ScopeProvider>);
    await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(screen.getByRole("button", { name: /^3 Approve/ }));
    fireEvent.change(screen.getByLabelText("Rationale"), { target: { value: "Old scope approval draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Change test scope" }));
    await waitFor(() => expect(workflow).toHaveBeenLastCalledWith("plan-1", { [dimension]: ["changed"] }, []));
    await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(screen.getByRole("button", { name: /^3 Approve/ }));
    expect(screen.getByLabelText("Rationale")).toHaveValue("");
    expect(approve).not.toHaveBeenCalled();
  });

  it.each(SCOPE_DIMENSIONS)("blocks a %s bookmark wider than the selected context before any acquisition", dimension => {
    searchParams.current = new URLSearchParams({ [dimension]: "outside" });
    render(<ScopeProvider initialScope={{ [dimension]: ["selected"] }}><RemediationPage /></ScopeProvider>);
    expect(screen.getByText("Remediation bookmark unavailable")).toBeInTheDocument();
    expect(remediationPlans).not.toHaveBeenCalled();
    expect(workflow).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  it("preserves all nine bookmarked dimensions and repeated scope values in the workflow request", async () => {
    const selected: ScopeSelection = Object.fromEntries(SCOPE_DIMENSIONS.map(key => [key, [key + "-a", key + "-b"]]));
    const query = new URLSearchParams({ resource_key: TARGET });
    for (const [key, values] of Object.entries(selected)) for (const value of values) query.append(key, value);
    searchParams.current = query;
    renderPage();
    await screen.findByRole("region", { name: "Decision summary" });
    expect(workflow).toHaveBeenLastCalledWith("plan-1", selected, []);
  });

  it("surfaces a foreign execution response without attaching it to the current plan", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({ approvalCurrent: true })));
    execute.mockResolvedValue(envelope(executionRecord({ plan_id: "foreign-plan" })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(screen.getByRole("button", { name: /^4 Run/ }));
    fillRunReason();
    fireEvent.click(screen.getByRole("button", { name: "Review and run" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm run" }));
    expect(await screen.findByText(/The returned execution does not belong to this plan/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Decision summary" })).not.toHaveTextContent("Recorded execution binding");
  });

  it.each(["plan", "scope"] as const)("does not continue an old run preflight after a %s change", async change => {
    const current = workflowFixture({ approvalCurrent: true });
    let resolve!: (value: ReturnType<typeof envelope<typeof current>>) => void;
    const pending = new Promise<ReturnType<typeof envelope<typeof current>>>(done => { resolve = done; });
    workflow.mockResolvedValueOnce(envelope(current)).mockImplementationOnce(() => pending)
      .mockResolvedValue(envelope(workflowFixture({
        plan: { ...current.plan, plan_id: "plan-other" },
        preview: null,
      })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    const view = renderPage();
    await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(screen.getByRole("button", { name: /^4 Run/ }));
    fillRunReason();
    fireEvent.click(screen.getByRole("button", { name: "Review and run" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm run" }));
    await waitFor(() => expect(workflow).toHaveBeenCalledTimes(2));
    if (change === "plan") fireEvent.click(screen.getByRole("button", { name: /Review configuration baseline/ }));
    else {
      searchParams.current = new URLSearchParams("subscription=sub-other");
      view.rerender(<ScopeProvider><RemediationPage /></ScopeProvider>);
    }
    await screen.findByText("No executable target in this preview");
    await act(async () => resolve(envelope(current)));
    expect(execute).not.toHaveBeenCalled();
    expect(screen.getByRole("region", { name: "Decision summary" })).toHaveTextContent("No executable target in this preview");
  });

  it("does not attach a late execution poll to another selected plan", async () => {
    const current = workflowFixture({ execution: executionRecord() });
    let resolve!: (value: ReturnType<typeof envelope<ReturnType<typeof executionRecord>>>) => void;
    execution.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
    workflow.mockImplementation((id: string) => Promise.resolve(envelope(
      id === "plan-1" ? current : workflowFixture({ plan: { ...current.plan, plan_id: "plan-other" }, preview: null }),
    )));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findByRole("region", { name: "Decision summary" });
    await waitFor(() => expect(execution).toHaveBeenCalled(), { timeout: 2500 });
    fireEvent.click(screen.getByRole("button", { name: /Review configuration baseline/ }));
    await screen.findByText("No executable target in this preview");
    await act(async () => resolve(envelope(executionRecord({ status: "succeeded" }))));
    expect(screen.getByRole("region", { name: "Decision summary" })).not.toHaveTextContent("Recorded execution binding");
  });

  it.each(["resolved", "rejected"] as const)("keeps a new plan's submission locked after an old preflight is %s", async outcome => {
    const current = workflowFixture({ approvalCurrent: true });
    const other = workflowFixture({ approvalCurrent: true, plan: { ...current.plan, plan_id: "plan-other" } });
    type Response = ReturnType<typeof envelope<typeof current>>;
    let resolveOld!: (value: Response) => void;
    let rejectOld!: (error: Error) => void;
    const oldPending = new Promise<Response>((resolve, reject) => { resolveOld = resolve; rejectOld = reject; });
    const calls = new Map<string, number>();
    workflow.mockImplementation((id: string) => {
      const count = (calls.get(id) ?? 0) + 1;
      calls.set(id, count);
      return count === 1 ? Promise.resolve(envelope(id === "plan-1" ? current : other))
        : oldPending;
    });
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(screen.getByRole("button", { name: /^4 Run/ }));
    fillRunReason();
    fireEvent.click(screen.getByRole("button", { name: "Review and run" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm run" }));
    fireEvent.click(screen.getByRole("button", { name: /Review configuration baseline/ }));
    await waitFor(() => expect(workflow).toHaveBeenLastCalledWith("plan-other", {}, []));
    await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(screen.getByRole("button", { name: /^4 Run/ }));
    fillRunReason();
    fireEvent.click(screen.getByRole("button", { name: "Review and run" }));
    expect(screen.getByRole("button", { name: "Submitting…" })).toBeDisabled();
    await act(async () => {
      if (outcome === "resolved") resolveOld(envelope(current));
      else rejectOld(new Error("Obsolete preflight failure"));
    });
    expect(screen.queryByText("Obsolete preflight failure")).not.toBeInTheDocument();
    expect(execute).not.toHaveBeenCalled();
    expect(within(screen.getByRole("region", { name: "Decision summary" })).queryByRole("status")).not.toBeInTheDocument();
  });

  it("clears the rationale and decision when selecting a different plan", async () => {
    workflow.mockImplementation((id: string) => Promise.resolve(envelope(workflowFixture({
      plan: { ...workflowFixture().plan, plan_id: id },
    }))));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(screen.getByRole("button", { name: /^3 Approve/ }));
    fireEvent.change(screen.getByLabelText("Rationale"), { target: { value: "Old plan rationale" } });
    fireEvent.click(screen.getByRole("button", { name: /Review configuration baseline/ }));
    await waitFor(() => expect(workflow).toHaveBeenLastCalledWith("plan-other", {}, []));
    await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(screen.getByRole("button", { name: /^3 Approve/ }));
    expect(screen.getByLabelText("Rationale")).toHaveValue("");
    expect(approve).not.toHaveBeenCalled();
  });

  it("locks approval and run navigation while narrowed or restored patch selection is debouncing", async () => {
    const current = workflowFixture({
      approvalCurrent: true, availablePatches: [{ patch_id: "KB600001" }, { patch_id: "KB600002" }],
    });
    current.preview.execution_snapshot.patch_ids = ["KB600001", "KB600002"];
    workflow.mockResolvedValue(envelope(current));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    const summary = await screen.findByRole("region", { name: "Decision summary" });
    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    expect(within(summary).getByRole("status")).toHaveTextContent("Resolve the pending request");
    expect(within(summary).queryByRole("button")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^3 Approve/ }));
    expect(screen.getByRole("button", { name: "Record decision" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /^4 Run/ }));
    expect(screen.queryByRole("button", { name: "Review and run" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^2 Review impact/ }));
    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    expect(within(summary).getByRole("status")).toBeInTheDocument();
    expect(approve).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  it("uses resource and subscription handoff to select the matching fix", async () => {
    searchParams.current = new URLSearchParams(
      `resource_key=${encodeURIComponent(TARGET)}&subscription=sub-1`,
    );
    renderPage();

    await screen.findByText(`Scoped handoff: ${TARGET}`);
    await waitFor(() => expect(remediationPlans).toHaveBeenCalledWith(
      { subscription: ["sub-1"] },
      0,
      100,
      TARGET,
    ));
    await waitFor(() => expect(workflow).toHaveBeenCalledWith(
      "plan-1",
      { subscription: ["sub-1"] },
      [],
    ));
  });

  it("renders a bounded compliance finding as manual review when no generated plan matches", async () => {
    searchParams.current = new URLSearchParams({
      resource_key: PRIVATE_ENDPOINT_TARGET,
      review_source: "compliance",
      finding_type: "missing_private_endpoint",
      finding_severity: "high",
      finding_title: "Private endpoint network policy gap",
      recommendation: "Review private endpoint subnet policy and DNS linkage.",
    });

    renderPage();

    const reviewHeading = await screen.findByRole("heading", {
      name: "Private endpoint network policy gap",
    });
    const reviewPanel = reviewHeading.closest("section");
    if (!reviewPanel) {
      throw new Error("Compliance finding review panel was not rendered.");
    }
    const review = within(reviewPanel);

    expect(reviewHeading).toBeInTheDocument();
    expect(review.getByText("Compliance finding review")).toBeInTheDocument();
    expect(review.getByText("High")).toBeInTheDocument();
    expect(review.getByTitle(PRIVATE_ENDPOINT_TARGET)).toHaveTextContent(
      "…/providers/Microsoft.Network/privateEndpoints/cosmos-pe",
    );
    expect(screen.queryByText(PRIVATE_ENDPOINT_TARGET)).not.toBeInTheDocument();
    expect(screen.getAllByTitle(PRIVATE_ENDPOINT_TARGET)).toHaveLength(2);
    expect(review.getByRole("heading", { name: "Recommendation" })).toBeInTheDocument();
    expect(
      review.getByText("Review private endpoint subnet policy and DNS linkage."),
    ).toBeInTheDocument();
    expect(
      review.getByRole("heading", { name: "Governed network-owner review" }),
    ).toBeInTheDocument();
    expect(review.getByText("Manual review only")).toBeInTheDocument();
    expect(
      review.getByText(/No executable network action has been generated/),
    ).toBeInTheDocument();
    expect(
      review.getByText("Review-only handoff. No changes are submitted from this page."),
    ).toBeInTheDocument();
    expect(
      review.queryByRole("link", { name: "Show all fixes in scope" }),
    ).not.toBeInTheDocument();
    expect(review.getByRole("link", { name: "Open network topology" })).toHaveAttribute(
      "href",
      "/network",
    );
    expect(remediationPlans).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Record decision" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review and run" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Confirm run" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Run/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Remediation workflow" })).not.toBeInTheDocument();
    expect(screen.getByText("From Compliance")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to compliance" })).toHaveAttribute("href", "/compliance");
    expect(workflow).not.toHaveBeenCalled();
    expect(approve).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  it("accepts compliance review text at the exact query bounds", async () => {
    const title = "T".repeat(200);
    const recommendation = "R".repeat(1_000);
    searchParams.current = new URLSearchParams({
      resource_key: PRIVATE_ENDPOINT_TARGET,
      review_source: "compliance",
      finding_type: "missing_private_endpoint",
      finding_severity: "high",
      finding_title: title,
      recommendation,
    });
    renderPage();

    expect(
      await screen.findByRole("heading", { name: title }),
    ).toBeInTheDocument();
    expect(screen.getByText(recommendation)).toBeInTheDocument();
    expect(workflow).not.toHaveBeenCalled();
  });

  it("does not request or expose unrelated executable plans for a compliance resource", async () => {
    searchParams.current = new URLSearchParams({
      resource_key: PRIVATE_ENDPOINT_TARGET,
      review_source: "compliance",
      finding_type: "missing_owner",
      finding_severity: "medium",
      finding_title: "Missing accountable owner",
      recommendation: "Assign a network owner.",
    });

    renderPage();

    expect(
      await screen.findByRole("heading", { name: "Missing accountable owner" }),
    ).toBeInTheDocument();
    expect(remediationPlans).not.toHaveBeenCalled();
    expect(screen.queryByRole("navigation", { name: "Remediation workflow" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve|Run/ })).not.toBeInTheDocument();
    expect(workflow).not.toHaveBeenCalled();
    expect(approve).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  it.each([
    ["an over-limit title", "T".repeat(201), "Review the private endpoint."],
    ["an over-limit recommendation", "Private endpoint policy gap", "R".repeat(1_001)],
    ["an incomplete finding", "Private endpoint policy gap", ""],
  ])("rejects %s instead of presenting untrusted review context", async (_case, title, recommendation) => {
    remediationPlans.mockResolvedValueOnce(envelope({ plans: [] }));
    searchParams.current = new URLSearchParams({
      resource_key: PRIVATE_ENDPOINT_TARGET,
      review_source: "compliance",
      finding_type: "missing_private_endpoint",
      finding_severity: "high",
      finding_title: title,
      recommendation,
    });

    renderPage();

    expect(await screen.findByText("No fix for this resource")).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: title || "Private endpoint policy gap" }),
    ).not.toBeInTheDocument();
    expect(workflow).not.toHaveBeenCalled();
  });

  it.each([
    [
      "a legacy resource alias",
      (params: URLSearchParams) => {
        params.delete("resource_key");
        params.set("resource", PRIVATE_ENDPOINT_TARGET);
      },
    ],
    [
      "an extra query field",
      (params: URLSearchParams) => params.set("evidence", "arbitrary"),
    ],
    [
      "a duplicate allowlisted field",
      (params: URLSearchParams) => params.append("recommendation", "Second value"),
    ],
  ])("rejects compliance review context with %s", async (_case, mutate) => {
    remediationPlans.mockResolvedValueOnce(envelope({ plans: [] }));
    const params = new URLSearchParams({
      resource_key: PRIVATE_ENDPOINT_TARGET,
      review_source: "compliance",
      finding_type: "missing_private_endpoint",
      finding_severity: "high",
      finding_title: "Private endpoint policy gap",
      recommendation: "Review the private endpoint.",
    });
    mutate(params);
    searchParams.current = params;

    renderPage();

    expect(await screen.findByText("No fix for this resource")).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Private endpoint policy gap" }),
    ).not.toBeInTheDocument();
    expect(workflow).not.toHaveBeenCalled();
  });

  it("lets an operator narrow approval to a chosen subset of available patches", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      availablePatches: [
        { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
        { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    const checkboxes = screen.getAllByRole("checkbox");
    expect(checkboxes).toHaveLength(2);
    // Both patches start selected (default is "install everything available").
    expect(checkboxes.every((box) => (box as HTMLInputElement).checked)).toBe(true);

    fireEvent.click(checkboxes[1]);
    await waitFor(() => expect(workflow).toHaveBeenLastCalledWith(
      "plan-1",
      {},
      ["KB600001"],
    ));
  });

  it("restores a same-action approved patch subset after a fresh page load", async () => {
    const availablePatches = [
      { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
      { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
    ];
    const staleDefault = workflowFixture({
      availablePatches,
      approvalStatus: "stale",
      staleReasons: ["stale_evidence_snapshot"],
    });
    workflow
      .mockResolvedValueOnce(envelope({
        ...staleDefault,
        preview: {
          ...staleDefault.preview,
          execution_snapshot: {
            ...staleDefault.preview.execution_snapshot,
            patch_ids: ["KB600001", "KB600002"],
            snapshot_hash: "all-patches-hash",
          },
        },
        approval: {
          ...staleDefault.approval,
          latest: {
            decision: "approved",
            approver: "approver@example.com",
            decided_at: "2026-09-03T00:00:00Z",
            execution_snapshot: {
              target_id: TARGET,
              patch_ids: ["KB600001"],
              target_kind: "Azure VM",
              operation: "install_patches",
              action_version: "version-1",
              snapshot_hash: "approved-subset-hash",
            },
          },
        },
      }))
      .mockResolvedValueOnce(envelope(workflowFixture({
        availablePatches,
        approvalCurrent: true,
      })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);

    renderPage();

    await waitFor(() => expect(workflow).toHaveBeenLastCalledWith(
      "plan-1",
      {},
      ["KB600001"],
    ));
    expect(await screen.findByText("1 of 2 patches explicitly selected.")).toBeInTheDocument();
  });

  it.each([
    {
      name: "the approval action version differs",
      approvedActionVersion: "version-0",
      approvedPatchIds: ["KB600001"],
    },
    {
      name: "an approved patch is no longer available",
      approvedActionVersion: "version-1",
      approvedPatchIds: ["KB699999"],
    },
    {
      name: "approval is stale for a reason other than the patch snapshot",
      approvedActionVersion: "version-1",
      approvedPatchIds: ["KB600001"],
      staleReasons: ["stale_action_version"],
    },
    {
      name: "the approved patch selection is empty",
      approvedActionVersion: "version-1",
      approvedPatchIds: [],
    },
  ])("does not restore an approved subset when $name", async ({
    approvedActionVersion,
    approvedPatchIds,
    staleReasons = ["stale_evidence_snapshot"],
  }) => {
    const staleDefault = workflowFixture({
      availablePatches: [
        { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
        { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
      ],
      approvalStatus: "stale",
      staleReasons,
    });
    workflow.mockResolvedValue(envelope({
      ...staleDefault,
      preview: {
        ...staleDefault.preview,
        execution_snapshot: {
          ...staleDefault.preview.execution_snapshot,
          patch_ids: ["KB600001", "KB600002"],
          snapshot_hash: "all-patches-hash",
        },
      },
      approval: {
        ...staleDefault.approval,
        latest: {
          decision: "approved",
          approver: "approver@example.com",
          decided_at: "2026-09-03T00:00:00Z",
          execution_snapshot: {
            target_id: TARGET,
            patch_ids: approvedPatchIds,
            target_kind: "Azure VM",
            operation: "install_patches",
            action_version: approvedActionVersion,
            snapshot_hash: "approved-subset-hash",
          },
        },
      },
    }));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);

    renderPage();

    expect(await screen.findByText("All 2 eligible patches are selected.")).toBeInTheDocument();
    expect(workflow).toHaveBeenCalledTimes(1);
    expect(workflow).toHaveBeenLastCalledWith("plan-1", {}, []);
  });

  it("ignores a superseded patch revalidation while the next selection is debouncing", async () => {
    let resolveStale: ((value: ReturnType<typeof envelope>) => void) | undefined;
    workflow
      .mockResolvedValueOnce(envelope(workflowFixture({
        availablePatches: [
          { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
          { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
        ],
      })))
      .mockImplementationOnce(() => new Promise((resolve) => {
        resolveStale = resolve;
      }))
      .mockResolvedValueOnce(envelope(workflowFixture({
        availablePatches: [
          { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
          { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
        ],
      })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600002/);

    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    await waitFor(() => expect(workflow).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("Loading workflow")).not.toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    await act(async () => {
      resolveStale?.(envelope(workflowFixture({
        availablePatches: [
          { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
        ],
      })));
      await Promise.resolve();
    });

    expect(screen.getAllByText(/KB600002/).length).toBeGreaterThan(0);
    await waitFor(() => expect(workflow).toHaveBeenCalledTimes(3));
  });

  it("refuses to deselect the last remaining checked patch (CR-07)", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      availablePatches: [
        { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
        { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    // Uncheck KB600002 first, leaving KB600001 as the sole checked patch.
    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    await waitFor(() => expect(workflow).toHaveBeenLastCalledWith("plan-1", {}, ["KB600001"]));
    await screen.findAllByText(/KB600001/);

    // Attempt to uncheck the last remaining checked patch (KB600001) --
    // this click must have no effect on selection.
    fireEvent.click(screen.getAllByRole("checkbox")[0]);

    const refreshedCheckboxes = screen.getAllByRole("checkbox");
    expect((refreshedCheckboxes[0] as HTMLInputElement).checked).toBe(true);
    expect((refreshedCheckboxes[1] as HTMLInputElement).checked).toBe(false);
    expect(
      screen.getByText(
        "At least one patch must remain selected for this plan to be approved. Select a patch below, or use the mode line above to restore all eligible patches.",
      ),
    ).toBeInTheDocument();
  });

  it("narrows an explicit selection to the intersection when evidence refresh shrinks availability, and refuses (never falls back to all) when the intersection is empty", async () => {
    workflow.mockResolvedValueOnce(envelope(workflowFixture({
      availablePatches: [
        { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
        { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
      ],
    })));
    // Second fetch (triggered by narrowing the explicit selection below)
    // simulates an evidence refresh where KB600001 is no longer available
    // -- the operator's remaining explicit selection is now KB600002 only,
    // which IS still available, so this should narrow (removal-only), not
    // refuse, on this step.
    workflow.mockResolvedValueOnce(envelope(workflowFixture({
      availablePatches: [
        { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    // Narrow the explicit selection to just KB600002 (uncheck KB600001).
    fireEvent.click(screen.getAllByRole("checkbox")[0]);
    await waitFor(() => expect(workflow).toHaveBeenLastCalledWith("plan-1", {}, ["KB600002"]));

    // The second response's available_patches (KB600002 only) still
    // contains the explicit selection -- no refusal expected here, mode
    // line still reflects the explicit selection.
    await screen.findByText("1 of 1 patches explicitly selected.");
  });

  it("refuses (never falls back to all) when an evidence refresh narrows the available set to exclude every explicitly selected patch", async () => {
    workflow.mockResolvedValueOnce(envelope(workflowFixture({
      availablePatches: [
        { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
        { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
      ],
    })));
    // Second fetch (triggered by narrowing the explicit selection below)
    // drops KB600001 entirely from availability -- the operator's
    // remaining explicit selection (["KB600001"]) has an empty
    // intersection with the new available set. Must refuse, never widen
    // back to "all".
    workflow.mockResolvedValueOnce(envelope(workflowFixture({
      availablePatches: [
        { patch_id: "KB600003", title: "Unrelated update", severity: "Low" },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    // Narrow the explicit selection to just KB600001 (uncheck KB600002).
    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    await waitFor(() => expect(workflow).toHaveBeenLastCalledWith("plan-1", {}, ["KB600001"]));

    await waitFor(() => expect(
      screen.getByText(
        "Your previously selected patches are no longer available. Choose at least one currently available patch.",
      ),
    ).toBeInTheDocument());
  });

  it("reviews exact operation, impact, rollback, and evidence together", async () => {
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();

    expect((await screen.findAllByText(/Continued critical exposure/)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/KB600001/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Restore the last known-good image/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Missing critical update/).length).toBeGreaterThan(0);
  });

  it("records approval against the exact preview hash", async () => {
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
    fireEvent.change(screen.getByLabelText("Rationale"), { target: { value: "CAB approved exact snapshot" } });
    fireEvent.change(screen.getByLabelText("Expires"), { target: { value: "2026-12-31" } });
    fireEvent.click(screen.getByRole("button", { name: "Record decision" }));

    await waitFor(() => expect(approve).toHaveBeenCalledWith(
      "plan-1",
      expect.objectContaining({
        decision: "approved",
        preview_snapshot_hash: "snapshot-hash-1",
      }),
      {},
    ));
  });

  it("runs only a currently approved, business-ready snapshot", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({ approvalCurrent: true })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Run/ }));
    fireEvent.change(screen.getByLabelText("Run authorization reason"), {
      target: { value: "Approved maintenance window for this exact patch set." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Review and run" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Confirm Install Patches");
    fireEvent.click(screen.getByRole("button", { name: "Confirm run" }));

    await waitFor(() => expect(execute).toHaveBeenCalledWith("plan-1", {
      preview_hash: "snapshot-hash-1",
      authorization_reason: "Approved maintenance window for this exact patch set.",
      run_mode: "role_approved",
    }, {}));
    expect(screen.getByText("Provider verification")).toBeInTheDocument();
    expect(screen.getAllByText("RME-1")).not.toHaveLength(0);
  });

  it("uses the atomic self-approval execution mode without per-role approval calls", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({ allowSelfApproval: true })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.change(screen.getByLabelText("Authorization reason"), {
      target: { value: "Authorized by the incident commander for this exact change." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Review one-time authorization" }));
    expect(screen.getByRole("alertdialog", { name: "Confirm single-operator execution" }))
      .toHaveTextContent(TARGET);
    fireEvent.click(screen.getByRole("button", { name: "Authorize and run once" }));

    await waitFor(() => expect(execute).toHaveBeenCalledWith("plan-1", {
      preview_hash: "snapshot-hash-1",
      authorization_reason: "Authorized by the incident commander for this exact change.",
      run_mode: "self_approval",
    }, {}));
    expect(approve).not.toHaveBeenCalled();
  });

  it("synchronously blocks a duplicate single-operator submission before the first request resolves", async () => {
    let resolveExecute: ((value: ReturnType<typeof envelope>) => void) | undefined;
    execute.mockImplementation(() => new Promise((resolve) => {
      resolveExecute = resolve;
    }));
    workflow.mockResolvedValue(envelope(workflowFixture({ allowSelfApproval: true })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.change(screen.getByLabelText("Authorization reason"), {
      target: { value: "Incident commander confirmed the exact target and patches." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Review one-time authorization" }));
    const submit = screen.getByRole("button", { name: "Authorize and run once" });
    fireEvent.click(submit);
    fireEvent.click(submit);

    await waitFor(() => expect(execute).toHaveBeenCalledTimes(1));
    expect(approve).not.toHaveBeenCalled();
    await act(async () => {
      resolveExecute?.(envelope(executionRecord()));
    });
  });

  it("keeps independent review pending even after provider success", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalCurrent: true,
      execution: executionRecord({ status: "succeeded", outcome: "succeeded", verified_state: "Succeeded" }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(await screen.findByRole("heading", { name: "Independent review: pending" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export pending evidence package" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /mark.*review.*complete/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /approve.*review/i })).not.toBeInTheDocument();
  });

  it("exports a digest-bound pending evidence package and rejects mismatched or same-session review reports", async () => {
    const execution = executionRecord({
      status: "succeeded",
      run_mode: "self_approval",
      authorization_reason: "Incident commander authorized this exact change.",
      provider_job_id: "provider-operation-42",
    });
    const evidenceWorkflow = workflowFixture({
      approvalCurrent: true,
      allowSelfApproval: true,
      execution,
      approval: {
        requirements: [],
        decisions: [{ decision_id: "RMD-1", decision: "approved", approver: "operator@example.com", self_approved: true, self_approval_policy_id: "single-operator-v1" }],
        latest: null,
        current: true,
        status: "current",
        stale_reasons: [],
        can_approve: true,
        allow_self_approval: true,
      },
    });
    const exported = await buildRemediationEvidenceExport(
      evidenceWorkflow as unknown as RemediationWorkflow,
      execution as unknown as RemediationExecution,
      "2026-12-23T00:00:00.000Z",
    );
    const recomputed = await crypto.subtle.digest(
      "SHA-256",
      new TextEncoder().encode(exported.canonical_payload),
    );
    const recomputedHex = Array.from(new Uint8Array(recomputed), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");

    expect(recomputedHex).toBe(exported.manifest.package_sha256);
    expect(exported.payload.review_status).toBe("pending");
    expect(exported.payload.run_mode).toBe("self_approval");
    expect(exported.payload.authorization_reason).toBe(
      "Incident commander authorized this exact change.",
    );
    expect(validateRemediationEvidenceReview({
      execution_author_session_identity: "operator-session-1",
      reviewer_session_identity: "reviewer-session-2",
      package_sha256: exported.manifest.package_sha256,
      criteria: ["provider result is independently verified"],
      verdict: "pass",
    }, exported.manifest.package_sha256)).toBe(true);
    expect(validateRemediationEvidenceReview({
      execution_author_session_identity: "same-session",
      reviewer_session_identity: "same-session",
      package_sha256: exported.manifest.package_sha256,
      criteria: ["provider result is independently verified"],
      verdict: "pass",
    }, exported.manifest.package_sha256)).toBe(false);
    expect(validateRemediationEvidenceReview({
      execution_author_session_identity: "operator-session-1",
      reviewer_session_identity: "reviewer-session-2",
      package_sha256: "wrong-digest",
      criteria: ["provider result is independently verified"],
      verdict: "pass",
    }, exported.manifest.package_sha256)).toBe(false);
  });

  it("revalidates can_operate immediately before execution and fails closed when it changed", async () => {
    const current = workflowFixture({ approvalCurrent: true });
    const revoked = workflowFixture({
      approvalCurrent: true,
      action: {
        ...current.action,
        can_operate: false,
        operate_ineligible_reason: "operator_role_required",
      },
    });
    workflow
      .mockResolvedValueOnce(envelope(current))
      .mockResolvedValueOnce(envelope(revoked));
    searchParams.current = new URLSearchParams(
      `resource_key=${encodeURIComponent(TARGET)}`,
    );
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Run/ }));
    fillRunReason();
    fireEvent.click(screen.getByRole("button", { name: "Review and run" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm run" }));

    expect(
      await screen.findByText("operator_role_required"),
    ).toBeInTheDocument();
    expect(execute).not.toHaveBeenCalled();
  });

  it("keeps unsupported configuration actions in manual review", async () => {
    renderPage();
    await screen.findByText("Patch payroll database");
    fireEvent.click(screen.getByRole("button", { name: /Review configuration baseline/ }));

    await screen.findByText("Impact summary");
    expect(screen.getByText("Exact operation")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
    expect(screen.getByText("Manual review only")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Record decision" })).not.toBeInTheDocument();
  });

  it("shows provider verification and immutable attempt history", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalCurrent: true,
      execution: executionRecord({
        status: "failed",
        outcome: "failed",
        verified_state: "Failed",
        failure_details: "Provider rejected the update",
        provider_submitted: true,
        retryable: true,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getAllByText((_, element) => Boolean(element?.textContent?.includes("Provider rejected the update"))).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Attempt 1").length).toBeGreaterThan(0);
    const attemptLabel = screen.getByText("Attempt 1", {
      selector: ".remediation-attempt-card summary strong",
    });
    const attempt = attemptLabel.closest("details");
    expect(attempt).not.toHaveAttribute("open");
    expect(screen.getByText("1 event")).toBeInTheDocument();
    fireEvent.click(attemptLabel.closest("summary") as HTMLElement);
    expect(attempt).toHaveAttribute("open");
    expect(screen.getAllByText(/Provider accepted the operation/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Retry approved snapshot" })).toBeEnabled();
  });

  it("preserves a validated Exposure return path and complete handoff context", async () => {
    const returnTo =
      "/exposure/patch-priorities?subscription=sub-1&q=kernel&sort_by=severity&sort_direction=asc&page_size=25&target=server-1&drawer=evidence&generation=generation-17";
    searchParams.current = new URLSearchParams(
      `resource_key=${encodeURIComponent(TARGET)}&subscription=sub-1&cve=CVE-2026-0001&kb=KB600001&generation=generation-17&return_focus=exposure-server-1&return_to=${encodeURIComponent(returnTo)}`,
    );

    renderPage();

    const back = await screen.findByRole("link", { name: "Back to exposure" });
    expect(back).toHaveAttribute("href", returnTo);
    expect(screen.getByText(/From Exposure/)).toBeInTheDocument();
    expect(screen.getByText(/generation-17/)).toBeInTheDocument();
    expect(screen.getByText(/Nothing executes from Exposure/)).toBeInTheDocument();
  });

  it.each([
    "cve=CVE-2026-102268",
    "kb=KB999999",
    "cve=",
    "kb=%20",
    `resource_key=${encodeURIComponent(OTHER_TARGET)}&kb=KB600001`,
    `plan_id=plan-other&resource_key=${encodeURIComponent(TARGET)}&kb=KB600001`,
  ])("refuses unrelated plans for the exact finding context %s", async query => {
    searchParams.current = new URLSearchParams(query);
    renderPage();
    expect(await screen.findByText("No matching remediation plan")).toBeInTheDocument();
    expect(workflow).not.toHaveBeenCalled();
    expect(approve).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  it("requires explicit target selection for a broad matching KB handoff", async () => {
    searchParams.current = new URLSearchParams("kb=KB600001");
    renderPage();
    const plan = await screen.findByRole("button", { name: /Patch payroll database/ });
    expect(remediationPlans).toHaveBeenLastCalledWith({}, 0, 100, "", { cve: "", kb: "KB600001" });
    expect(workflow).not.toHaveBeenCalled();
    fireEvent.click(plan);
    await screen.findByRole("region", { name: "Decision summary" });
    expect(workflow).toHaveBeenLastCalledWith("plan-1", {}, ["KB600001"]);
  });

  it("preserves only the handed-off KB even when other updates are available", async () => {
    searchParams.current = new URLSearchParams({ resource_key: TARGET, kb: "KB600001" });
    workflow.mockResolvedValue(envelope(workflowFixture({
      availablePatches: [
        { patch_id: "KB600001", title: "Selected update" },
        { patch_id: "KB600002", title: "Unrelated available update" },
      ],
    })));
    renderPage();
    await screen.findByRole("region", { name: "Decision summary" });
    expect(workflow).toHaveBeenLastCalledWith("plan-1", {}, ["KB600001"]);
    expect(screen.getAllByRole("checkbox")[0]).toBeChecked();
    expect(screen.getAllByRole("checkbox")[1]).not.toBeChecked();
  });

  it("fails visibly closed when an older API returns no typed plan identity", async () => {
    remediationPlans.mockResolvedValue(envelope({ plans: [{
      plan_id: "plan-1", title: "KB600001", resource: TARGET, status: "Draft",
      defender_mapping: { missing_kbs: ["KB600001"] },
    }] }));
    searchParams.current = new URLSearchParams({ resource_key: TARGET, kb: "KB600001" });
    renderPage();
    expect(await screen.findByText("No matching remediation plan")).toBeInTheDocument();
    expect(workflow).not.toHaveBeenCalled();
  });

  it("rejects a returned workflow for another target", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      plan: { ...workflowFixture().plan, resource: OTHER_TARGET },
    })));
    searchParams.current = new URLSearchParams({ resource_key: TARGET, kb: "KB600001" });
    renderPage();
    expect(await screen.findByText(/current workflow does not match/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Decision summary" })).not.toBeInTheDocument();
    expect(approve).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  it("keeps unknown ownership blocked in the stepper and every next-step control", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      business_decision: { ...workflowFixture().business_decision, unknowns: ["Business ownership is unknown for this target."] },
    })));
    searchParams.current = new URLSearchParams({ resource_key: TARGET });
    renderPage();
    await screen.findByText("Decision evidence needs review");
    expect(screen.getByRole("button", { name: /2 Review impact Blocked/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /3 Approve Blocked/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continue to approval" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Review inventory ownership" })).toHaveAttribute("href", "/inventory?");
    fireEvent.click(screen.getByRole("button", { name: /^3 Approve/ }));
    expect(screen.getByText("Decision evidence required")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Record decision" })).not.toBeInTheDocument();
    expect(approve).not.toHaveBeenCalled();
  });

  it.each(["context", "patches"])("rejects a changed %s binding in the returned workflow", async mismatch => {
    const current = workflowFixture();
    workflow.mockResolvedValue(envelope(workflowFixture(mismatch === "context" ? {
      plan: { ...current.plan, remediation_context: { ...current.plan.remediation_context, target_id: OTHER_TARGET } },
    } : {
      preview: { ...current.preview, execution_snapshot: { ...current.preview.execution_snapshot, patch_ids: ["KB600001", "KB600002"] } },
    })));
    searchParams.current = new URLSearchParams({ resource_key: TARGET, kb: "KB600001" });
    renderPage();
    expect(await screen.findByText(/current workflow does not match/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Decision summary" })).not.toBeInTheDocument();
    expect(approve).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
  });

  it("rejects an external return target instead of creating an open redirect", async () => {
    searchParams.current = new URLSearchParams(
      `resource_key=${encodeURIComponent(TARGET)}&return_to=${encodeURIComponent("https://evil.example/steal")}`,
    );

    renderPage();

    expect(await screen.findByRole("link", { name: "Back to exposure" })).toHaveAttribute(
      "href",
      "/exposure/patch-priorities",
    );
  });

  it("creates an audited container review handoff without calling execution", async () => {
    exposureHandoffs.mockResolvedValue(envelope({
      cases: [
        {
          handoff_id: "exposure-handoff:generation-17:exposure-image-1",
          exposure_id: "exposure-image-1",
          resource_key: `sha256:${"a".repeat(64)}`,
          weakness_key: "CVE-2026-0002",
          target_kind: "container_image",
          read_model_generation_id: "generation-17",
          outcome: "review_handoff",
          outcome_reason: "Exact digest evidence is ready for governed review.",
          direct_execution_supported: false,
          review_handoff: {
            target_kind: "container_image",
            repository: "platform/api",
            image_digest: `sha256:${"a".repeat(64)}`,
            safe_blast_radius_known: true,
          },
        },
      ],
      read_only: true,
      execution_transition: false,
    }));
    searchParams.current = new URLSearchParams(
      `handoff=${encodeURIComponent("exposure-handoff:generation-17:exposure-image-1")}&return_to=${encodeURIComponent("/exposure/patch-priorities?subscription=sub-1&generation=generation-17")}`,
    );
    const user = userEvent.setup();

    renderPage();
    expect(
      await screen.findByRole("heading", { name: "Governed container review" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/No executable container action is available/)).toBeInTheDocument();
    const insight = document.querySelector(".copilot-insights");
    expect(document.querySelectorAll(".copilot-insights")).toHaveLength(1);
    expect(screen.getByRole("heading", { name: "Governed container review" })
      .compareDocumentPosition(insight!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Ask Copilot about remediation" }));
    expect(await screen.findByRole("dialog", { name: "Operations Copilot" })).toBeVisible();
    await user.click(within(screen.getByRole("dialog", { name: "Operations Copilot" })).getByRole("button", { name: /^Close$/ }));
    await user.click(
      screen.getByRole("checkbox", {
        name: "I acknowledge this is a non-executable review handoff",
      }),
    );
    await user.type(
      screen.getByRole("textbox", { name: "Review handoff reason" }),
      "Platform team review requested",
    );
    await user.click(
      screen.getByRole("button", { name: "Create governed review handoff" }),
    );

    await waitFor(() =>
      expect(createExposureHandoff).toHaveBeenCalledWith(
        {
          exposure_id: "exposure-image-1",
          reason: "Platform team review requested",
          risk_acknowledged: true,
          risk_exception_id: "",
        },
        {},
      ),
    );
    expect(await screen.findByText(/Audit ID:/)).toHaveTextContent(
      "exposure-handoff:generation-17:exposure-image-1",
    );
    expect(execute).not.toHaveBeenCalled();
  });

  it("shows no-safe-action container evidence without a mutation control", async () => {
    exposureHandoffs.mockResolvedValue(envelope({
      cases: [
        {
          handoff_id: "exposure-handoff:generation-17:exposure-image-2",
          exposure_id: "exposure-image-2",
          resource_key: `sha256:${"b".repeat(64)}`,
          weakness_key: "CVE-2026-0003",
          target_kind: "container_image",
          read_model_generation_id: "generation-17",
          outcome: "no_safe_action",
          outcome_reason: "Exact digest deployment evidence is unavailable.",
          direct_execution_supported: false,
          review_handoff: {
            target_kind: "container_image",
            safe_blast_radius_known: false,
          },
        },
      ],
      read_only: true,
      execution_transition: false,
    }));
    searchParams.current = new URLSearchParams(
      `handoff=${encodeURIComponent("exposure-handoff:generation-17:exposure-image-2")}`,
    );

    renderPage();

    expect(
      await screen.findByRole("heading", { name: "No safe container action" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Exact digest deployment evidence is unavailable."),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Create governed review handoff" }),
    ).not.toBeInTheDocument();
    expect(execute).not.toHaveBeenCalled();
  });

  it("records risk through the shared confirmation dialog with session-owned identity", async () => {
    searchParams.current = new URLSearchParams(
      `resource_key=${encodeURIComponent(TARGET)}&cve=CVE-2026-0001&generation=generation-17`,
    );
    const user = userEvent.setup();
    renderPage();
    await screen.findAllByText(/KB600001/);

    const invoker = screen.getByRole("button", { name: "Record risk exception" });
    await user.click(invoker);
    expect(
      screen.getByRole("heading", { name: "Record risk exception" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Session approver")).toHaveValue(
      "Authenticated session",
    );
    await user.type(screen.getByLabelText("Reason"), "Compensating control verified");
    await user.click(screen.getByRole("button", { name: "Record exception" }));

    await waitFor(() =>
      expect(acceptRisk).toHaveBeenCalledWith({
        cve_id: "CVE-2026-0001",
        server_id: TARGET,
        reason: "Compensating control verified",
        expires_at: undefined,
      }),
    );
    expect(await screen.findByText(/Audit ID:/)).toHaveTextContent("risk-audit-1");
    await user.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(invoker).toHaveFocus());
  });

  describe("read-only Copilot handoff (Plan 11-15)", () => {
    const MUTATION_CONTROL_NAMES = [
      "Approve",
      "Run",
      "Review and run",
      "Confirm run",
      "Record decision",
      "Retry",
      "Cancel",
      "Supersede",
    ];

    it("offers an advisory Copilot entry point that exposes no mutation control", async () => {
      workflow.mockResolvedValue(envelope(workflowFixture({ approvalCurrent: true })));
      searchParams.current = new URLSearchParams(
        `resource_key=${encodeURIComponent(TARGET)}`,
      );
      renderPage();
      await screen.findAllByText(/KB600001/);

      fireEvent.click(
        screen.getByRole("button", { name: /Ask Copilot about remediation/i }),
      );
      const drawer = await screen.findByRole("dialog", { name: "Operations Copilot" });

      // Advisory explanation starter is available inside the drawer...
      expect(
        within(drawer).getByRole("button", { name: /Explain this remediation plan/i }),
      ).toBeInTheDocument();
      // ...but no approval/execution/recovery mutation control lives in it.
      for (const name of MUTATION_CONTROL_NAMES) {
        expect(within(drawer).queryByRole("button", { name })).toBeNull();
      }
      // Opening Copilot never invokes a governed mutation endpoint.
      expect(approve).not.toHaveBeenCalled();
      expect(execute).not.toHaveBeenCalled();
    });

    it("keeps execution bound to the existing governed server endpoint, not Copilot", async () => {
      workflow.mockResolvedValue(envelope(workflowFixture({ approvalCurrent: true })));
      searchParams.current = new URLSearchParams(
        `resource_key=${encodeURIComponent(TARGET)}`,
      );
      renderPage();
      await screen.findAllByText(/KB600001/);

      // Open the advisory drawer first; it must not intercept governed controls.
      fireEvent.click(
        screen.getByRole("button", { name: /Ask Copilot about remediation/i }),
      );
      await screen.findByRole("dialog", { name: "Operations Copilot" });

      fireEvent.click(screen.getByRole("button", { name: /Run/ }));
      fillRunReason();
      fireEvent.click(screen.getByRole("button", { name: "Review and run" }));
      fireEvent.click(screen.getByRole("button", { name: "Confirm run" }));

      await waitFor(() => expect(execute).toHaveBeenCalledWith("plan-1", {
        preview_hash: "snapshot-hash-1",
        authorization_reason: "Operator confirmed this exact test snapshot.",
        run_mode: "role_approved",
      }, {}));
    });

    it("keeps deterministic cited evidence and the governed workflow available without Copilot narration", async () => {
      workflow.mockResolvedValue(envelope(workflowFixture({ approvalCurrent: true })));
      searchParams.current = new URLSearchParams(
        `resource_key=${encodeURIComponent(TARGET)}`,
      );
      renderPage();
      await screen.findAllByText(/KB600001/);

      // The deterministic governed surface renders with no narration provider.
      expect(
        screen.getByRole("button", { name: /Ask Copilot about remediation/i }),
      ).toBeInTheDocument();
      expect(screen.getAllByText(/Missing critical update/).length).toBeGreaterThan(0);
      expect(screen.getByRole("button", { name: /Run/ })).toBeInTheDocument();
    });
  });
});

describe("Phase 03.5: approval requirement satisfaction and authorization", () => {
  it("renders 0 of 0 requirements satisfied with no rows for a zero-requirement plan", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({ approvalRequirements: [] })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    expect(screen.getByText("0 of 0 requirements satisfied")).toBeInTheDocument();
    expect(screen.queryByText("Satisfied")).not.toBeInTheDocument();
    expect(screen.queryByText("Unmet")).not.toBeInTheDocument();
  });

  it("renders exactly one satisfied and one unmet row for a two-role SoD fixture", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalRequirements: [
        {
          policy_id: "change-control",
          role: "Change Manager",
          stage: "Planning",
          satisfied: false,
          unmet_reason: "wrong_role_decision",
          approval_evidence_required: ["Plan evidence reviewed"],
        },
        {
          policy_id: "security-review",
          role: "Security Response Owner",
          stage: "Planning",
          satisfied: true,
          approval_evidence_required: ["Risk assessment accepted"],
        },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    expect(screen.getByText("1 of 2 requirements satisfied")).toBeInTheDocument();
    expect(screen.getAllByText("Satisfied")).toHaveLength(1);
    expect(screen.getAllByText("Unmet")).toHaveLength(1);
    expect(
      screen.getByText(/A decision exists, but not from the required Change Manager\. This requirement remains unmet\./),
    ).toBeInTheDocument();
  });

  it("joins a single stale reason without a trailing conjunction", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalCurrent: true,
      approvalStatus: "stale",
      staleReasons: ["stale_action_version"],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    expect(
      screen.getByText(/but the plan's action version changed since\. A new decision is required before running\./),
    ).toBeInTheDocument();
  });

  it("joins two stale reasons with 'and'", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalCurrent: true,
      approvalStatus: "stale",
      staleReasons: ["stale_action_version", "stale_policy_version"],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    expect(
      screen.getByText(/the plan's action version changed and the approval policy was updated/),
    ).toBeInTheDocument();
  });

  it("shows the self-approval policy banner only when the policy flag is true", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({ allowSelfApproval: true })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    expect(screen.getByText(/Single-operator mode is enabled by environment policy/)).toBeInTheDocument();
  });

  it("renders no self-approval banner at all when the policy flag is false", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({ allowSelfApproval: false })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    expect(screen.queryByText(/Demo policy exception/)).not.toBeInTheDocument();
  });

  it("shows the self-approved audit badge only for a decision recorded self_approved:true", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalCurrent: true,
      execution: executionRecord(),
      approval: {
        requirements: [],
        decisions: [
          { decision_id: "RMD-1", decision: "approved", approver: "self@example.com", decided_at: "2026-09-03T00:00:00Z", self_approved: true, self_approval_policy_id: "demo-self-approval" },
          { decision_id: "RMD-2", decision: "approved", approver: "other@example.com", decided_at: "2026-09-02T00:00:00Z", self_approved: false },
        ],
        latest: { decision: "approved", approver: "self@example.com", decided_at: "2026-09-03T00:00:00Z" },
        current: true,
        status: "current",
        stale_reasons: [],
        can_approve: true,
        allow_self_approval: true,
      },
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Track outcome/ }));

    expect(screen.getAllByText("Self-approved")).toHaveLength(1);
  });

  it("disables Record decision with its exact reason when can_approve is false", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({ canApprove: false })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    expect(screen.getByRole("button", { name: "Record decision" })).toBeDisabled();
    expect(
      screen.getByText("You can review this approval but cannot record a decision. Ask an approver to record it."),
    ).toBeInTheDocument();
  });

  it("disables Review and run/Confirm run with its exact reason when can_operate is false, independent of can_approve", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({ approvalCurrent: true, canOperate: false })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Run/ }));

    expect(screen.getByRole("button", { name: "Review and run" })).toBeDisabled();
    expect(
      screen.getByText("You can approve work but cannot run it. Ask an operator to run this approved snapshot."),
    ).toBeInTheDocument();
    // can_approve is independently true in this fixture -- Record decision
    // (a different step) is unaffected by can_operate being false.
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
    expect(screen.getByRole("button", { name: "Record decision" })).toBeEnabled();
  });
});

describe("Phase 03.5 CR-05: stable per-role attestation in the approval UI", () => {
  it("requires an explicit role selection and disables Record decision until one is chosen when multiple unmet roles remain", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalRequirements: [
        {
          policy_id: "change-control",
          role: "Change Manager",
          role_id: "change-control:change-manager",
          stage: "Planning",
          satisfied: false,
          unmet_reason: "pending",
          approval_evidence_required: ["Plan evidence reviewed"],
        },
        {
          policy_id: "security-review",
          role: "Security Response Owner",
          role_id: "security-review:security-response-owner",
          stage: "Planning",
          satisfied: false,
          unmet_reason: "pending",
          approval_evidence_required: ["Risk assessment accepted"],
        },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    // Both unmet roles are offered, and the decision cannot be recorded
    // until one is explicitly selected (Phase 03.5 CR-05 fix: a decision
    // attests exactly one required role).
    expect(screen.getByRole("button", { name: "Record decision" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Rationale"), { target: { value: "CAB approved" } });
    fireEvent.change(screen.getByLabelText("Expires"), { target: { value: "2026-12-31" } });
    expect(screen.getByRole("button", { name: "Record decision" })).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/^Role for this decision/), {
      target: { value: "security-review:security-response-owner" },
    });
    expect(screen.getByRole("button", { name: "Record decision" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Record decision" }));

    await waitFor(() => expect(approve).toHaveBeenCalledWith(
      "plan-1",
      expect.objectContaining({
        decision: "approved",
        role_id: "security-review:security-response-owner",
      }),
      {},
    ));
    expect(screen.getByRole("button", { name: "Record decision" })).toBeInTheDocument();
    expect(screen.queryByText("Approved operation")).not.toBeInTheDocument();
  });

  it("auto-selects the single unmet role without requiring an explicit choice", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture()));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
    fireEvent.change(screen.getByLabelText("Rationale"), { target: { value: "CAB approved" } });
    fireEvent.change(screen.getByLabelText("Expires"), { target: { value: "2026-12-31" } });

    // Exactly one unmet role (the default single-row fixture) -- no
    // selection is required, and Record decision is immediately enabled.
    expect(screen.getByRole("button", { name: "Record decision" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Record decision" }));

    await waitFor(() => expect(approve).toHaveBeenCalledWith(
      "plan-1",
      expect.objectContaining({ decision: "approved", role_id: "Change Manager" }),
      {},
    ));
    expect(screen.getByText("Approved operation")).toBeInTheDocument();
  });

  it("discloses which decision and approver satisfied each requirement row", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalRequirements: [
        {
          policy_id: "change-control",
          role: "Change Manager",
          role_id: "change-control:change-manager",
          stage: "Planning",
          satisfied: true,
          approver: "change-manager@example.com",
          decision_id: "RMD-AAAA1111",
          approval_evidence_required: ["Plan evidence reviewed"],
        },
        {
          policy_id: "security-review",
          role: "Security Response Owner",
          role_id: "security-review:security-response-owner",
          stage: "Planning",
          satisfied: true,
          approver: "security-owner@example.com",
          decision_id: "RMD-BBBB2222",
          approval_evidence_required: ["Risk assessment accepted"],
        },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    // Two distinct rows, satisfied by two distinct decisions/approvers --
    // an operator must never be able to mistake one person's sign-off for
    // two-stakeholder governance (Phase 03.5 CR-05 fix).
    expect(screen.getByText(/change-manager@example.com/)).toBeInTheDocument();
    expect(screen.getByText(/RMD-AAAA1111/)).toBeInTheDocument();
    expect(screen.getByText(/security-owner@example.com/)).toBeInTheDocument();
    expect(screen.getByText(/RMD-BBBB2222/)).toBeInTheDocument();
  });
});

describe("Phase 03.6 Plan 04: Blocker Contract, Degradation Contract, and Verify-step honesty", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    searchParams.current = new URLSearchParams();
    remediationPlans.mockResolvedValue(envelope({
      plans: [
        {
          plan_id: "plan-1",
          action_version: "version-1",
          action_id: "controlled-patch-recovery",
          title: "Patch payroll database",
          status: "Draft",
          resource: { id: TARGET, name: "vm-payroll" },
          business_service: "Payroll",
        },
      ],
    }));
    approve.mockResolvedValue(envelope({ decision_id: "RMD-1", decision: "approved" }));
    execute.mockResolvedValue(envelope(executionRecord()));
    execution.mockResolvedValue(envelope(executionRecord()));
    retry.mockResolvedValue(envelope(executionRecord({ status: "running" })));
    cancel.mockResolvedValue(envelope(executionRecord({ status: "cancelled" })));
    supersede.mockResolvedValue(envelope(executionRecord({ status: "queued" })));
  });

  it("shows the workflow blockers instead of hiding unresolved eligibility", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      blockers: [{ code: "not_approved", step: "approve" }],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    expect(screen.getByText("Workflow blockers")).toBeInTheDocument();
    expect(screen.getAllByText("Blocked").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Approve").length).toBeGreaterThan(0);
  });

  it("shows unrecognized blockers and emits their diagnostic warning", async () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    workflow.mockResolvedValue(envelope(workflowFixture({
      blockers: [{ code: "totally_novel_code", step: "review" }],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    expect(screen.getAllByText("An unrecognized workflow condition (totally_novel_code) is blocking this step.").length).toBeGreaterThan(0);
    expect(warnSpy).toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
    fireEvent.click(screen.getByRole("button", { name: /Review impact/ }));

    expect(warnSpy).toHaveBeenCalled();
    warnSpy.mockRestore();
  });

  it("never renders already_succeeded as a blocker row and never triggers unrecognized-code telemetry for it", async () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    workflow.mockResolvedValue(envelope(workflowFixture({
      blockers: [{ code: "already_succeeded", step: "verify" }],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    expect(screen.queryByText("Workflow blockers")).not.toBeInTheDocument();
    expect(warnSpy).not.toHaveBeenCalled();
    warnSpy.mockRestore();
  });

  it("renders a degradation row above the Approve control with source, reason, counts, and freshness", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      degradation: [
        {
          source: "AUM patch inventory",
          availability: "degraded",
          reason: "AUM patch inventory evidence is degraded.",
          dropped_count: 3,
          unmatched_count: 2,
          freshness: "2026-09-01T00:00:00Z",
        },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    expect(screen.getByText("Degraded inputs")).toBeInTheDocument();
    expect(screen.getByText("Degraded")).toBeInTheDocument();
    expect(screen.getByText("AUM patch inventory")).toBeInTheDocument();
    expect(screen.getByText("AUM patch inventory evidence is degraded.")).toBeInTheDocument();
    expect(screen.getByText("3 evidence row(s) dropped, 2 unmatched for this scope.")).toBeInTheDocument();
    expect(screen.getByText("Last known good: 2026-09-01T00:00:00Z")).toBeInTheDocument();
  });

  it("renders no degradation section at all when the array is empty", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({ degradation: [] })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    expect(screen.queryByText("Degraded inputs")).not.toBeInTheDocument();
  });

  it("omits the counts clause entirely when both dropped_count and unmatched_count are zero/absent", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      degradation: [
        {
          source: "Vulnerability evidence (AUM/Defender)",
          availability: "unavailable",
          reason: "Vulnerability evidence is unavailable.",
        },
      ],
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));

    expect(screen.getByText("Vulnerability evidence is unavailable.")).toBeInTheDocument();
    expect(screen.queryByText(/evidence row\(s\) dropped/)).not.toBeInTheDocument();
    expect(screen.getByText("Freshness: unknown")).toBeInTheDocument();
  });

  it("renders the pre-submission honesty sentence when provider_submitted is false and failure_details is populated", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "failed",
        outcome: "failed",
        failure_details: "No execution identity configured",
        provider_submitted: false,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getByText(
      "Blocked before submission: No execution identity configured. No change was sent to the provider.",
    )).toBeInTheDocument();
  });

  it("renders the post-submission honesty sentence when provider_submitted is true and failure_details is populated", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "failed",
        outcome: "failed",
        failure_details: "Provider rejected the update",
        provider_submitted: true,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getByText("Submitted; provider reported: Provider rejected the update.")).toBeInTheDocument();
  });

  it("renders the closed pre-submission fallback sentence when failure_details is empty, never dangling punctuation", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "failed",
        outcome: "failed",
        failure_details: "",
        provider_submitted: false,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getByText(
      "Blocked before submission: no failure detail was recorded for this attempt. No change was sent to the provider.",
    )).toBeInTheDocument();
  });

  it("renders the closed post-submission fallback sentence when failure_details is empty", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "failed",
        outcome: "failed",
        failure_details: "",
        provider_submitted: true,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getByText(
      "Submitted; the provider did not return failure detail for this attempt.",
    )).toBeInTheDocument();
  });
});

describe("Phase 03.6 Plan 05: Recovery Controls, Reconciliation Summary, and Lineage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    searchParams.current = new URLSearchParams();
    remediationPlans.mockResolvedValue(envelope({
      plans: [
        {
          plan_id: "plan-1",
          action_version: "version-1",
          action_id: "controlled-patch-recovery",
          title: "Patch payroll database",
          status: "Draft",
          resource: { id: TARGET, name: "vm-payroll" },
          business_service: "Payroll",
        },
      ],
    }));
    approve.mockResolvedValue(envelope({ decision_id: "RMD-1", decision: "approved" }));
    execute.mockResolvedValue(envelope(executionRecord()));
    execution.mockResolvedValue(envelope(executionRecord()));
    retry.mockResolvedValue(envelope(executionRecord({ status: "running" })));
    cancel.mockResolvedValue(envelope(executionRecord({ status: "cancelled" })));
    supersede.mockResolvedValue(envelope(executionRecord({ status: "queued" })));
    abandon.mockResolvedValue(envelope(executionRecord({
      status: "failed",
      outcome: "unknown",
      failure_class: "operator_abandoned_without_provider_cancellation",
      abandoned: true,
      provider_cancelled: false,
    })));
  });

  it("renders only Cancel when cancellable is true and retryable/supersedable are false, and completes the confirm flow", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({ status: "queued", cancellable: true, retryable: false, supersedable: false }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getByRole("button", { name: "Cancel request" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry approved snapshot" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Supersede this execution" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Cancel request" }));
    expect(screen.getByRole("alertdialog", { name: "Confirm cancel" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm cancel" }));

    await waitFor(() => expect(cancel).toHaveBeenCalledWith("RME-1", {}));
  });

  it("offers Cancel request for a provider-confirmed cancellable SRE review", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "running",
        provider: "sre-agent",
        provider_job_id: "https://sre.example/api/v1/threads/thread-123",
        cancellable: true,
        retryable: false,
        supersedable: false,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    fireEvent.click(screen.getByRole("button", { name: "Cancel request" }));

    expect(screen.getByText(/pending Azure SRE Agent approval will be rejected/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm cancel" }));
    await waitFor(() => expect(cancel).toHaveBeenCalledWith("RME-1", {}));
  });

  it("shows and approves only the exact typed SRE CLI review command", async () => {
    const command = (
      "az connectedmachine install-patches --ids /subscriptions/sub-1/"
      + "resourceGroups/rg/providers/Microsoft.HybridCompute/machines/vm-1 "
      + "--windows-parameters '{\"kbNumbersToInclude\":[\"5122874\"]}' "
      + "--maximum-duration PT2H --reboot-setting IfRequired --no-wait true"
    );
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "running",
        provider: "sre-agent",
        provider_job_id: "https://sre.example/api/v1/threads/thread-123",
        provider_reviewable: true,
        provider_review: {
          kind: "az_cli_execution",
          execution_id: "cli-execution-1",
          status: "pending",
          command,
          required_scopes: null,
        },
        cancellable: true,
        retryable: false,
        supersedable: false,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();

    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getAllByText(command)).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Approve submission" }));
    expect(screen.getByRole(
      "alertdialog",
      { name: "Confirm provider submission" },
    )).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm submission" }));

    await waitFor(() => expect(approveProviderReview).toHaveBeenCalledWith(
      "RME-1",
      {},
    ));
  });

  it("renders only Supersede when supersedable is true, with a required reason before Confirm supersede is enabled", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({ status: "failed", cancellable: false, retryable: false, supersedable: true }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getByRole("button", { name: "Supersede this execution" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel request" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Supersede this execution" }));
    const confirmButton = screen.getByRole("button", { name: "Confirm supersede" });
    expect(confirmButton).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Root cause fixed; superseding" } });
    expect(confirmButton).toBeEnabled();
    fireEvent.click(confirmButton);

    await waitFor(() => expect(supersede).toHaveBeenCalledWith("RME-1", "Root cause fixed; superseding", {}));
  });

  it("renders no recovery-control button when all three are false and the execution is non-terminal", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({ status: "running", cancellable: false, retryable: false, supersedable: false }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.queryByRole("button", { name: "Cancel queued execution" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry approved snapshot" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Supersede this execution" })).not.toBeInTheDocument();
  });

  it("renders the shared blocker vocabulary explanation when a supersede click is refused server-side by a race", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({ status: "failed", cancellable: false, retryable: false, supersedable: true }),
    })));
    const raceError = new ApiError(409, "conflict", "execution_active", { reason: "execution_active" });
    supersede.mockRejectedValueOnce(raceError);
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));
    fireEvent.click(screen.getByRole("button", { name: "Supersede this execution" }));
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Attempting supersede" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm supersede" }));

    await waitFor(() => expect(screen.getByText(
      "This execution is still active and cannot be superseded until it reaches a terminal failed or cancelled state.",
    )).toBeInTheDocument());
  });

  it("logs unknown-code telemetry (WR-02) when a supersede race refusal returns a reason RecoveryControls has never seen via workflow.blockers[]", async () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({ status: "failed", cancellable: false, retryable: false, supersedable: true }),
    })));
    // This reason is deliberately absent from workflow.blockers[] and from
    // BLOCKER_VOCABULARY -- RecoveryControls's ineligibility callout is the
    // *only* call site that ever sees it, so a telemetry event here proves
    // WR-02's centralization actually reaches this call site independently
    // of WorkflowBlockers/stepBlockerEcho.
    const raceError = new ApiError(409, "conflict", "supersede_race_novel_reason", { reason: "supersede_race_novel_reason" });
    supersede.mockRejectedValueOnce(raceError);
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));
    fireEvent.click(screen.getByRole("button", { name: "Supersede this execution" }));
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Attempting supersede" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm supersede" }));

    await waitFor(() => expect(screen.getByText(
      "An unrecognized workflow condition (supersede_race_novel_reason) is blocking this step.",
    )).toBeInTheDocument());
    expect(warnSpy).toHaveBeenCalledWith("remediation.blocker.unknown_code", { code: "supersede_race_novel_reason" });
    warnSpy.mockRestore();
  });

  it("renders remaining/submitted attempts, verification deadline, and next check regardless of which recovery controls are visible", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "running",
        cancellable: false,
        retryable: false,
        supersedable: false,
        remaining_attempts: 2,
        submitted_attempt_count: 1,
        verification_deadline_at: "2026-09-05T00:00:00Z",
        next_verification_at: "2026-09-04T00:05:00Z",
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(within(screen.getByText("Attempts remaining").closest("div") as HTMLElement).getByText("2")).toBeInTheDocument();
    expect(within(screen.getByText("Submitted attempts").closest("div") as HTMLElement).getByText("1")).toBeInTheDocument();
    expect(screen.getByText("Verification deadline")).toBeInTheDocument();
    expect(screen.getByText(/Next automatic check:/)).toBeInTheDocument();
  });

  it("renders the reconciled_incomplete sentence with KB count and code-formatted list, plus a Confirmed cleared line when kbs_cleared is non-empty", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "succeeded",
        outcome: "succeeded",
        cancellable: false,
        retryable: false,
        supersedable: false,
        evidence_reconciliation: {
          status: "reconciled_incomplete",
          kbs_cleared: ["KB600001"],
          kbs_remaining: ["KB600002"],
          assessed_at: "2026-09-04T00:00:00Z",
        },
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getByText("Provider reported success, but 1 patch(es) remain present: KB600002.")).toBeInTheDocument();
    expect(screen.getByText("Confirmed cleared: KB600001.")).toBeInTheDocument();
  });

  it("offers Start a new run only for terminal reconciled-incomplete evidence and returns to Approve without executing", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalCurrent: true,
      execution: executionRecord({
        status: "succeeded",
        outcome: "succeeded",
        cancellable: false,
        retryable: false,
        supersedable: false,
        evidence_reconciliation: {
          status: "reconciled_incomplete",
          kbs_cleared: [],
          kbs_remaining: ["KB600001"],
          assessed_at: "2026-09-04T00:00:00Z",
        },
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
    fireEvent.click(screen.getByRole("button", { name: "Record decision" }));
    expect(screen.getByText("Enter the approval rationale.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Run/ }));
    fillRunReason();
    fireEvent.click(screen.getByRole("button", { name: "Review and run" }));
    expect(screen.getByRole("alertdialog", { name: "Confirm governed execution" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));
    fireEvent.click(screen.getByRole("button", { name: "Start a new run" }));

    expect(screen.getByRole("heading", { name: "Approve" })).toBeInTheDocument();
    expect(screen.getByText(
      "A fresh approval decision is required before another run can start.",
    )).toBeInTheDocument();
    expect(screen.queryByText("Enter the approval rationale.")).not.toBeInTheDocument();
    expect(execute).not.toHaveBeenCalled();
    expect(approve).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /Run/ }));
    expect(screen.getByRole("button", { name: "Review and run" })).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog", { name: "Confirm governed execution" })).not.toBeInTheDocument();
  });

  it.each([
    ["failed", "provider_rejected"],
    ["cancelled", "operator_cancelled"],
  ])("offers Start a new run for terminal non-ambiguous %s execution without calling the provider", async (status, failureClass) => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      approvalCurrent: true,
      execution: executionRecord({
        status,
        outcome: status,
        failure_class: failureClass,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);

    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));
    fireEvent.click(screen.getByRole("button", { name: "Start a new run" }));

    expect(screen.getByRole("heading", { name: "Approve" })).toBeInTheDocument();
    expect(screen.getByText(
      "A fresh approval decision is required before another run can start.",
    )).toBeInTheDocument();
    expect(execute).not.toHaveBeenCalled();
    expect(approve).not.toHaveBeenCalled();
  });

  it.each([
    ["queued", "reconciled_incomplete", ""],
    ["running", "reconciled_incomplete", ""],
    ["retrying", "reconciled_incomplete", ""],
    ["succeeded", "reconciled_clean", ""],
    ["failed", "unreconciled_timed_out", "submission_ambiguous"],
    ["cancelled", "", "submission_ambiguous"],
    ["succeeded", "reconciled_incomplete", "submission_ambiguous"],
  ])("does not offer Start a new run for %s execution with %s evidence and %s failure class", async (status, reconciliationStatus, failureClass) => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status,
        failure_class: failureClass,
        evidence_reconciliation: {
          status: reconciliationStatus,
          kbs_cleared: [],
          kbs_remaining: [],
          assessed_at: "2026-09-04T00:00:00Z",
        },
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.queryByRole("button", { name: "Start a new run" })).not.toBeInTheDocument();
  });

  it("renders nothing from the Reconciliation section when evidence_reconciliation is absent or status is empty", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({ status: "succeeded", outcome: "succeeded" }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.queryByText(/Reconciliation/)).not.toBeInTheDocument();
  });

  it("renders lineage text for supersedes and superseded_by as plain monospace text, not a link", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        supersedes: "RME-0",
        superseded_by: "RME-2",
        superseded_reason: "Retry budget exhausted",
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getByText(/Supersedes execution/)).toBeInTheDocument();
    expect(screen.getAllByText("RME-0").length).toBeGreaterThan(0);
    expect(screen.getByText(/Superseded by execution/)).toBeInTheDocument();
    expect(screen.getAllByText("RME-2").length).toBeGreaterThan(0);
    expect(screen.queryByRole("link", { name: /RME-0|RME-2/ })).not.toBeInTheDocument();
  });

  it("wires a Check reconciliation manual button beside the pending row that performs a one-off fetch without resuming automatic polling", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "succeeded",
        outcome: "succeeded",
        cancellable: false,
        retryable: false,
        supersedable: false,
        evidence_reconciliation: {
          status: "pending",
          kbs_cleared: [],
          kbs_remaining: [],
          assessed_at: "",
        },
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    const initialCalls = execution.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Check reconciliation" }));

    await waitFor(() => expect(execution.mock.calls.length).toBe(initialCalls + 1));
    expect(execution).toHaveBeenLastCalledWith("RME-1", {});
  });

  it("renders Abandon request for a quiescent SRE thread and completes the confirm flow with the non-cancellation copy", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "running",
        provider: "sre-agent",
        provider_job_id: "https://sre.example/api/v1/threads/thread-123",
        cancellable: false,
        retryable: false,
        supersedable: false,
        can_abandon: true,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.getByRole("button", { name: "Abandon request" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Abandon request" }));
    expect(screen.getByRole("alertdialog", { name: "Confirm abandon" })).toBeInTheDocument();
    expect(screen.getByText(/only stops local tracking here/)).toBeInTheDocument();
    expect(screen.getByText((_text, node) => (
      node?.tagName === "P"
      && (node?.textContent ?? "").includes("does not cancel any Azure SRE Agent provider work")
    ))).toBeInTheDocument();
    expect(screen.getByText((_text, node) => (
      node?.tagName === "P"
      && (node?.textContent ?? "").includes("only offered when no provider action or approval exists")
    ))).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Confirm abandon" }));

    await waitFor(() => expect(abandon).toHaveBeenCalledWith("RME-1", {}));
  });

  it("does not render Abandon request when can_abandon is false", async () => {
    workflow.mockResolvedValue(envelope(workflowFixture({
      execution: executionRecord({
        status: "running",
        provider: "sre-agent",
        provider_job_id: "https://sre.example/api/v1/threads/thread-123",
        cancellable: false,
        retryable: false,
        supersedable: false,
        can_abandon: false,
      }),
    })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.queryByRole("button", { name: "Abandon request" })).not.toBeInTheDocument();
  });

  it("exposes Start a new run after a successful abandon terminalizes the execution", async () => {
    const runningExecution = executionRecord({
      status: "running",
      provider: "sre-agent",
      provider_job_id: "https://sre.example/api/v1/threads/thread-123",
      cancellable: false,
      retryable: false,
      supersedable: false,
      can_abandon: true,
    });
    const abandonedExecution = executionRecord({
      status: "failed",
      outcome: "unknown",
      failure_class: "operator_abandoned_without_provider_cancellation",
      abandoned: true,
      provider_cancelled: false,
      can_abandon: false,
    });
    workflow.mockResolvedValue(envelope(workflowFixture({ execution: runningExecution })));
    searchParams.current = new URLSearchParams(`resource_key=${encodeURIComponent(TARGET)}`);
    renderPage();
    await screen.findAllByText(/KB600001/);
    fireEvent.click(screen.getByRole("button", { name: /Verify/ }));

    expect(screen.queryByRole("button", { name: "Start a new run" })).not.toBeInTheDocument();

    // The refetch triggered by a successful abandon (per the recovery
    // control contract) must see the now-terminalized record, not the
    // still-running snapshot it started with.
    workflow.mockResolvedValue(envelope(workflowFixture({ execution: abandonedExecution })));

    fireEvent.click(screen.getByRole("button", { name: "Abandon request" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm abandon" }));

    await waitFor(() => expect(abandon).toHaveBeenCalledWith("RME-1", {}));
    await waitFor(() => expect(screen.getByRole("button", { name: "Start a new run" })).toBeInTheDocument());
  });
});

describe("usePollingBackoff (Bounded Polling Contract)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("stops after exactly 40 requests when elapsed time under the stub never approaches the 600000ms ceiling", () => {
    let clock = 0;
    const now = () => {
      clock += 1;
      return clock;
    };
    const onPoll = vi.fn();
    const { result } = renderHook(() =>
      usePollingBackoff({ active: true, resetKey: "exec-request-ceiling", onPoll, now }));

    for (let i = 0; i < 40; i += 1) {
      act(() => {
        vi.runOnlyPendingTimers();
      });
    }

    expect(onPoll).toHaveBeenCalledTimes(40);
    expect(result.current.paused).toBe(true);
    expect(result.current.requestCount).toBe(40);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("stops immediately once 600000ms has elapsed under the stub, independent of request count", () => {
    const start = 1_000_000;
    let jumped = false;
    const now = vi.fn(() => (jumped ? start + 600_000 : start));
    const onPoll = vi.fn();
    const { result } = renderHook(() =>
      usePollingBackoff({ active: true, resetKey: "exec-elapsed-ceiling", onPoll, now }));

    // First scheduled poll (1500ms delay) fires normally.
    act(() => {
      vi.advanceTimersByTime(1500);
    });
    expect(onPoll).toHaveBeenCalledTimes(1);

    // The clock stub now reports 600000ms elapsed since the first poll.
    // The already-scheduled 2nd poll still fires (timers are driven by
    // the fixed backoff sequence, not by `now()`), but the ceiling check
    // that runs immediately afterward must stop any further poll from
    // ever being scheduled -- proving the elapsed-time ceiling fires on
    // its own, independent of request count (well under the 40-request
    // ceiling).
    jumped = true;
    act(() => {
      vi.advanceTimersByTime(3000);
    });

    expect(result.current.paused).toBe(true);
    expect(onPoll).toHaveBeenCalledTimes(2);
    expect(onPoll.mock.calls.length).toBeLessThan(40);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("stops automatically on terminal status transition with no ceiling message", () => {
    const onPoll = vi.fn();
    const { result, rerender } = renderHook(
      ({ active }: { active: boolean }) =>
        usePollingBackoff({ active, resetKey: "exec-terminal", onPoll }),
      { initialProps: { active: true } },
    );

    act(() => {
      vi.advanceTimersByTime(1500);
    });
    expect(onPoll).toHaveBeenCalledTimes(1);

    act(() => {
      rerender({ active: false });
    });
    act(() => {
      vi.advanceTimersByTime(100_000);
    });

    expect(onPoll).toHaveBeenCalledTimes(1);
    expect(result.current.paused).toBe(false);
  });

  it("resets the poll counter and elapsed clock when resetKey changes (a fresh execution gets its own full budget)", () => {
    let clock = 0;
    const now = () => {
      clock += 1;
      return clock;
    };
    const onPoll = vi.fn();
    const { result, rerender } = renderHook(
      ({ resetKey }: { resetKey: string }) =>
        usePollingBackoff({ active: true, resetKey, onPoll, now }),
      { initialProps: { resetKey: "exec-reset-a" } },
    );

    for (let i = 0; i < 40; i += 1) {
      act(() => {
        vi.runOnlyPendingTimers();
      });
    }
    expect(result.current.paused).toBe(true);
    expect(result.current.requestCount).toBe(40);

    act(() => {
      rerender({ resetKey: "exec-reset-b" });
    });

    expect(result.current.paused).toBe(false);
    expect(result.current.requestCount).toBe(0);
  });
});
