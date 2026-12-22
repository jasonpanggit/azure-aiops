import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ScopeProvider } from "@/lib/scope-context";
import { buildSearchRecords } from "@/test/assistance-fixtures";

const { search, params } = vi.hoisted(() => ({ search: vi.fn(), params: { current: new URLSearchParams() } }));
vi.mock("next/navigation", () => ({ useSearchParams: () => params.current }));
vi.mock("@/lib/services", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/services")>(),
  contextApi: { search },
}));
import SearchPage from "./page";

const envelope = (data = buildSearchRecords()) => ({ data, scope: {}, evidence: [], knowledge_version: "layout" });
const renderPage = () => render(<ScopeProvider><SearchPage /></ScopeProvider>);

describe("Authorized search presentation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    params.current = new URLSearchParams();
    search.mockResolvedValue(envelope());
  });

  it("paginates loaded records, retains authorized targets and resets a new search", async () => {
    params.current = new URLSearchParams("q=resources+missing+ownership");
    renderPage();
    const results = await screen.findByRole("region", { name: "Authorized records", exact: true });
    expect(within(results).getAllByRole("article")).toHaveLength(20);
    expect(within(results).getByRole("status")).toHaveTextContent("Source results are truncated.");
    expect(within(results).getAllByRole("link", { name: /Open service/ })[0]).toHaveAttribute("href", "/services/Payments%20API");
    expect(within(results).getAllByRole("link", { name: /Open situation/ })[0]).toHaveAttribute("href", "/situations/Incident-1");
    expect(within(results).getAllByRole("link", { name: /Open exposure/ })[0]).toHaveAttribute("href", "/exposure/cves/CVE-2");
    expect(within(results).getAllByRole("link", { name: /Open authorized context/ })[0]).toHaveAttribute("href", "/investigate?type=Resource&value=Resource-3");
    expect(screen.queryByRole("button", { name: /Copilot/ })).toBeNull();
    fireEvent.click(within(results).getByRole("button", { name: "Next page", exact: true }));
    expect(within(results).getAllByRole("article")).toHaveLength(3);
    fireEvent.change(screen.getByRole("textbox", { name: "Operational search intent" }), { target: { value: "servers with failed patches" } });
    fireEvent.submit(screen.getByRole("form", { name: "Find authorized records" }));
    await waitFor(() => expect(within(screen.getByRole("region", { name: "Authorized records", exact: true })).getAllByRole("article")).toHaveLength(20));
    expect(search).toHaveBeenLastCalledWith("servers with failed patches", {});
  });

  it("retains legacy items and differentiates unavailable, unsupported and empty results", async () => {
    search.mockRejectedValueOnce(new Error("Source unavailable."));
    renderPage();
    const input = screen.getByRole("textbox", { name: "Operational search intent" });
    const form = screen.getByRole("form", { name: "Find authorized records" });
    fireEvent.change(input, { target: { value: "resources missing ownership" } });
    fireEvent.submit(form);
    expect(await screen.findByText("Search is unavailable")).toBeVisible();
    search.mockRejectedValueOnce(new Error("Unsupported intent"));
    fireEvent.submit(form);
    expect(await screen.findByText("Unsupported search intent")).toBeVisible();
    search.mockResolvedValueOnce(envelope({ intent: "resources_missing_ownership", items: [{ id: "legacy-resource", name: "Legacy resource" }], count: 1 }));
    fireEvent.submit(form);
    expect(await screen.findByRole("heading", { name: "Legacy resource" })).toBeVisible();
    search.mockResolvedValueOnce(envelope({ intent: "resources_missing_ownership", results: [], count: 0 }));
    fireEvent.submit(form);
    expect(await screen.findByText("No authorized records found")).toBeVisible();
  });
});
