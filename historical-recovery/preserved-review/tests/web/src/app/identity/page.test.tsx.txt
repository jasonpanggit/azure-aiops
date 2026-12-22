import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ScopeProvider } from "@/lib/scope-context";
import { buildAccessSignals } from "@/test/accountability-fixtures";

const mocks = vi.hoisted(() => ({
  identitySummary: vi.fn(), identityPrincipals: vi.fn(), subscriptionOwners: vi.fn(),
  staleAccess: vi.fn(), nonHumanIdentities: vi.fn(), spnCredentials: vi.fn(),
}));
vi.mock("@/lib/services", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/services")>(), governanceApi: mocks,
}));
vi.mock("@/components/ui/CopilotInsights", () => ({
  CopilotInsights: () => <aside className="copilot-insights">Access insight</aside>,
}));
import IdentityPage from "./page";

const envelope = <T,>(data: T) => ({ data, evidence: [], warnings: [], scope: {} });

describe("Identity presentation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    const signals = buildAccessSignals();
    mocks.identitySummary.mockResolvedValue(envelope(signals.summary));
    mocks.identityPrincipals.mockResolvedValue(envelope({ principals: signals.principals, count: 23 }));
    mocks.subscriptionOwners.mockResolvedValue(envelope({ owners: signals.owners, count: 23 }));
    mocks.staleAccess.mockResolvedValue(envelope({ assignments: signals.assignments, count: 23 }));
    mocks.nonHumanIdentities.mockResolvedValue(envelope({ identities: signals.identities, count: 23 }));
    mocks.spnCredentials.mockResolvedValue(envelope({ credentials: signals.credentials, summary: signals.spnSummary, count: 23 }));
  });

  it("retains scoped links, credential qualifications and pagination before one insight", async () => {
    render(<ScopeProvider><IdentityPage /></ScopeProvider>);
    const principals = await screen.findByRole("region", { name: "Principals and blast radius" });
    expect(within(principals).getByRole("link", { name: "principal-0" })).toHaveAttribute("href", "/search?q=principal-0");
    const credentials = screen.getByRole("region", { name: "Service principal governance" });
    expect(within(credentials).getAllByText("Not resolvable")).toHaveLength(20);
    expect(within(credentials).getAllByText("Not recorded")).toHaveLength(20);
    expect(credentials.compareDocumentPosition(document.querySelector(".copilot-insights")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    for (const link of screen.getByRole("navigation", { name: "Identity sections" }).querySelectorAll("a")) {
      expect(document.querySelector(link.getAttribute("href")!)).toBeInTheDocument();
    }
    fireEvent.click(within(credentials).getByRole("button", { name: "Next page" }));
    expect(within(credentials).getAllByRole("row")).toHaveLength(4);
  });

  it.each([
    ["subscriptionOwners", "Subscription owners are unavailable", "Retry subscription owners", "No subscription owners observed"],
    ["staleAccess", "Stale access is unavailable", "Retry stale access", "No stale access"],
    ["nonHumanIdentities", "Non-human identities are unavailable", "Retry non-human identities", "No non-human identities observed"],
  ] as const)("does not present failed %s evidence as empty success", async (method, title, retry, emptyTitle) => {
    mocks[method].mockRejectedValueOnce(new Error("Independent source offline"));
    render(<ScopeProvider><IdentityPage /></ScopeProvider>);
    expect(await screen.findByText(title)).toBeVisible();
    expect(screen.queryByRole("heading", { name: emptyTitle, exact: true })).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Principals and blast radius" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: retry }));
    await waitFor(() => expect(mocks[method]).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText(title)).not.toBeInTheDocument());
    expect(mocks.identityPrincipals).toHaveBeenCalledTimes(1);
  });
});
