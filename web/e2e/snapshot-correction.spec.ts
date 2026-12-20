import { expect, test, type Page, type Route } from "@playwright/test";

const envelope = (data: unknown) => ({
  data,
  evidence: [],
  warnings: [],
  scope: {},
  knowledge_version: "snapshot-correction-fixture",
});

const rankedSituations = [
  { id: "p3-old", priority: "P3", started_at: "2026-01-01T00:00:00Z" },
  { id: "p1-old", priority: "P1", started_at: "2026-01-01T00:00:00Z" },
  { id: "p3-mid", priority: "P3", started_at: "2026-01-06T00:00:00Z" },
  { id: "p1-new", priority: "P1", started_at: "2026-01-03T00:00:00Z" },
  { id: "p3-new", priority: "P3", started_at: "2026-01-07T00:00:00Z" },
  { id: "p3-latest", priority: "P3", started_at: "2026-01-08T00:00:00Z" },
  { id: "p1-mid", priority: "P1", started_at: "2026-01-02T00:00:00Z" },
  { id: "p3-older", priority: "P3", started_at: "2026-01-05T00:00:00Z" },
].map(({ id, priority, started_at }) => ({
  situation_id: id,
  resource_id: "",
  title: id,
  situation_type: "availability",
  lifecycle_state: "open",
  severity: priority === "P1" ? "critical" : "medium",
  priority,
  scope: {},
  owner: "",
  support_team: "",
  affected_resource_ids: [],
  linked_evidence_ids: [],
  started_at,
  last_observed_at: started_at,
  evidence_state: "partial",
  warnings: [],
  contradiction_ids: [],
  unknowns: [],
  run_id: `run-${id}`,
}));

const policyState = {
  revision: 0,
  policy_revision: 0,
  scope: {},
  exceptions: [],
  audit: [],
  policy: {
    name: "Approved hub-spoke landing-zone baseline",
    requiredHubRouting: true,
    firewallInspectionRequired: true,
    environmentIsolationRequired: true,
    allowedPorts: "443, 1433, 5671",
    privateEndpointRequiredFor: "microsoft.sql, microsoft.storage, microsoft.keyvault, microsoft.web",
    requiredDnsZones: "privatelink.database.windows.net, privatelink.blob.core.windows.net, privatelink.vaultcore.azure.net",
    loggingRequired: true,
    ownerTag: "owner",
    allowCrossSubscriptionPeering: false,
  },
};

const complianceGaps = Array.from({ length: 24 }, (_, index) => ({
  gap_id: `paged-gap-${index}`,
  category: "route",
  severity: "high",
  title: `Route finding ${index}`,
  detail: `Loaded route observation ${index}`,
  resource_id: `route-resource-${index}`,
  resource_name: `route-${index}`,
  resource_type: "routeTable",
  evidence: { index },
  recommendation: "Restore the approved hub route",
  basis: "Observed route",
  connection_id: "fixture-connection",
  subscription_id: "fixture-subscription",
  environment: "prod",
}));

async function stubApi(page: Page, onInvestigation: (body: Record<string, unknown>) => void) {
  const topology = {
    hubs: [],
    spokes: [],
    isolated: [],
    links: [],
    shared_services: [],
    unresolved_peer_vnet_ids: [],
    connection_ids: [],
    counts: {},
    resources: [],
    relationships: [],
  };
  await page.route("**/api/v1/**", async (route: Route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    if (path === "/copilot/investigations" && request.method() === "POST") {
      onInvestigation(request.postDataJSON() as Record<string, unknown>);
      await route.fulfill({
        status: 409,
        contentType: "application/json",
        body: JSON.stringify({ error: { code: "conflict", message: "Offline fixture response" } }),
      });
      return;
    }

    const fixture: Record<string, unknown> = {
      "/situations": rankedSituations,
      "/network/summary": { gap_count: 0, rule_finding_count: 0 },
      "/vulnerabilities/summary": { internet_exposed_count: 0, reachable_server_count: 0 },
      "/subscription-connections": [],
      "/overview/history": { schema_version: 1, actor: "offline-fixture", scope: {}, revision: 0, observations: [] },
      "/network/topology": { topology, summary: { connection_count: 0 } },
      "/network/gaps": { gaps: complianceGaps, intended_design_declared: true, summary: {} },
      "/network/rule-findings": { findings: [], summary: {} },
      "/vulnerabilities/exposures": [],
      "/compliance/design-policy": policyState,
      "/compliance/policy-deviations": [],
      "/compliance/security-deviations": [],
      "/compliance/configuration-drift": [],
      "/compliance/summary": { summary: {} },
    };
    if (Object.hasOwn(fixture, path)) {
      await route.fulfill({ json: envelope(fixture[path]) });
      return;
    }
    await route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ detail: `Unmocked offline fixture request: ${path}` }),
    });
  });
}

function snapshotFromRequest(body: Record<string, unknown>) {
  return body.snapshot as {
    filters: Record<string, string[]>;
    coverage: { visible_count: number; total_count: number; complete: boolean };
    evidence: Array<{ source: string; source_key?: string; data: Record<string, unknown> }>;
    selected_entities: Array<{ source_key?: string }>;
  };
}

