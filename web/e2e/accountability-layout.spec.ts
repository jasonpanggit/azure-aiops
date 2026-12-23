import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";
import {
  buildAccessSignals, buildCostSignals, buildEnterpriseSettings, buildEvidencePack,
  buildHealthResources, buildHealthSnapshot,
} from "../src/test/accountability-fixtures";

const warning = "Coverage is limited to the authorized subscription; review source gaps.";
const envelope = (data: unknown) => ({
  data, scope: { subscription: ["sub-accountability"] }, knowledge_version: "accountability-layout",
  warnings: [warning],
  evidence: [{ source_engine: "ARG", source_table: "observed", timestamp: "2026-09-20T12:00:00Z", confidence: "low", freshness: "stale" }],
});

async function mockSources(page: Page, unavailable: string[] = [], emptyInventory = false, longHealthText = false) {
  const cost = buildCostSignals();
  const access = buildAccessSignals();
  const resources = emptyInventory ? [] : buildHealthResources().map((resource, index) => longHealthText ? {
    ...resource,
    resource_name: index === 0 ? `payments${"production".repeat(12)}` : resource.resource_name,
    resource_group: `resourcegroup${"production".repeat(12)}`,
  } : resource);
  const enterprise = buildEnterpriseSettings();
  let settings = {
    ...enterprise,
    patch_execution_state: "disabled",
    agent_policy: {
      ...enterprise.agent_policy,
      patch_execution_enabled: false,
    },
  };
  await page.route("**/api/v1/**", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/v1", "");
    if (unavailable.includes(path)) return route.fulfill({
      status: 503, json: { error: { code: "upstream_unavailable", message: `Source unavailable: ${path}` } },
    });
    if (path === "/resource-health/resource") {
      const resource = resources.find((item) => item.resource_id === url.searchParams.get("resource_id"));
      if (!resource || resource.resource_name === "payments-worker-1") {
        return route.fulfill({
          status: 503, json: { error: { code: "upstream_unavailable", message: longHealthText
            ? `Metrics are unavailable for this resource. Reference: ${"diagnostic".repeat(18)}`
            : "Metrics are unavailable for this resource." } },
        });
      }
      return route.fulfill({ json: envelope(buildHealthSnapshot(resource)) });
    }
    if (path === "/governance/settings" && request.method() === "PATCH") {
      const change = request.postDataJSON();
      if (change.expected_revision !== settings.revision) return route.fulfill({
        status: 409, json: { error: { code: "revision_conflict", message: "Reload the current settings revision." } },
      });
      settings = {
        ...settings,
        onboarding_policy: { ...settings.onboarding_policy, ...change.changes.onboarding_policy },
        agent_policy: { ...settings.agent_policy, ...change.changes.agent_policy },
        patch_execution_state: (change.changes.agent_policy?.patch_execution_enabled
          ?? settings.agent_policy.patch_execution_enabled) ? "enabled" : "disabled",
        revision: settings.revision! + 1,
      };
    }
    const data: Record<string, unknown> = {
      "/subscription-connections": [],
      "/governance/finops/summary": cost.summary,
      "/governance/finops/opportunities": { opportunities: cost.opportunities, count: 23 },
      "/governance/finops/waste": { waste: cost.waste, count: 23 },
      "/governance/finops/attribution": { groups: cost.groups, count: 23, dimension: url.searchParams.get("dimension") },
      "/governance/identity/summary": access.summary,
      "/governance/identity/principals": { principals: access.principals, count: 23 },
      "/governance/identity/subscription-owners": { owners: access.owners, count: 23 },
      "/governance/identity/stale-access": { assignments: access.assignments, count: 23 },
      "/governance/identity/non-human": { identities: access.identities, count: 23 },
      "/governance/spn/credentials": { credentials: access.credentials, summary: access.spnSummary, count: 23 },
      "/governance/access-reviews": { audiences: ["executive", "service_owner"] },
      "/governance/access-reviews/executive": buildEvidencePack(),
      "/governance/access-reviews/service_owner": buildEvidencePack("service_owner"),
      "/governance/exports": { kinds: ["identity", "network"] },
      "/governance/exports/identity": buildEvidencePack("identity"),
      "/governance/settings": settings,
      "/inventory/resources": { resources, family_availability: {}, requested_scope: {}, query_version: "inventory-resources-v1" },
      "/copilot/investigate-context": {
        synthesis: { narration: "Review source gaps with the accountable owner." },
        findings: [], synthesis_mode: "foundry", warnings: [warning],
      },
      "/copilot/investigations": {
        contract_version: "1", policy_status: "accepted", tool_results: [], uncertainty: [],
        synthesis: {
          status: "synthesized", warning: "",
          claims: [{ summary: "Review source gaps with the accountable owner.", evidence_refs: [], confidence: "low", uncertainty: [] }],
        },
      },
    };
    if (!(path in data)) return route.fulfill({ status: 503, json: { detail: `Unmocked source: ${path}` } });
    return route.fulfill({ json: { ...envelope(data[path]), ...(path === "/inventory/resources" ? {
      pagination: { offset: 0, limit: 500, total: resources.length, next_offset: null },
    } : {}) } });
  });
}

