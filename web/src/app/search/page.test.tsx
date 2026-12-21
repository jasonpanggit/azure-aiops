import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ScopeSelection } from "@/lib/scope";

const mocks = vi.hoisted(() => ({
  search: vi.fn(),
  scope: {} as ScopeSelection,
  query: "",
  push: vi.fn(),
  capabilities: vi.fn(),
  views: vi.fn(),
}));
vi.mock("@/lib/services", () => ({
  contextApi: { search: mocks.search, searchCapabilities: mocks.capabilities },
  savedViewsApi: { read: mocks.views },
}));
vi.mock("@/lib/scope-context", () => ({ useScope: () => ({ scope: mocks.scope }) }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(mocks.query),
  useRouter: () => ({ push: mocks.push }),
}));
import SearchPage from "./page";

const result = (name: string) => ({
  data: { results: [{ name, id: name, entity_type: "VirtualMachine" }], count: 1 },
  evidence: [], scope: {}, warnings: [], knowledge_version: "search-test",
});

describe("Scoped operational search", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.scope = {};
    mocks.query = "";
    mocks.search.mockResolvedValue(result("current result"));
    mocks.views.mockResolvedValue({ data: {
      schema_version: 1, actor: "reader", scope: {}, revision: 1, updated_at: "2026-10-16T12:00:00Z",
      views: [{ kind: "search", view_id: "vm-view", name: "Saved VM query", query: "show list of VMs", entity_type: "", source: "" }],
    } });
    mocks.capabilities.mockResolvedValue({ data: {
      live: { state: "configured", can_query: true, phrases: ["show list of VMs"], prerequisite: "Active connection required." },
      semantic: { state: "deferred", can_query: false, phrases: ["production applications"], prerequisite: "Published semantic snapshot required." },
      identity: { state: "configured", prerequisite: "Exact principal identifier required." },
    } });
  });

  it("ignores older results when a newer search completes first", async () => {
    let resolveOld!: (value: ReturnType<typeof result>) => void;
    mocks.search.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }));
    mocks.query = "q=old";
    const view = render(<SearchPage />);
    const input = screen.getByRole("textbox", { name: "Operational search intent" });
    fireEvent.change(input, { target: { value: "current" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(mocks.push).toHaveBeenLastCalledWith("/search?q=current", { scroll: false });
    mocks.query = "q=current";
    view.rerender(<SearchPage />);
    expect((await screen.findAllByText("current result")).length).toBeGreaterThan(0);
    await act(async () => { resolveOld(result("stale result")); });
    expect(screen.queryByText("stale result")).not.toBeInTheDocument();
  });

  it("keeps legacy items scoped and distinguishes an empty result from a failed read", async () => {
    mocks.scope = { subscription: ["sub-a"], owner: ["Operations"] };
    mocks.query = "q=resources+missing+ownership";
    mocks.search.mockResolvedValueOnce({
      data: { intent: "resources_missing_ownership", items: [{ id: "legacy-resource", name: "Legacy resource" }], count: 1 },
      evidence: [], scope: mocks.scope, warnings: [], knowledge_version: "search-test",
    });
    render(<SearchPage />);

    await screen.findByRole("heading", { name: "Legacy resource" });
    const link = screen.getByRole("link", { name: /Open authorized context/ });
    const url = new URL(link.getAttribute("href")!, "http://127.0.0.1");
    expect(url.pathname).toBe("/investigate");
    expect(url.searchParams.get("subscription")).toBe("sub-a");
    expect(url.searchParams.get("owner")).toBe("Operations");
    expect(url.searchParams.get("value")).toBe("legacy-resource");

    mocks.search.mockResolvedValueOnce({
      data: { intent: "resources_missing_ownership", results: [], count: 0 },
      evidence: [], scope: mocks.scope, warnings: [], knowledge_version: "search-test",
    });
    fireEvent.submit(screen.getByRole("form", { name: "Find authorized records" }));
    await screen.findByText("No authorized records found");
    expect(screen.queryByText("Legacy resource")).not.toBeInTheDocument();
    expect(screen.queryByText("Search is unavailable")).not.toBeInTheDocument();

    mocks.search.mockRejectedValueOnce(new Error("Source unavailable"));
    fireEvent.submit(screen.getByRole("form", { name: "Find authorized records" }));
    await screen.findByText("Source unavailable");
    expect(screen.getByText("Search is unavailable")).toBeVisible();
    expect(screen.queryByText("No authorized records found")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Authorized records" })).not.toBeInTheDocument();
    expect(mocks.search).toHaveBeenCalledTimes(3);
    for (const call of mocks.search.mock.calls) {
      expect(call).toEqual(["resources missing ownership", mocks.scope, {
        offset: 0, limit: 25, entity_type: "", source: "",
      }]);
    }
  });

  it("uses shared suggestion controls and a named form without submitting IME composition", async () => {
    render(<SearchPage />);
    const suggestion = await screen.findByRole("button", { name: "show list of VMs" });
    expect(suggestion).toHaveClass("button", "button-secondary");
    const deferred = screen.getByRole("button", { name: "production applications" });
    expect(deferred).toHaveClass("button", "button-secondary");
    expect(deferred).toBeDisabled();
    const input = screen.getByRole("textbox", { name: "Operational search intent" });
    fireEvent.change(input, { target: { value: "show list of VMs" } });
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    expect(mocks.push).not.toHaveBeenCalled();
    fireEvent.submit(screen.getByRole("form", { name: "Find authorized records" }));
    expect(mocks.push).toHaveBeenCalledTimes(1);
    expect(mocks.push).toHaveBeenCalledWith("/search?q=show+list+of+VMs", { scroll: false });
  });

  it("reruns deep links on scope or URL changes and clears old evidence", async () => {
    mocks.query = "q=first";
    const view = render(<SearchPage />);
    expect((await screen.findAllByText("current result")).length).toBeGreaterThan(0);
    mocks.scope = { subscription: ["sub-b"] };
    mocks.query = "q=second";
    mocks.search.mockRejectedValueOnce(new Error("Scoped search unavailable"));
    view.rerender(<SearchPage />);
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith("second", { subscription: ["sub-b"] }, {
      offset: 0, limit: 25, entity_type: "", source: "",
    }));
    expect(await screen.findByText("Scoped search unavailable")).toBeInTheDocument();
    expect(screen.queryByText("current result")).not.toBeInTheDocument();
  });

  it("labels deferred intents before submission and never assumes readiness after failure", async () => {
    const view = render(<SearchPage />);
    expect(await screen.findByRole("button", { name: "production applications" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "show list of VMs" }));
    expect(mocks.push).toHaveBeenLastCalledWith("/search?q=show+list+of+VMs", { scroll: false });
    mocks.scope = { subscription: ["sub-b"] };
    mocks.capabilities.mockRejectedValueOnce(new Error("Readiness failed"));
    view.rerender(<SearchPage />);
    expect(await screen.findByText("Readiness failed")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "show list of VMs" })).not.toBeInTheDocument();
  });

  it("uses server facets/pagination in bookmarkable URLs and reruns on browser navigation", async () => {
    mocks.query = "q=first&entity_type=VirtualMachine&source=ARG&offset=25";
    mocks.search.mockResolvedValue({
      ...result("row"), data: { ...result("row").data,
        truncated: true, represented_count: 60,
        facets: { entity_type: { VirtualMachine: 60 }, source: { ARG: 60 } },
      },
      pagination: { offset: 25, limit: 25, total: 60, next_offset: 50 },
    });
    const view = render(<SearchPage />);
    expect(await screen.findByText("60 matching authorized records")).toBeInTheDocument();
    expect(screen.getByText(/source result is truncated/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next results" }));
    expect(mocks.push).toHaveBeenLastCalledWith("/search?q=first&entity_type=VirtualMachine&source=ARG&offset=50", { scroll: false });
    fireEvent.change(screen.getByRole("combobox", { name: "Entity type" }), { target: { value: "" } });
    expect(mocks.push).toHaveBeenLastCalledWith("/search?q=first&source=ARG", { scroll: false });
    mocks.query = "q=previous";
    view.rerender(<SearchPage />);
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith("previous", {}, {
      offset: 0, limit: 25, entity_type: "", source: "",
    }));
  });

  it("resubmits an unchanged query instead of waiting for a URL change that will never happen", async () => {
    mocks.query = "q=retry";
    mocks.search.mockRejectedValueOnce(new Error("Temporary provider failure"));
    render(<SearchPage />);
    await screen.findByText("Temporary provider failure");
    const attempts = mocks.search.mock.calls.length;
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Operational search intent" }), { key: "Enter" });
    expect((await screen.findAllByText("current result")).length).toBeGreaterThan(0);
    expect(mocks.search).toHaveBeenCalledTimes(attempts + 1);
    expect(mocks.push).not.toHaveBeenCalled();
  });

  it("retries the submitted page and filters without submitting or losing an edited draft", async () => {
    mocks.scope = { subscription: ["sub-a"], environment: ["prod"] };
    mocks.query = "q=review&entity_type=VirtualMachine&source=ARG&offset=25";
    mocks.search.mockRejectedValueOnce(new Error("Provider unavailable"));
    render(<SearchPage />);
    await screen.findByText("Provider unavailable");
    fireEvent.change(screen.getByRole("textbox", { name: "Operational search intent" }), { target: { value: "unsent draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Retry submitted search" }));
    await screen.findAllByText("current result");
    expect(mocks.search).toHaveBeenLastCalledWith("review", mocks.scope, {
      offset: 25, limit: 25, entity_type: "VirtualMachine", source: "ARG",
    });
    expect(screen.getByRole("textbox", { name: "Operational search intent" })).toHaveValue("unsent draft");
    expect(mocks.push).not.toHaveBeenCalled();
    expect(mocks.capabilities).toHaveBeenCalledTimes(1);
  });

  it("recovers readiness independently without rerunning or discarding query results", async () => {
    mocks.query = "q=review";
    mocks.capabilities.mockRejectedValueOnce(new Error("Readiness unavailable"));
    render(<SearchPage />);
    await screen.findByText("Readiness unavailable");
    await screen.findAllByText("current result");
    const panel = screen.getByRole("heading", { name: "Search readiness is unavailable" }).closest('[role="alert"]')!;
    expect(within(panel as HTMLElement).getByText(/You can still submit a known intent/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry search readiness" }));
    await screen.findByRole("button", { name: "show list of VMs" });
    expect(mocks.capabilities).toHaveBeenCalledTimes(2);
    expect(mocks.search).toHaveBeenCalledTimes(1);
    expect(screen.getAllByText("current result").length).toBeGreaterThan(0);
  });

  it("keeps repeated search failures explicit and preserves scoped setup navigation", async () => {
    mocks.scope = { subscription: ["sub-a", "sub-b"], owner: ["Operations"] };
    mocks.query = "q=review";
    mocks.search.mockRejectedValue(new Error("Provider still unavailable"));
    render(<SearchPage />);
    await screen.findByText("Provider still unavailable");
    const link = screen.getByRole("link", { name: "Review scoped connections" });
    const url = new URL(link.getAttribute("href")!, "http://test");
    expect(url.pathname).toBe("/connections");
    expect(url.searchParams.getAll("subscription")).toEqual(["sub-a", "sub-b"]);
    expect(url.searchParams.get("owner")).toBe("Operations");
    fireEvent.click(screen.getByRole("button", { name: "Retry submitted search" }));
    await waitFor(() => expect(mocks.search).toHaveBeenCalledTimes(2));
    await screen.findByRole("button", { name: "Retry submitted search" });
    expect(screen.queryByRole("region", { name: "Authorized records" })).not.toBeInTheDocument();
  });

  it("routes unsupported intents to the query instead of offering an identical failing retry", async () => {
    mocks.query = "q=unsupported";
    mocks.search.mockRejectedValueOnce(new Error("Unsupported intent"));
    render(<SearchPage />);
    await screen.findByRole("heading", { name: "Unsupported search intent" });
    expect(screen.getByRole("link", { name: "Review supported search intents" })).toHaveAttribute("href", "#search-query");
    expect(screen.queryByRole("button", { name: "Retry submitted search" })).not.toBeInTheDocument();
  });

  it.each([
    ["Situation", "Open situation", "/situations/"],
    ["CVE", "Open exposure", "/exposure/cves/"],
    ["BusinessService", "Open service", "/services/"],
    ["VirtualMachine", "Open authorized context", "/investigate"],
  ])("preserves all selected dimensions when opening %s", async (entityType, label, prefix) => {
    mocks.scope = {
      subscription: ["sub-a", "sub-b"], business_service: ["Payments"], application: ["Portal"],
      environment: ["prod"], subscription_connection: ["conn-a"], owner: ["Platform"],
      support_team: ["SRE"], region: ["eastus"], criticality: ["high"],
    };
    mocks.query = "q=first";
    mocks.search.mockResolvedValue({ ...result("row"), data: {
      ...result("row").data, results: [{ id: "record / & name", name: "Scoped row", entity_type: entityType }],
    } });
    render(<SearchPage />);
    const link = await screen.findByRole("link", { name: new RegExp(label) });
    const url = new URL(link.getAttribute("href")!, "http://127.0.0.1");
    expect(url.pathname.startsWith(prefix)).toBe(true);
    Object.entries(mocks.scope).forEach(([key, values]) => expect(url.searchParams.getAll(key)).toEqual(values));
    if (entityType === "VirtualMachine") {
      expect(url.searchParams.get("type")).toBe(entityType);
      expect(url.searchParams.get("value")).toBe("record / & name");
    } else expect(url.pathname).toBe(`${prefix}${encodeURIComponent("record / & name")}`);
  });

  it("reacquires evidence when restoring the already-current saved query", async () => {
    mocks.query = "q=show+list+of+VMs";
    render(<SearchPage />);
    await screen.findAllByText("current result");
    fireEvent.click(screen.getByRole("button", { name: "Open saved views" }));
    const link = await screen.findByRole("link", { name: "Saved VM query" });
    mocks.search.mockRejectedValueOnce(new Error("Current evidence could not be reacquired"));
    fireEvent.click(link);
    expect(await screen.findByText("Current evidence could not be reacquired")).toBeInTheDocument();
    expect(mocks.search).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("current result")).not.toBeInTheDocument();
    expect(mocks.push).not.toHaveBeenCalled();
  });
});
