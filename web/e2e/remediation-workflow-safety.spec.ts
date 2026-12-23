import { expect, test } from "@playwright/test";

/**
 * Phase 03.6 Plan 06: Playwright E2E infrastructure for the remediation
 * workflow-safety surface (blockers, degradation, patch-selection refusal,
 * recovery controls). Every spec here mocks its own `/api/v1/**` responses
 * -- the real Python API is never required to run this suite.
 *
 * Fixture shapes are copied (not imported) from
 * `web/src/app/remediation/page.test.tsx`'s `workflowFixture()`/
 * `executionRecord()` helpers so mocked data stays consistent with what the
 * Vitest component tests already prove -- importing across the
 * Vitest/Playwright test-runner boundary is not supported.
 */

const TARGET = "/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-payroll";

test("loads the /remediation page and shows 'Fix safely, one step at a time' via dev-token auth", async ({ page }) => {
  await page.route("**/api/v1/**", (route) =>
    route.fulfill({ json: { data: { plans: [] }, evidence: [], scope: {} } }));

  await page.goto("/remediation");

  await expect(page.getByRole("heading", { name: "Fix safely, one step at a time" })).toBeVisible();
});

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

function planListFixture() {
  return {
    plans: [
      {
        plan_id: "plan-1",
        action_version: "version-1",
        action_id: "controlled-patch-recovery",
        title: "Patch payroll database",
        status: "Draft",
        resource: { id: TARGET, name: "vm-payroll" },
        business_service: "Payroll",
        remediation_context: { target_id: TARGET, cve_ids: [], patch_ids: ["KB600001", "KB600002"] },
      },
    ],
  };
}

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
      remediation_context: { target_id: TARGET, cve_ids: [], patch_ids: ["KB600001", "KB600002"] },
      risk_assessment: { overall_risk: { level: "high" } },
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
      requirements: [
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
      status: overrides.approvalCurrent ? "current" : "none",
      stale_reasons: [],
      can_approve: true,
    },
    execution,
    executions: execution ? [execution] : [],
    steps: [
      { id: "select", label: "Select fix", status: "complete" },
      { id: "review", label: "Review & run", status: execution ? "complete" : "current" },
      { id: "verify", label: "Track outcome", status: execution ? "current" : "pending" },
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

test.describe("Phase 03.6 workflow-safety surface (real browser)", () => {
  test("one operator reviews the selected patch and confirms one run without per-role decisions", async ({ page }) => {
    let approvalCalls = 0;
    await page.route("**/api/v1/**", route => route.fulfill({ json: envelope({}) }));
    await page.route("**/remediation-plans**", route => route.fulfill({ json: envelope(planListFixture()) }));
    await page.route("**/remediation/plans/*/workflow**", route => route.fulfill({
      json: envelope(workflowFixture({
        availablePatches: [
          { patch_id: "KB600001", title: "Selected security update" },
          { patch_id: "KB600002", title: "Another update" },
        ],
      })),
    }));
    await page.route("**/remediation/plans/*/decisions**", route => {
      approvalCalls += 1;
      return route.fulfill({ json: envelope({}) });
    });
    await page.route("**/remediation/plans/*/execute**", route =>
      route.fulfill({ status: 202, json: envelope(executionRecord()) }));

    await page.goto(`/remediation?kb=KB600001&resource_key=${encodeURIComponent(TARGET)}`);
    await expect(page.getByRole("checkbox").nth(0)).toBeChecked();
    await expect(page.getByRole("checkbox").nth(1)).not.toBeChecked();
    await expect(page.getByRole("heading", { name: "Approval requirements" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /^\d (Approve|Run) / })).toHaveCount(0);
    await page.getByLabel("Authorization reason").fill("Approved selected patch for this VM.");
    await page.getByRole("button", { name: "Review patch approval" }).click();
    const confirmation = page.getByRole("alertdialog", { name: "Confirm single-operator execution" });
    await expect(confirmation).toContainText(TARGET);
    await expect(confirmation).toContainText("KB600001");
    await expect(confirmation).not.toContainText("KB600002");
    const submission = page.waitForRequest(request =>
      request.method() === "POST" && request.url().includes("/remediation/plans/plan-1/execute"));
    await confirmation.getByRole("button", { name: "Approve patches and run once" }).click();
    expect((await submission).postDataJSON()).toEqual({
      preview_hash: "snapshot-hash-1",
      authorization_reason: "Approved selected patch for this VM.",
      run_mode: "self_approval",
    });
    await expect(page.locator("code:visible").filter({ hasText: "RME-1" })).toBeVisible();
    expect(approvalCalls).toBe(0);
  });

  test("renders the blocker panel and degradation panel, with degradation preceding the approval control in DOM order", async ({ page }) => {
    await page.route("**/remediation-plans**", (route) =>
      route.fulfill({ json: envelope(planListFixture()) }));
    await page.route("**/remediation/plans/*/workflow**", (route) =>
      route.fulfill({ json: envelope(workflowFixture({
        blockers: [{ code: "plan_evidence_missing", step: "review" }],
        degradation: [
          {
            source: "AUM patch inventory",
            availability: "unavailable",
            reason: "AUM patch inventory evidence is unavailable.",
          },
        ],
      })) }));

    await page.goto("/remediation");
    await page.getByRole("button", { name: "Patch payroll database" }).click();

    await page.getByText("1 reported blockers; eligibility reason recorded", { exact: true }).click();
    await expect(page.getByText("not_approved", { exact: true })).toBeVisible();
    await expect(page.getByText(/Plan Evidence Missing/)).toBeVisible();
    await expect(page.getByText("AUM patch inventory evidence is unavailable.", { exact: true })).toBeVisible();

    const degradationBox = await page.locator(".remediation-degradation").boundingBox();
    const approvalBox = await page.getByRole("button", { name: "Review patch approval" }).boundingBox();
    expect(degradationBox).not.toBeNull();
    expect(approvalBox).not.toBeNull();
    if (degradationBox && approvalBox) {
      expect(degradationBox.y).toBeLessThan(approvalBox.y);
    }
  });

  test.describe("Exact Exposure patch handoff", () => {
    for (const width of [375, 1912, 2560]) {
      test(`keeps an unsupported CVE separate from VM patch plans at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height: 1080 });
        let workflowRequests = 0;
        await page.route("**/api/v1/**", route => route.fulfill({ json: envelope({}) }));
        await page.route("**/remediation-plans**", route => route.fulfill({ json: envelope(planListFixture()) }));
        await page.route("**/remediation/plans/*/workflow**", route => {
          workflowRequests += 1;
          return route.fulfill({ json: envelope(workflowFixture()) });
        });
        await page.goto("/remediation?cve=CVE-2026-102268&generation=origin-gold");
        await expect(page.getByText("No matching remediation plan", { exact: true })).toBeVisible();
        await expect(page.getByRole("button", { name: /Patch payroll database/ })).toHaveCount(0);
        expect(workflowRequests).toBe(0);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
        await page.screenshot({ path: test.info().outputPath(`unsupported-cve-${width}.png`), fullPage: true });
      });

      test(`preserves exact KB selection and blocked ownership at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height: 1080 });
        const patchQueries: string[][] = [];
        await page.route("**/api/v1/**", route => route.fulfill({ json: envelope({}) }));
        await page.route("**/remediation-plans**", route => route.fulfill({ json: envelope(planListFixture()) }));
        await page.route("**/remediation/plans/*/workflow**", route => {
          patchQueries.push(new URL(route.request().url()).searchParams.getAll("patch_id"));
          return route.fulfill({ json: envelope(workflowFixture({
            business_decision: {
              ...workflowFixture().business_decision,
              unknowns: ["Business ownership is unknown for this target."],
            },
            availablePatches: [
              { patch_id: "KB600001", title: "Handed-off update", source: "derived:open-findings", reboot_required: null },
              { patch_id: "KB600002", title: "Another update", source: "derived:open-findings", reboot_required: null },
            ],
          })) });
        });
        await page.goto(`/remediation?kb=KB600001&resource_key=${encodeURIComponent(TARGET)}`);
        await expect(page.getByText("Decision evidence needs review", { exact: true })).toBeVisible();
        await expect(page.getByRole("button", { name: /2 Review & run Blocked/ })).toBeVisible();
        expect(patchQueries).toEqual([["KB600001"]]);
        await expect(page.getByRole("checkbox").nth(0)).toBeChecked();
        await expect(page.getByRole("checkbox").nth(1)).not.toBeChecked();
        await expect(page.getByRole("button", { name: "Review patch approval", exact: true })).toHaveCount(0);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
        await page.screenshot({ path: test.info().outputPath(`kb-owner-review-${width}.png`), fullPage: true });
      });
    }
  });

  test("refuses to deselect the last remaining checked patch in a real browser (CR-07)", async ({ page }) => {
    await page.route("**/remediation-plans**", (route) =>
      route.fulfill({ json: envelope(planListFixture()) }));
    await page.route("**/remediation/plans/*/workflow**", (route) =>
      route.fulfill({ json: envelope(workflowFixture({
        availablePatches: [
          { patch_id: "KB600001", title: "Critical security update", severity: "Critical" },
          { patch_id: "KB600002", title: "Optional feature update", severity: "Low" },
        ],
      })) }));

    await page.goto("/remediation");
    await page.getByRole("button", { name: "Patch payroll database" }).click();

    const checkboxes = page.getByRole("checkbox");
    await expect(checkboxes).toHaveCount(2);
    await checkboxes.nth(1).click();
    await expect(checkboxes.nth(0)).toBeChecked();
    await expect(checkboxes.nth(1)).not.toBeChecked();
    await checkboxes.nth(0).click();

    await expect(checkboxes.nth(0)).toBeChecked();
    await expect(checkboxes.nth(1)).not.toBeChecked();
    await expect(page.getByText(
      "At least one patch must remain selected for this plan to be approved. Select a patch below, or use the mode line above to restore all eligible patches.",
    )).toBeVisible();
  });

  test("shows only the Cancel queued execution button when cancellable is true and retryable/supersedable are false", async ({ page }) => {
    await page.route("**/remediation-plans**", (route) =>
      route.fulfill({ json: envelope(planListFixture()) }));
    await page.route("**/remediation/plans/*/workflow**", (route) =>
      route.fulfill({ json: envelope(workflowFixture({
        execution: executionRecord({ status: "queued", cancellable: true, retryable: false, supersedable: false }),
      })) }));

    await page.goto("/remediation");
    await page.getByRole("button", { name: "Patch payroll database" }).click();
    await page.getByRole("button", { name: /Track outcome/ }).first().click();

    await expect(page.getByRole("button", { name: "Cancel request", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Retry approved snapshot" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Supersede this execution" })).toHaveCount(0);
  });
});