async function assertOperationalLayout(page: Page, width: number) {
  for (const scroller of await page.locator(".operational-page .table-scroll").filter({ has: page.locator("table.operations-table") }).all()) {
    for (const cell of await scroller.locator("thead th, tbody tr:first-child td").all()) {
      expect((await cell.boundingBox())!.width).toBeGreaterThanOrEqual(100);
    }
    if (await scroller.evaluate((element) => element.scrollWidth > element.clientWidth)) {
      await scroller.focus();
      await scroller.evaluate(element => { element.scrollLeft = 0; });
      await expect.poll(() => scroller.evaluate(element => element.scrollLeft)).toBe(0);
      const forward = scroller.evaluate(element => new Promise<number>(resolve => {
        element.addEventListener("scrollend", () => resolve(element.scrollLeft), { once: true });
      }));
      await scroller.press("ArrowRight");
      expect(await forward).toBeGreaterThan(0);
      const backward = scroller.evaluate(element => new Promise<number>(resolve => {
        element.addEventListener("scrollend", () => resolve(element.scrollLeft), { once: true });
      }));
      await scroller.press("ArrowLeft");
      expect(await backward).toBe(0);
    }
  }
  await expect(async () => {
    const overflow = await page.locator(".operational-page").evaluate((workspace) => {
      const results = Array.from(workspace.querySelectorAll("*")).flatMap((element) => {
        const rect = element.getBoundingClientRect();
        const scroller = element.closest(".table-scroll, .report-preview");
        if (scroller && scroller !== element) return [];
        return rect.width > 0 && (rect.left < -1 || rect.right > innerWidth + 1)
          ? [{ tag: element.tagName, className: String(element.className), left: rect.left, right: rect.right }]
          : [];
      });
      for (let element: Element | null = workspace; element; element = element.parentElement) {
        if (element.scrollWidth > element.clientWidth + 1 || element.scrollLeft !== 0) {
          results.push({ tag: element.tagName, className: String(element.className), left: element.scrollLeft, right: element.scrollWidth });
        }
      }
      return results;
    });
    expect(overflow).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 1);
  }).toPass({ timeout: 5000 });
}

async function assertLayout(page: Page, width: number) {
  await assertOperationalLayout(page, width);
  await expect(page.locator(".copilot-insights")).toHaveCount(1);
}

async function assertInsightLast(page: Page, taskSelector: string) {
  expect(await page.locator(taskSelector).evaluate((element) =>
    Boolean(element.compareDocumentPosition(document.querySelector(".copilot-insights")!) & Node.DOCUMENT_POSITION_FOLLOWING),
  )).toBe(true);
}

async function assertNavigation(page: Page, name: string) {
  const links = page.getByRole("navigation", { name, exact: true }).getByRole("link");
  for (const link of await links.all()) {
    await expect(page.locator((await link.getAttribute("href"))!)).toHaveCount(1);
  }
  const last = links.last();
  await last.focus();
  await last.press("Enter");
  const target = page.locator((await last.getAttribute("href"))!);
  await expect(target).toBeInViewport();
  expect((await target.boundingBox())!.y).toBeGreaterThanOrEqual(55);
}