test("Overview sends exactly the six ranked situations rendered on the page", async ({ page }) => {
  const requests: Record<string, unknown>[] = [];
  await stubApi(page, (body) => requests.push(body));
  await page.goto("/");

  const displayedIds = ["p1-new", "p1-mid", "p1-old", "p3-latest", "p3-new", "p3-mid"];
  for (const id of displayedIds) {
    await expect(page.getByRole("link", { name: id, exact: true })).toBeVisible();
  }
  await expect(page.getByRole("link", { name: "p3-older", exact: true })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "p3-old", exact: true })).toHaveCount(0);

  await page.getByRole("button", { name: "Ask Copilot what needs attention" }).click();
  const drawer = page.getByRole("dialog", { name: "Operations Copilot" });
  await drawer.locator(".copilot-prompts button").first().click();
  await expect.poll(() => requests.length).toBeGreaterThan(0);

  const snapshot = snapshotFromRequest(requests.at(-1)!);
  const situationRows = snapshot.evidence.filter((row) => row.source === "situations/visible");
  expect(situationRows.map((row) => row.data.title).sort()).toEqual([...displayedIds].sort());
  const situationCoverage = snapshot.evidence.find((row) =>
    row.data.claim_type === "coverage" && row.source_key === "situations",
  );
  expect(situationCoverage?.data.coverage).toMatchObject({
    visible_count: 6,
    total_count: 8,
    complete: false,
    truncated: true,
  });
});

test("Compliance sends its current page and expanded selection with filtered coverage", async ({ page }) => {
  const requests: Record<string, unknown>[] = [];
  await stubApi(page, (body) => requests.push(body));
  await page.goto("/compliance");
  await expect(page.getByRole("combobox", { name: "Local finding domain" })).toHaveValue("all");
  await expect(page.getByText("Showing 1–20 of 24 violations")).toBeVisible();

  await page.getByRole("button", { name: "Next" }).click();
  const expanded = page.getByRole("button", { name: /Route finding 20/ });
  await expect(expanded).toHaveAttribute("aria-expanded", "true");
  await expect(expanded).toBeVisible();

  await page.getByRole("button", { name: "Ask Copilot about posture" }).click();
  const drawer = page.getByRole("dialog", { name: "Operations Copilot" });
  await drawer.locator(".copilot-prompts button").first().click();
  await expect.poll(() => requests.length).toBeGreaterThan(0);

  const snapshot = snapshotFromRequest(requests.at(-1)!);
  const violationRows = snapshot.evidence.filter((row) => row.source === "compliance/violations");
  expect(snapshot.filters.domain).toEqual(["all"]);
  expect(snapshot.selected_entities.map((entity) => entity.source_key)).toEqual(["paged-gap-20"]);
  expect(violationRows.map((row) => row.source_key).sort()).toEqual([
    "paged-gap-20",
    "paged-gap-21",
    "paged-gap-22",
    "paged-gap-23",
  ]);
  expect(snapshot.coverage).toEqual({
    visible_count: 4,
    total_count: 24,
    complete: false,
  });
});

test("Compliance sends the selected domain and leaves an empty domain unselected", async ({ page }) => {
  const requests: Record<string, unknown>[] = [];
  await stubApi(page, (body) => requests.push(body));
  await page.goto("/compliance");
  const domain = page.getByRole("combobox", { name: "Local finding domain" });

  await domain.selectOption("NS");
  await expect(domain).toHaveValue("NS");
  const firstDomainRow = page.getByRole("button", { name: /Route finding 0/ });
  await expect(firstDomainRow).toHaveAttribute("aria-expanded", "true");
  await page.getByRole("button", { name: "Ask Copilot about posture" }).click();
  let drawer = page.getByRole("dialog", { name: "Operations Copilot" });
  await drawer.locator(".copilot-prompts button").first().click();
  await expect.poll(() => requests.length).toBeGreaterThan(0);

  let snapshot = snapshotFromRequest(requests.at(-1)!);
  expect(snapshot.filters.domain).toEqual(["NS"]);
  expect(snapshot.selected_entities.map((entity) => entity.source_key)).toEqual(["paged-gap-0"]);
  expect(snapshot.coverage.total_count).toBe(24);

  await drawer.getByRole("button", { name: "Close" }).click();
  await domain.selectOption("LT");
  await expect(domain).toHaveValue("LT");
  await expect(page.getByRole("heading", { name: "No findings in loaded evidence" })).toBeVisible();
  const priorRequestCount = requests.length;
  await page.getByRole("button", { name: "Ask Copilot about posture" }).click();
  drawer = page.getByRole("dialog", { name: "Operations Copilot" });
  await drawer.locator(".copilot-prompts button").first().click();
  await expect.poll(() => requests.length).toBeGreaterThan(priorRequestCount);

  snapshot = snapshotFromRequest(requests.at(-1)!);
  expect(snapshot.filters.domain).toEqual(["LT"]);
  expect(snapshot.selected_entities).toEqual([]);
  expect(snapshot.evidence.filter((row) => row.source === "compliance/violations")).toEqual([]);
  expect(snapshot.coverage.total_count).toBe(0);
});