for (const width of [2560, 1912, 1440, 820, 768, 375, 320]) {
  test(`FinOps keeps currency, coverage and cost controls readable at ${width}px`, async ({ page }, testInfo) => {
    await mockSources(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/finops");
    const opportunities = page.getByRole("region", { name: "Savings opportunities", exact: true });
    await expect(opportunities.locator("tbody tr")).toHaveCount(20);
    await expect(opportunities.getByText("Not quantified", { exact: true })).toBeVisible();
    await expect(page.getByText("A forecast has not been returned for this scope.", { exact: true })).toBeVisible();
    await expect(page.getByText(/2026-09-01 to 2026-09-20 from Cost Management/)).toBeVisible();
    await expect(page.getByText("125,000 AUD", { exact: true }).first()).toBeVisible();
    await expect(page.getByText(warning, { exact: true }).first()).toBeVisible();
    await opportunities.getByRole("button", { name: "Next page", exact: true }).click();
    await expect(opportunities.locator("tbody tr")).toHaveCount(3);
    const modes = page.getByRole("group", { name: "Attribution dimension", exact: true });
    const request = page.waitForRequest((item) => item.url().includes("/finops/attribution") && new URL(item.url()).searchParams.get("dimension") === "owner");
    await modes.getByRole("button", { name: "Owner", exact: true }).click();
    await request;
    await expect(modes.getByRole("button", { name: "Owner", exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(modes.getByRole("button", { name: "Owner", exact: true })).toHaveCSS("min-height", width <= 820 ? "44px" : "40px");
    const attribution = page.getByRole("region", { name: "Attribution", exact: true });
    await attribution.getByRole("button", { name: "Next page", exact: true }).click();
    await expect(attribution.locator("tbody tr")).toHaveCount(3);
    const waste = page.getByRole("region", { name: "Waste", exact: true });
    await waste.getByRole("combobox", { name: "Filter by Reason", exact: true }).selectOption("deallocated_resource");
    await expect(waste.locator("tbody tr")).toHaveCount(11);
    await waste.getByRole("button", { name: "Clear filters", exact: true }).click();
    await expect(waste.locator("tbody tr")).toHaveCount(20);
    await assertNavigation(page, "Cost sections");
    await assertInsightLast(page, "#cost-waste");
    await assertLayout(page, width);
    if (width === 375) await page.locator("#cost-attribution").screenshot({ path: testInfo.outputPath("finops-attribution-375.png") });
  });

  test(`Identity keeps access and credential qualifications navigable at ${width}px`, async ({ page }, testInfo) => {
    await mockSources(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/identity");
    const principals = page.getByRole("region", { name: "Principals and observed grant breadth", exact: true });
    await expect(principals.locator("tbody tr")).toHaveCount(20);
    await expect(principals.getByRole("link", { name: "principal-0", exact: true })).toHaveAttribute("href", "/search?q=principal-0");
    await principals.getByRole("button", { name: "Next page", exact: true }).click();
    await expect(principals.locator("tbody tr")).toHaveCount(3);
    const credentials = page.getByRole("region", { name: "Service principal governance", exact: true });
    await expect(credentials.getByText("Not resolvable", { exact: true })).toHaveCount(20);
    await expect(credentials.getByText("Not recorded", { exact: true })).toHaveCount(20);
    await expect(credentials.getByText("Expiry is not recorded; rotation cannot be verified.", { exact: true })).toHaveCount(20);
    await credentials.getByRole("button", { name: "Next page", exact: true }).click();
    await expect(credentials.locator("tbody tr")).toHaveCount(3);
    await assertNavigation(page, "Identity sections");
    await assertInsightLast(page, "#identity-credentials");
    await assertLayout(page, width);
    if (width === 375) await credentials.screenshot({ path: testInfo.outputPath("identity-credentials-375.png") });
  });

  test(`Resource Health keeps cards, partial coverage and chart readable at ${width}px`, async ({ page }, testInfo) => {
    await mockSources(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/resource-health");
    const resources = page.getByRole("region", { name: "Resource utilization", exact: true });
    const cards = resources.locator(".health-resource-grid").getByRole("article");
    await expect(cards).toHaveCount(3);
    const gridBox = (await resources.locator(".health-resource-grid").boundingBox())!;
    const firstCardBox = (await cards.first().boundingBox())!;
    const rowBoxes = await Promise.all((await cards.all()).map(card => card.boundingBox()));
    const firstRow = rowBoxes.filter(box => box && Math.abs(box.y - firstCardBox.y) < 1);
    const rowRight = Math.max(...firstRow.map(box => box!.x + box!.width));
    expect(Math.abs(rowRight - gridBox.x - gridBox.width)).toBeLessThanOrEqual(1);
    await expect(resources.getByText("2 of 3 health responses · 2 resources with CPU samples", { exact: true })).toBeVisible();
    const navigation = page.getByRole("navigation", { name: "Health sections", exact: true });
    const links = navigation.getByRole("link");
    await expect(links).toHaveCount(2);
    for (const link of await links.all()) {
      await expect(link).toHaveClass(/button button-secondary/);
      await expect(link).toHaveCSS("background-image", "none");
      await expect(link).toHaveCSS("border-top-style", "solid");
      await expect(link).toHaveCSS("text-decoration-line", "none");
      expect((await link.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    await links.first().focus();
    await page.keyboard.press("Tab");
    await expect(links.last()).toBeFocused();
    await expect(links.last()).toHaveCSS("outline-style", "solid");
    await links.last().hover();
    await expect(links.last()).toHaveCSS("text-decoration-line", "none");
    if (width === 1440 || width === 375) await navigation.screenshot({ path: testInfo.outputPath(`health-section-nav-${width}.png`) });
    await expect(page.getByRole("heading", { name: "Some metrics are unavailable", exact: true })).toBeVisible();
    const failed = resources.getByRole("article", { name: "payments-worker-1", exact: true });
    await expect(failed.getByRole("alert")).toContainText("Metrics are unavailable");
    expect((await failed.getByRole("alert").boundingBox())!.height).toBeLessThanOrEqual(160);
    expect((await page.locator(".health-source-warnings").boundingBox())!.height).toBeLessThanOrEqual(180);
    const retry = page.waitForRequest((item) => item.url().includes("/resource-health/resource") && new URL(item.url()).searchParams.get("force_refresh") === "true");
    await failed.getByRole("button", { name: "Retry health for payments-worker-1", exact: true }).click();
    expect(new URL((await retry).url()).searchParams.get("resource_id")).toBe(buildHealthResources()[1].resource_id);
    await expect(failed.getByRole("alert")).toBeVisible();
    const triage = resources.getByRole("region", { name: "Health coverage and triage", exact: true });
    const state = triage.getByRole("combobox", { name: "Health state", exact: true });
    const search = triage.getByRole("searchbox", { name: "Find compute resource", exact: true });
    for (const control of [state, search]) {
      await expect(control).toHaveClass(/form-control/);
      expect((await control.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await expect(control).toHaveCSS("font-size", "16px");
    }
    const stateBox = (await state.boundingBox())!;
    const searchBox = (await search.boundingBox())!;
    expect(searchBox.x >= stateBox.x + stateBox.width + 15 || searchBox.y >= stateBox.y + stateBox.height + 15).toBe(true);
    const summaryBox = (await resources.locator(".health-summary-metrics").boundingBox())!;
    const triageBox = (await triage.boundingBox())!;
    expect(summaryBox.y - triageBox.y - triageBox.height).toBeGreaterThanOrEqual(16);
    for (const card of await cards.all()) {
      expect((await card.boundingBox())!.width).toBeGreaterThanOrEqual(245);
      const trailing = await card.evaluate(element => {
        const last = element.lastElementChild!.getBoundingClientRect();
        return element.getBoundingClientRect().bottom - last.bottom;
      });
      expect(trailing).toBeLessThanOrEqual(17);
    }
    const scroller = page.getByRole("region", { name: "Scrollable CPU chart", exact: true });
    await expect(scroller).toBeVisible();
    const chartOverflows = await scroller.evaluate((element) => element.scrollWidth > element.clientWidth);
    if (width <= 375) expect(chartOverflows).toBe(true);
    if (chartOverflows) {
      await scroller.focus();
      const settled = scroller.evaluate(element => new Promise<number>(resolve => {
        element.addEventListener("scrollend", () => resolve(element.scrollLeft), { once: true });
      }));
      await scroller.press("ArrowRight");
      expect(await settled).toBeGreaterThan(0);
    }
    await assertNavigation(page, "Health sections");
    await assertInsightLast(page, "#health-comparison");
    await assertLayout(page, width);
    await state.focus();
    await page.keyboard.press("Tab");
    await expect(search).toBeFocused();
    await expect(search).toHaveCSS("outline-style", "solid");
    await state.selectOption("failed");
    await expect(cards).toHaveCount(1);
    await expect(failed).toBeVisible();
    await state.selectOption("all");
    await search.fill("payments-worker-2");
    await expect(cards).toHaveCount(1);
    await expect(cards.first()).toHaveAccessibleName("payments-worker-2");
    await search.fill("");
    await expect(cards).toHaveCount(3);
    if (width === 1440 || width === 375) {
      await resources.screenshot({ path: testInfo.outputPath(`health-resources-${width}.png`) });
    }
  });

  test(`Resource Health wraps long identifiers and diagnostics at ${width}px`, async ({ page }, testInfo) => {
    await mockSources(page, [], false, true);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/resource-health");
    const resources = page.getByRole("region", { name: "Resource utilization", exact: true });
    const cards = resources.locator(".health-resource-grid").getByRole("article");
    await expect(cards).toHaveCount(3);
    await expect(resources.getByText("2 of 3 health responses · 2 resources with CPU samples", { exact: true })).toBeVisible();
    const longName = `payments${"production".repeat(12)}`;
    await expect(resources.getByRole("article", { name: longName, exact: true }).getByRole("heading", { name: longName, exact: true })).toBeVisible();
    await expect(resources.getByRole("alert")).toContainText("diagnostic".repeat(18));
    for (const card of await cards.all()) {
      const overflow = await card.evaluate(root => Array.from(root.querySelectorAll("*")).flatMap(element => {
        const bounds = element.getBoundingClientRect();
        const cardBounds = root.getBoundingClientRect();
        return bounds.width > 0 && (bounds.left < cardBounds.left - 1 || bounds.right > cardBounds.right + 1)
          ? [element.tagName + "." + element.className] : [];
      }));
      expect(overflow).toEqual([]);
      for (const text of await card.locator("h3, .cell-subtext, .state-panel p").all()) {
        expect(await text.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
      }
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 1);
    if (width === 1440 || width === 375) await resources.screenshot({ path: testInfo.outputPath(`health-long-content-${width}.png`) });
  });

  test(`Resource Health uses the full row for five resources at ${width}px`, async ({ page }) => {
    await mockSources(page);
    const sample = buildHealthResources()[0];
    const resources = Array.from({ length: 5 }, (_, index) => ({
      ...sample, resource_id: `${sample.resource_id}-${index}`, resource_name: `payments-${index}`,
    }));
    await page.route("**/api/v1/inventory/resources**", route => route.fulfill({
      json: { ...envelope({ resources, family_availability: {}, requested_scope: {}, query_version: "inventory-resources-v1" }),
        pagination: { offset: 0, limit: 500, total: 5, next_offset: null } },
    }));
    await page.route("**/api/v1/resource-health/resource?**", route => {
      const resource = resources.find(item =>
        item.resource_id === new URL(route.request().url()).searchParams.get("resource_id"))!;
      return route.fulfill({ json: envelope(buildHealthSnapshot(resource)) });
    });
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/resource-health");
    const grid = page.locator(".health-resource-grid");
    const cards = grid.getByRole("article");
    await expect(cards).toHaveCount(5);
    const bounds = (await grid.boundingBox())!;
    const boxes = await Promise.all((await cards.all()).map(card => card.boundingBox()));
    const firstRow = boxes.filter(box => box && Math.abs(box.y - boxes[0]!.y) < 1);
    expect(Math.abs(Math.max(...firstRow.map(box => box!.x + box!.width)) - bounds.x - bounds.width)).toBeLessThanOrEqual(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 1);
  });

  test(`Governance keeps generation and raw evidence usable at ${width}px`, async ({ page }) => {
    await mockSources(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/governance");
    const views = page.getByRole("group", { name: "Governance section", exact: true });
    const review = page.getByRole("region", { name: "Access reviews", exact: true });
    const generate = review.getByRole("button", { name: "Generate", exact: true }).first();
    await expect(generate).toHaveClass(/button-primary/);
    await expect(generate).toHaveCSS("background-image", "none");
    await generate.click();
    const pack = page.getByRole("region", { name: "Executive pack", exact: true });
    const partial = pack.getByRole("alert").filter({ has: page.getByRole("heading", { name: "This pack is partial", exact: true }) });
    await expect(partial).toBeVisible();
    await expect(partial.getByText(warning, { exact: false })).toBeVisible();
    await expect(partial.getByText("This pack excludes assignments outside the authorized subscription.", { exact: false })).toBeVisible();
    const disclosure = pack.getByText("Inspect generated JSON", { exact: true });
    await expect(disclosure.locator("..")).not.toHaveAttribute("open");
    await disclosure.focus();
    await disclosure.press("Enter");
    const preview = pack.getByLabel("Generated pack JSON", { exact: true });
    await expect(preview).toBeVisible();
    expect((await preview.boundingBox())!.height).toBeLessThanOrEqual(480);
    await preview.focus();
    await preview.press("PageDown");
    await expect.poll(() => preview.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
    const downloading = page.waitForEvent("download");
    await pack.getByRole("button", { name: "Download JSON", exact: true }).click();
    const downloaded = await downloading;
    expect(JSON.parse(await readFile((await downloaded.path())!, "utf8"))).toEqual(buildEvidencePack());
    await views.getByRole("button", { name: "Audit evidence", exact: true }).click();
    await expect(views.getByRole("button", { name: "Audit evidence", exact: true })).toHaveAttribute("aria-pressed", "true");
    const audit = page.getByRole("region", { name: "Audit evidence", exact: true });
    await audit.getByRole("button", { name: "Generate", exact: true }).first().click();
    await expect(page.getByRole("region", { name: "Identity pack", exact: true })).toBeVisible();
    await views.getByRole("button", { name: "Administration", exact: true }).click();
    const administration = page.getByRole("region", { name: "Administration", exact: true });
    await administration.getByRole("button", { name: "Next page", exact: true }).click();
    await expect(administration.locator("tbody tr")).toHaveCount(3);
    await assertInsightLast(page, "#generated-pack-heading");
    await assertLayout(page, width);
  });

  test(`Settings explains controls and reviews policy changes at ${width}px`, async ({ page }, testInfo) => {
    await mockSources(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/governance");
    await page.getByRole("button", { name: "Administration", exact: true }).click();
    const administration = page.getByRole("region", { name: "Administration", exact: true });
    await administration.getByRole("link", { name: "Open Settings", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
    const policy = page.getByRole("region", { name: "Operational policies", exact: true });
    const remediation = policy.getByRole("region", { name: "Remediation", exact: true });
    const execution = remediation.getByRole("checkbox", { name: "Patch execution", exact: true });
    await expect(execution).toHaveAccessibleDescription(/Each run still requires its own targets/);
    await expect(execution).not.toBeChecked();
    const days = policy.getByRole("region", { name: "Data & integrations", exact: true })
      .getByRole("spinbutton", { name: "Review Days", exact: true });
    await expect(days).toHaveAccessibleDescription(/no documented Workbench behavior/);
    await expect(days).toHaveCSS("min-height", width <= 820 ? "44px" : "40px");
    await expect(days).toHaveCSS("border-top-width", "1px");
    await expect(days).toHaveCSS("border-top-style", "solid");
    await days.fill("45");
    await policy.getByRole("textbox", { name: "Change reason", exact: true }).fill("Review interval approved for the next governed cycle.");
    await policy.getByRole("button", { name: "Review 1 change", exact: true }).click();
    await expect(policy.getByRole("heading", { name: "Review enterprise-wide change", exact: true })).toBeVisible();
    const saving = page.waitForRequest((item) => item.method() === "PATCH" && item.url().includes("/governance/settings"));
    await policy.getByRole("button", { name: "Confirm enterprise-wide change", exact: true }).click();
    expect((await saving).postDataJSON()).toEqual({
      expected_revision: 4,
      reason: "Review interval approved for the next governed cycle.",
      changes: { onboarding_policy: { review_days: 45 } },
    });
    await expect(policy.getByText("Enterprise-wide settings saved at revision 5.", { exact: true })).toBeVisible();
    await expect(days).toHaveValue("45");
    await assertOperationalLayout(page, width);
    if (width === 375) await policy.locator(".policy-editor").screenshot({ path: testInfo.outputPath("settings-policy-375.png") });
  });
}

test("Remediation opens its Settings group and saves the patch toggle without a target", async ({ page }) => {
  await mockSources(page);
  await page.goto("/remediation");
  await page.getByRole("link", { name: "Remediation settings", exact: true }).click();
  await expect(page).toHaveURL(/\/settings#remediation-settings$/);
  const group = page.getByRole("region", { name: "Remediation", exact: true });
  const toggle = group.getByRole("checkbox", { name: "Patch execution", exact: true });
  await expect(toggle).toBeInViewport();
  await expect(group.getByLabel(/connection ID|target resource ID|expires/i)).toHaveCount(0);
  await toggle.check();
  await page.getByRole("textbox", { name: "Change reason", exact: true }).fill("Review patch setting");
  await page.getByRole("button", { name: "Review 1 change", exact: true }).click();
  const review = page.getByRole("region", { name: "Policy change comparison" });
  await expect(review.getByText("Off", { exact: true })).toBeVisible();
  await expect(review.getByText("On", { exact: true })).toBeVisible();
  const saving = page.waitForRequest(item => item.method() === "PATCH" && item.url().includes("/governance/settings"));
  await page.getByRole("button", { name: "Confirm enterprise-wide change", exact: true }).click();
  expect((await saving).postDataJSON()).toEqual({
    expected_revision: 4, reason: "Review patch setting",
    changes: { agent_policy: { patch_execution_enabled: true } },
  });
  await expect(group.getByText("Current policy: Enabled", { exact: true })).toBeVisible();
});

test("FinOps keeps unavailable attribution distinct from an empty successful grouping", async ({ page }) => {
  await mockSources(page, ["/governance/finops/attribution"]);
  await page.goto("/finops");
  await expect(page.getByRole("heading", { name: "Attribution is unavailable", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "No attributed savings", exact: true })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Savings opportunities", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Retry attribution", exact: true })).toBeVisible();
});

test("FinOps keeps primary source failure explicit without rendering zero-valued summaries", async ({ page }) => {
  await mockSources(page, ["/governance/finops/summary"]);
  await page.goto("/finops");
  await expect(page.getByRole("heading", { name: "Cost intelligence is unavailable", exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Cost overview", exact: true })).toHaveCount(0);
});

test("Identity keeps independent unavailable sources separate from empty access claims", async ({ page }) => {
  await mockSources(page, [
    "/governance/identity/subscription-owners", "/governance/identity/stale-access", "/governance/identity/non-human",
  ]);
  await page.goto("/identity");
  await expect(page.getByRole("heading", { name: "Identity intelligence is unavailable", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Retry failed identity reads", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "No stale access", exact: true })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Principals and observed grant breadth", exact: true })).toHaveCount(0);
});

test("Resource Health keeps unavailable inventory distinct from an empty authorized scope", async ({ page }) => {
  await mockSources(page, ["/inventory/resources"]);
  await page.goto("/resource-health");
  await expect(page.getByRole("heading", { name: "Resource inventory is unavailable", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "No compute resources found in scope", exact: true })).toHaveCount(0);
  await assertNavigation(page, "Health sections");
});

test("Resource Health retains a named empty task and neutral refresh", async ({ page }) => {
  await mockSources(page, [], true);
  await page.goto("/resource-health");
  await expect(page.getByRole("heading", { name: "No supported resources found in scope", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Refresh now", exact: true })).toBeDisabled();
  await expect(page.getByRole("region", { name: "CPU comparison", exact: true })).toHaveCount(0);
  await expect(page.locator(".copilot-insights")).toHaveCount(1);
});

test("Governance keeps independent catalog errors visible in their selected sections", async ({ page }) => {
  await mockSources(page, ["/governance/access-reviews", "/governance/exports"]);
  await page.goto("/governance");
  await expect(page.getByRole("heading", { name: "Review audiences are unavailable", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Audit evidence", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Export kinds are unavailable", exact: true })).toBeVisible();
});

test("Settings cannot offer editable defaults when the source is unavailable", async ({ page }) => {
  await mockSources(page, ["/governance/settings"]);
  await page.goto("/settings");
  const policy = page.getByRole("region", { name: "Operational policies", exact: true });
  await expect(policy.getByRole("alert")).toContainText("No editable defaults have been substituted");
  await expect(policy.getByRole("checkbox", { name: "Patch execution", exact: true })).toHaveCount(0);
  await expect(policy.getByRole("textbox", { name: "Change reason", exact: true })).toHaveCount(0);
});
