import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  COPILOT_THREAD_STORAGE_KEY,
  ThreadContinuityProvider,
  useThreadContinuity,
} from "@/lib/copilot/thread-context";
import {
  beginOverviewRequest,
  clearRejectedOverviewRequest,
} from "@/lib/copilot/overview-recovery";
import { ScopeProvider } from "@/lib/scope-context";
import { ApiError } from "@/lib/types";
import { CopilotDrawer } from "./CopilotDrawer";
import { CopilotInsights } from "./CopilotInsights";

const { investigateContext, investigatePageInsight } = vi.hoisted(() => ({
  investigateContext: vi.fn(),
  investigatePageInsight: vi.fn(),
}));
const { investigateCanonical } = vi.hoisted(() => ({ investigateCanonical: vi.fn() }));
const recoveryMocks = vi.hoisted(() => ({
  requestReceipt: vi.fn(),
  retainedThread: vi.fn(),
  retainedThreads: vi.fn(),
}));
vi.mock("@/lib/services", async () => {
  const actual = await vi.importActual<typeof import("@/lib/services")>("@/lib/services");
  return {
    ...actual,
    investigatePageInsight,
    copilotApi: { ...actual.copilotApi, investigateContext, ...recoveryMocks },
  };
});
vi.mock("@/lib/copilot/page-adapters", async () => {
  const actual = await vi.importActual<typeof import("@/lib/copilot/page-adapters")>("@/lib/copilot/page-adapters");
  return { ...actual, investigateCanonical };
});

const snapshot = {
  version: "1" as const,
  page_kind: "network" as const,
  page_id: "network-topology",
  selected_resources: [],
  filters: { tab: ["gaps"] },
  freshness: [{ source: "ARG", observed_at: "2026-01-01T00:00:00Z", status: "fresh" as const }],
  scope: { declared: { subscription: ["sub-1"] }, authorized: true },
  evidence: [{ evidence_id: "network:gap:1", section: "network", data: { finding: "Firewall bypass" }, status: "ok" as const }],
  question: "default",
  rechecks: [],
};

const overviewRejectionSnapshot = {
  version: "2" as const,
  page_kind: "resource" as const,
  page_id: "operations-overview",
  coverage: { visible_count: 0, total_count: 0, complete: false },
  freshness: [],
  selected_entities: [],
  evidence: [],
  material_claims: [],
};

class DrawerTestLockManager {
  private readonly held = new Set<string>();

  request(
    name: string,
    _options: LockOptions,
    callback: (lock: Lock | null) => unknown,
  ): Promise<unknown> {
    if (this.held.has(name)) {
      return Promise.resolve(callback(null));
    }
    this.held.add(name);
    return Promise.resolve(callback({
      name,
      mode: "exclusive",
    } as Lock)).finally(() => {
      this.held.delete(name);
    });
  }
}

function RootContinuityMarker() {
  const continuity = useThreadContinuity();
  return (
    <output aria-label="root continuity">
      {continuity.thread?.threadId ?? "none"}
    </output>
  );
}

function TestProviders({ children }: { children: ReactNode }) {
  return (
    <ScopeProvider>
      <ThreadContinuityProvider>
        <RootContinuityMarker />
        {children}
      </ThreadContinuityProvider>
    </ScopeProvider>
  );
}

function SessionEndControl({ children }: { children: ReactNode }) {
  const continuity = useThreadContinuity();
  return (
    <>
      <output aria-label="active continuity">
        {continuity.thread?.threadId ?? "none"}
      </output>
      <output aria-label="continuity reset reason">
        {continuity.resetReason ?? "none"}
      </output>
      <button
        type="button"
        onClick={() => continuity.resetContinuity("session_end")}
      >
        End session
      </button>
      {children}
    </>
  );
}

describe("CopilotDrawer", () => {
  it("allows a page to own its insight panel without disabling the drawer", async () => {
    const pageSnapshot = { ...snapshot, page_kind: "resource" as const, evidence: [] };
    const { container, rerender } = render(
      <ScopeProvider>
        <div data-copilot-insights-slot />
        <CopilotDrawer open={false} onClose={() => undefined} starterQuestions={[]} snapshot={pageSnapshot} />
      </ScopeProvider>,
    );
    expect(await screen.findByText("Operations Copilot insights")).toBeInTheDocument();
    rerender(
      <ScopeProvider>
        <div data-copilot-insights-slot />
        <CopilotDrawer open showPageInsight={false} onClose={() => undefined} starterQuestions={[]} snapshot={pageSnapshot} />
      </ScopeProvider>,
    );
    expect(container.querySelector("[data-copilot-insights-slot]")).toBeEmptyDOMElement();
    expect(screen.getByRole("dialog", { name: "Operations Copilot" })).toBeInTheDocument();
  });

  beforeEach(() => {
    let nonce = 0;
    const lockManager = new DrawerTestLockManager();
    vi.stubGlobal("navigator", Object.create(
      globalThis.navigator,
      { locks: { configurable: true, value: lockManager } },
    ));
    vi.stubGlobal("crypto", {
      getRandomValues: (buffer: Uint8Array) => buffer.fill(++nonce),
      subtle: {
        digest: async (_algorithm: string, value: BufferSource) => {
          const input = new Uint8Array(value as ArrayBuffer);
          const output = new Uint8Array(32);
          input.forEach((byte, index) => {
            output[index % output.length] ^= byte;
          });
          return output.buffer;
        },
      },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function canonicalSnapshot(tab: "os" | "software" | "azure") {
    return {
      version: "2" as const,
      page_kind: "inventory" as const,
      page_id: "inventory" as const,
      coverage: { visible_count: 1, total_count: 1, complete: true },
      freshness: [],
      evidence: [{
        evidence_id: `inventory:${tab}:context`,
        source: `inventory/${tab}_observations`,
        status: "ok" as const,
        observed_at: "2026-08-25T10:00:00Z",
        resource_id: `inventory://${tab}/context`,
        data: { inventory_context: { tab, filters: {} } },
      }],
    };
  }

  function canonicalResult(threadId: string, citationId: string) {
    return {
      data: {
        contract_version: "1" as const,
        status: "ok" as const,
        policy_status: "accepted" as const,
        fallback_reason: "",
        selected_specialists: ["inventory_data_health"],
        selected_tools: ["inventory_resources"],
        tool_results: [],
        uncertainty: [],
        coverage: { visible_count: 1, total_count: 1, complete: true },
        citations: [{
          citation_id: citationId,
          source: "inventory/server",
          status: "ok",
          observed_at: "2026-08-25T10:00:00Z",
          resource_id: "",
        }],
        thread_id: threadId,
        thread_revision: 1,
        mutation_authorized: false as const,
      },
      evidence: [],
      warnings: [],
    };
  }

  it("submits the exact typed page snapshot and renders deterministic citations", async () => {
    investigateContext.mockResolvedValue({
      data: {
        page_kind: "network",
        page_id: "network-topology",
        snapshot_hash: "hash",
        stages: ["validated", "deterministic"],
        findings: [{
          finding_id: "NET-FW-001:network:gap:1",
          resource_ids: [],
          check_id: "NET-FW-001",
          policy_id: "NET-FW-001",
          source_status: "ok",
          status: "verified",
          summary: "Firewall bypass",
          evidence_refs: ["network:gap:1"],
          confidence: "high",
          uncertainty: [],
          stale: false,
          next_check: "Recheck network:gap:1",
          actionable: true,
        }],
        tool_calls: [],
        synthesis_mode: "deterministic",
        synthesis_agent: "",
        synthesis: null,
        warnings: [],
      },
      evidence: [],
      warnings: [],
    });
    render(
      <TestProviders>
        <CopilotDrawer open onClose={vi.fn()} contextLabel="Network" snapshot={snapshot} starterQuestions={[]} />
      </TestProviders>,
    );
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "What is wrong?" } });
    fireEvent.click(screen.getByRole("button", { name: /^Send$/ }));
    await waitFor(() => expect(investigateContext).toHaveBeenCalledWith({ ...snapshot, question: "What is wrong?" }));
    expect(await screen.findByText("Verified finding")).toBeInTheDocument();
    expect(screen.getByText(/Foundry narration was not produced/)).toBeInTheDocument();
  });

  it("renders a duplicated backend warning only once", async () => {
    const warning = "Foundry narration unavailable; deterministic findings returned";
    investigateContext.mockResolvedValue({
      data: {
        findings: [],
        tool_calls: [],
        synthesis_mode: "deterministic",
        warnings: [warning],
      },
      evidence: [],
      warnings: [warning],
    });
    render(
      <TestProviders>
        <CopilotDrawer open onClose={vi.fn()} contextLabel="Network" snapshot={snapshot} starterQuestions={[]} />
      </TestProviders>,
    );
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "What is wrong?" } });
    fireEvent.click(screen.getByRole("button", { name: /^Send$/ }));

    await waitFor(() => expect(investigateContext).toHaveBeenCalled());
    expect(screen.getAllByText(warning)).toHaveLength(1);
  });

  it("does not repeat narrated findings as cards", async () => {
    investigateContext.mockResolvedValue({
      data: {
        findings: [{
          finding_id: "NET-FW-001:network:gap:1",
          resource_ids: [],
          check_id: "NET-FW-001",
          policy_id: "NET-FW-001",
          source_status: "ok",
          status: "verified",
          summary: "Firewall bypass",
          evidence_refs: ["network:gap:1"],
          confidence: "high",
          uncertainty: [],
          stale: false,
          next_check: "Recheck network:gap:1",
          actionable: true,
        }],
        tool_calls: [],
        synthesis_mode: "foundry",
        synthesis_agent: "aiops-network-agent",
        synthesis: {
          mode: "foundry",
          narration: "UAT cannot reach PROD on the evidence available.",
        },
        warnings: [],
      },
      evidence: [],
      warnings: [],
    });
    render(
      <TestProviders>
        <CopilotDrawer open onClose={vi.fn()} contextLabel="Network" snapshot={snapshot} starterQuestions={[]} />
      </TestProviders>,
    );
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Can UAT reach PROD?" } });
    fireEvent.click(screen.getByRole("button", { name: /^Send$/ }));

    expect(await screen.findByText("UAT cannot reach PROD on the evidence available.")).toBeInTheDocument();
    expect(screen.queryByText("Verified finding")).not.toBeInTheDocument();
    expect(screen.queryByText("Firewall bypass")).not.toBeInTheDocument();
  });

  it("does not attribute unverified contextual synthesis to Foundry", async () => {
    investigateContext.mockResolvedValue({
      data: {
        findings: [],
        tool_calls: [],
        synthesis_mode: "unattributed",
        synthesis_agent: "",
        synthesis: { mode: "unattributed", narration: "Cited contextual finding." },
        warnings: [],
      },
      evidence: [],
      warnings: [],
    });
    render(
      <TestProviders>
        <CopilotDrawer open onClose={vi.fn()} contextLabel="Network" snapshot={snapshot} starterQuestions={[]} />
      </TestProviders>,
    );
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "What happened?" } });
    fireEvent.click(screen.getByRole("button", { name: /^Send$/ }));

    expect(await screen.findByText("Cited contextual finding.")).toBeInTheDocument();
    expect(screen.queryByText(/Narrated by/)).not.toBeInTheDocument();
  });

  it("renders cited deterministic fallback with explicit coverage and uncertainty", async () => {
    investigateCanonical.mockResolvedValue({
      data: {
        contract_version: "1",
        status: "partial",
        policy_status: "fallback",
        fallback_reason: "planner_unavailable",
        selected_specialists: ["inventory_data_health"],
        selected_tools: ["inventory_resources"],
        tool_results: [{
          call_id: "0:0:inventory_data_health:inventory_resources",
          specialist_id: "inventory_data_health",
          tool: "inventory_resources",
          status: "ok",
          data: { resources: [{ name: "app-1" }] },
          evidence: [],
          warning: "",
        }],
        uncertainty: ["visible subset is incomplete", "arc freshness is partial"],
        coverage: { visible_count: 1, total_count: 4, complete: false },
        citations: [{
          citation_id: "inventory:azure:stable",
          source: "inventory/resource_observations",
          status: "ok",
          observed_at: "2026-08-25T10:00:00Z",
          resource_id: "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.App/containerApps/app-1",
        }],
        thread_id: "thr-0123456789abcdef0123456789abcdef",
        thread_revision: 1,
        mutation_authorized: false,
      },
      evidence: [],
      warnings: [],
    });
    const inventorySnapshot = {
      version: "2" as const,
      page_kind: "inventory" as const,
      page_id: "inventory" as const,
      coverage: { visible_count: 1, total_count: 4, complete: false },
      freshness: [],
      evidence: [],
    };

    render(
      <TestProviders>
        <CopilotDrawer
          open
          onClose={vi.fn()}
          contextLabel="Inventory"
          requestedScope={{ subscription: ["sub-a"] }}
          snapshot={inventorySnapshot}
          starterQuestions={[{
            label: "Review inventory health",
            specialistId: "inventory_data_health",
            tool: "inventory_resources",
            toolArguments: {},
          }]}
        />
      </TestProviders>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Review inventory health/ }));

    expect(await screen.findByText("Showing governed results directly because optional narration is unavailable.")).toBeInTheDocument();
    expect(screen.getByText("1 of 4 visible records")).toBeInTheDocument();
    expect(screen.getByText("visible subset is incomplete")).toBeInTheDocument();
    expect(screen.getByText("inventory:azure:stable")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /approve/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /execute/i })).not.toBeInTheDocument();
  });

  it("supports isolated direct renders without making browser continuity authoritative", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    investigateCanonical.mockResolvedValue(
      canonicalResult(
        "thr-77777777777777777777777777777777",
        "server:isolated",
      ),
    );

    render(
      <ScopeProvider>
        <CopilotDrawer
          open
          onClose={vi.fn()}
          contextLabel="Inventory"
          requestedScope={{ subscription: ["sub-a"] }}
          snapshot={canonicalSnapshot("os")}
          starterQuestions={[{ label: "Review isolated evidence" }]}
        />
      </ScopeProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /^Review isolated evidence/ }));

    expect(await screen.findByText("server:isolated")).toBeInTheDocument();
    expect(window.sessionStorage).toHaveLength(0);
  });

  it("labels evidence age only from server-returned citation state", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    const result = canonicalResult(
      "thr-44444444444444444444444444444444",
      "server:historical",
    );
    investigateCanonical.mockResolvedValue({
      ...result,
      data: {
        ...result.data,
        citations: [
          {
            ...result.data.citations[0],
            citation_id: "server:historical",
            status: "ok",
            observation_status: "historical",
          },
          {
            ...result.data.citations[0],
            citation_id: "server:revalidated",
            status: "ok",
            observation_status: "revalidated",
          },
          {
            ...result.data.citations[0],
            citation_id: "server:current",
            status: "ok",
            observation_status: "current",
          },
          {
            ...result.data.citations[0],
            citation_id: "server:outcome-only",
            status: "historical",
          },
        ],
      },
    });

    render(
      <TestProviders>
        <CopilotDrawer
          open
          onClose={vi.fn()}
          contextLabel="Inventory"
          requestedScope={{ subscription: ["sub-a"] }}
          snapshot={{
            ...canonicalSnapshot("os"),
            freshness: [{
              source: "inventory/os_observations",
              observed_at: "2026-08-25T10:00:00Z",
              status: "stale" as const,
            }],
          }}
          starterQuestions={[{ label: "Review carried evidence" }]}
        />
      </TestProviders>,
    );
    fireEvent.click(screen.getByRole("button", { name: /^Review carried evidence/ }));

    expect(await screen.findByText("Historical evidence")).toBeInTheDocument();
    expect(screen.getByText("Revalidated evidence")).toBeInTheDocument();
    expect(screen.getByText("Current evidence")).toBeInTheDocument();
    expect(screen.getByText("server:historical")).toBeInTheDocument();
    expect(screen.getByText("server:revalidated")).toBeInTheDocument();
    expect(screen.getByText("server:current")).toBeInTheDocument();
    expect(screen.getByText("server:outcome-only")).toBeInTheDocument();
    expect(screen.getAllByText("Historical evidence")).toHaveLength(1);
  });

  it.each([
    ["expired", "Thread expired at 2026-09-07T00:00:00Z"],
    ["unknown", "Unknown investigation thread"],
    ["deleted", "Thread was deleted by operator-a"],
    ["mismatch", "Thread belongs to a different principal"],
  ])(
    "uses the same non-disclosing reset UI for a server-returned %s thread",
    async (reason, serverMessage) => {
      investigateCanonical.mockClear();
      window.sessionStorage.clear();
      window.sessionStorage.setItem(COPILOT_THREAD_STORAGE_KEY, JSON.stringify({
        thread_id: "thr-55555555555555555555555555555555",
        thread_revision: 4,
      }));
      investigateCanonical.mockRejectedValueOnce(new ApiError(
        404,
        "not_found",
        serverMessage,
        { field: "thread_id", reason },
      ));

      render(
        <TestProviders>
          <CopilotDrawer
            open
            onClose={vi.fn()}
            contextLabel="Inventory"
            requestedScope={{ subscription: ["sub-a"] }}
            snapshot={canonicalSnapshot("os")}
            starterQuestions={[{ label: "Continue investigation" }]}
          />
        </TestProviders>,
      );
      await waitFor(() => {
        expect(screen.getByLabelText("root continuity")).toHaveTextContent(
          "thr-55555555555555555555555555555555",
        );
      });
      fireEvent.click(screen.getByRole("button", { name: /^Continue investigation/ }));

      expect(await screen.findByText(
        "This investigation is no longer available. Start a new investigation to continue.",
      )).toBeInTheDocument();
      expect(screen.queryByText(serverMessage)).not.toBeInTheDocument();
      expect(window.sessionStorage.getItem(COPILOT_THREAD_STORAGE_KEY)).toBeNull();
      expect(investigateCanonical).toHaveBeenCalledWith(
        expect.objectContaining({
          thread_id: "thr-55555555555555555555555555555555",
        }),
        { subscription: ["sub-a"] },
      );
    },
  );

  it("discards a response that resolves after the session ends", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    const threadId = "thr-88888888888888888888888888888888";
    window.sessionStorage.setItem(COPILOT_THREAD_STORAGE_KEY, JSON.stringify({
      thread_id: threadId,
      thread_revision: 2,
    }));
    let resolveRequest:
      | ((value: ReturnType<typeof canonicalResult>) => void)
      | undefined;
    investigateCanonical.mockReturnValue(new Promise((resolve) => {
      resolveRequest = resolve;
    }));

    render(
      <TestProviders>
        <SessionEndControl>
          <CopilotDrawer
            open
            onClose={vi.fn()}
            contextLabel="Inventory"
            requestedScope={{ subscription: ["sub-a"] }}
            snapshot={canonicalSnapshot("os")}
            starterQuestions={[{ label: "Continue before logout" }]}
          />
        </SessionEndControl>
      </TestProviders>,
    );
    await waitFor(() => {
      expect(screen.getByLabelText("active continuity")).toHaveTextContent(threadId);
    });
    fireEvent.click(screen.getByRole("button", { name: /^Continue before logout/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalledWith(
      expect.objectContaining({ thread_id: threadId }),
      { subscription: ["sub-a"] },
    ));

    fireEvent.click(screen.getByRole("button", { name: "End session" }));
    expect(window.sessionStorage.getItem(COPILOT_THREAD_STORAGE_KEY)).toBeNull();

    await act(async () => {
      resolveRequest?.(
        canonicalResult(
          "thr-99999999999999999999999999999999",
          "server:after-logout",
        ),
      );
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(screen.queryByText(/Gathering the visible page evidence/)).not.toBeInTheDocument();
    });
    expect(screen.queryByText("server:after-logout")).not.toBeInTheDocument();
    expect(screen.getByLabelText("active continuity")).toHaveTextContent("none");
    expect(screen.getByLabelText("continuity reset reason")).toHaveTextContent("session_end");
    expect(window.sessionStorage.getItem(COPILOT_THREAD_STORAGE_KEY)).toBeNull();
  });

  it("ignores a late thread 404 without overwriting the session-end reset", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    const threadId = "thr-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    window.sessionStorage.setItem(COPILOT_THREAD_STORAGE_KEY, JSON.stringify({
      thread_id: threadId,
      thread_revision: 3,
    }));
    let rejectRequest: ((reason: unknown) => void) | undefined;
    investigateCanonical.mockReturnValue(new Promise((_resolve, reject) => {
      rejectRequest = reject;
    }));

    render(
      <TestProviders>
        <SessionEndControl>
          <CopilotDrawer
            open
            onClose={vi.fn()}
            contextLabel="Inventory"
            requestedScope={{ subscription: ["sub-a"] }}
            snapshot={canonicalSnapshot("os")}
            starterQuestions={[{ label: "Continue before rejection" }]}
          />
        </SessionEndControl>
      </TestProviders>,
    );
    await waitFor(() => {
      expect(screen.getByLabelText("active continuity")).toHaveTextContent(threadId);
    });
    fireEvent.click(screen.getByRole("button", { name: /^Continue before rejection/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "End session" }));

    await act(async () => {
      rejectRequest?.(new ApiError(
        404,
        "not_found",
        "Thread belonged to another principal",
        { field: "thread_id", reason: "mismatch" },
      ));
      await Promise.resolve();
    });

    expect(screen.getByLabelText("continuity reset reason")).toHaveTextContent("session_end");
    expect(screen.queryByText(/another principal/i)).not.toBeInTheDocument();
    expect(screen.queryByText(
      "This investigation is no longer available. Start a new investigation to continue.",
    )).not.toBeInTheDocument();
    expect(window.sessionStorage.getItem(COPILOT_THREAD_STORAGE_KEY)).toBeNull();
  });

  it("redacts a late legacy response after the session ends", async () => {
    investigateContext.mockReset();
    let resolveLegacy: ((value: {
      data: {
        findings: Array<{
          finding_id: string;
          status: "verified";
          summary: string;
          check_id: string;
          evidence_refs: string[];
          next_check: string;
        }>;
        tool_calls: [];
        synthesis_mode: "deterministic";
        warnings: [];
      };
      evidence: [];
      warnings: [];
    }) => void) | undefined;
    investigateContext.mockReturnValue(new Promise((resolve) => {
      resolveLegacy = resolve;
    }));

    render(
      <TestProviders>
        <SessionEndControl>
          <CopilotDrawer
            open
            onClose={vi.fn()}
            contextLabel="Network"
            snapshot={snapshot}
            starterQuestions={[{ label: "Run legacy request" }]}
          />
        </SessionEndControl>
      </TestProviders>,
    );
    fireEvent.click(screen.getByRole("button", { name: /^Run legacy request/ }));
    await waitFor(() => expect(investigateContext).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "End session" }));

    await act(async () => {
      resolveLegacy?.({
        data: {
          findings: [{
            finding_id: "late-legacy",
            status: "verified",
            summary: "Late legacy finding",
            check_id: "LEGACY-1",
            evidence_refs: ["legacy:evidence"],
            next_check: "Recheck",
          }],
          tool_calls: [],
          synthesis_mode: "deterministic",
          warnings: [],
        },
        evidence: [],
        warnings: [],
      });
      await Promise.resolve();
    });

    expect(screen.queryByText("Late legacy finding")).not.toBeInTheDocument();
    expect(screen.getByLabelText("continuity reset reason")).toHaveTextContent("session_end");
    expect(screen.getByText(/Answers stay scoped/)).toBeInTheDocument();
  });

  it("prevents an unmounted drawer response from replacing the next page thread", async () => {
    investigateCanonical.mockReset();
    window.sessionStorage.clear();
    const firstThread = "thr-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    const secondThread = "thr-cccccccccccccccccccccccccccccccc";
    let resolveFirst:
      | ((value: ReturnType<typeof canonicalResult>) => void)
      | undefined;
    investigateCanonical
      .mockReturnValueOnce(new Promise((resolve) => {
        resolveFirst = resolve;
      }))
      .mockResolvedValueOnce(
        canonicalResult(secondThread, "server:page-b"),
      );

    function NavigationHarness({ page }: { page: "a" | "b" }) {
      const continuity = useThreadContinuity();
      return (
        <>
          <output aria-label="navigation continuity">
            {continuity.thread?.threadId ?? "none"}
          </output>
          <CopilotDrawer
            key={page}
            open
            onClose={vi.fn()}
            contextLabel={`Page ${page.toUpperCase()}`}
            requestedScope={{ subscription: ["sub-a"] }}
            snapshot={canonicalSnapshot(page === "a" ? "os" : "software")}
            starterQuestions={[{
              label: page === "a" ? "Ask from page A" : "Ask from page B",
            }]}
          />
        </>
      );
    }

    const view = render(
      <TestProviders><NavigationHarness page="a" /></TestProviders>,
    );
    fireEvent.click(screen.getByRole("button", { name: /^Ask from page A/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalledTimes(1));

    view.rerender(
      <TestProviders><NavigationHarness page="b" /></TestProviders>,
    );
    fireEvent.click(screen.getByRole("button", { name: /^Ask from page B/ }));
    expect(await screen.findByText("server:page-b")).toBeInTheDocument();
    expect(screen.getByLabelText("navigation continuity")).toHaveTextContent(secondThread);

    await act(async () => {
      resolveFirst?.(canonicalResult(firstThread, "server:late-page-a"));
      await Promise.resolve();
    });

    expect(screen.getByLabelText("navigation continuity")).toHaveTextContent(secondThread);
    expect(screen.getByText("server:page-b")).toBeInTheDocument();
    expect(screen.queryByText("server:late-page-a")).not.toBeInTheDocument();
    expect(JSON.parse(
      window.sessionStorage.getItem(COPILOT_THREAD_STORAGE_KEY)!,
    )).toEqual({
      thread_id: secondThread,
      thread_revision: 1,
    });
  });

  it("keeps deterministic current-page evidence visible when optional narration is unavailable", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    const result = canonicalResult(
      "thr-66666666666666666666666666666666",
      "server:current-page",
    );
    investigateCanonical.mockResolvedValue({
      ...result,
      data: {
        ...result.data,
        status: "partial",
        policy_status: "fallback",
        fallback_reason: "narration_provider_unavailable",
        tool_results: [{
          call_id: "0:0:inventory_data_health:inventory_resources",
          specialist_id: "inventory_data_health",
          tool: "inventory_resources",
          status: "ok",
          data: { finding: "Current deterministic finding" },
          evidence: [],
          warning: "",
        }],
        uncertainty: ["Optional narration provider unavailable; deterministic evidence retained."],
        citations: [{
          ...result.data.citations[0],
          citation_id: "server:current-page",
          status: "ok",
          observation_status: "current",
        }],
      },
    });

    render(
      <TestProviders>
        <CopilotDrawer
          open
          onClose={vi.fn()}
          contextLabel="Inventory"
          requestedScope={{ subscription: ["sub-a"] }}
          snapshot={canonicalSnapshot("azure")}
          starterQuestions={[{ label: "Review current evidence" }]}
        />
      </TestProviders>,
    );
    fireEvent.click(screen.getByRole("button", { name: /^Review current evidence/ }));

    expect(await screen.findByText("Current deterministic finding")).toBeInTheDocument();
    expect(screen.getByText(
      "Optional narration provider unavailable; deterministic evidence retained.",
    )).toBeInTheDocument();
    expect(screen.getByText(
      "Showing governed results directly because optional narration is unavailable.",
    )).toBeInTheDocument();
    expect(screen.getByText("Current evidence")).toBeInTheDocument();
    expect(screen.getByText("server:current-page")).toBeInTheDocument();
  });

  it("restores only the opaque server thread ID across remount", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    const threadId = "thr-0123456789abcdef0123456789abcdef";
    investigateCanonical.mockResolvedValue({
      data: {
        contract_version: "1",
        status: "empty",
        policy_status: "fallback",
        fallback_reason: "planner_unavailable",
        selected_specialists: ["inventory_data_health"],
        selected_tools: ["inventory_resources"],
        tool_results: [],
        uncertainty: [],
        coverage: { visible_count: 0, total_count: 0, complete: true },
        citations: [],
        thread_id: threadId,
        thread_revision: 1,
        mutation_authorized: false,
      },
      evidence: [],
      warnings: [],
    });
    const inventorySnapshot = {
      version: "2" as const,
      page_kind: "inventory" as const,
      page_id: "inventory" as const,
      coverage: { visible_count: 0, total_count: 0, complete: true },
      freshness: [],
      evidence: [],
    };
    const props = {
      open: true,
      onClose: vi.fn(),
      contextLabel: "Inventory",
      requestedScope: { subscription: ["sub-a"] },
      snapshot: inventorySnapshot,
      starterQuestions: [{ label: "Review inventory health" }],
    };

    const first = render(<TestProviders><CopilotDrawer {...props} /></TestProviders>);
    fireEvent.click(screen.getByRole("button", { name: /Review inventory health/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalledTimes(1));
    first.unmount();

    expect(window.sessionStorage).toHaveLength(1);
    const storedKey = window.sessionStorage.key(0);
    expect(storedKey).toBe(COPILOT_THREAD_STORAGE_KEY);
    expect(JSON.parse(window.sessionStorage.getItem(storedKey!)!)).toEqual({
      thread_id: threadId,
      thread_revision: 1,
    });

    render(<TestProviders><CopilotDrawer {...props} /></TestProviders>);
    await waitFor(() => {
      expect(screen.getByLabelText("root continuity")).toHaveTextContent(threadId);
    });
    fireEvent.click(screen.getByRole("button", { name: /Review inventory health/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalledTimes(2));
    expect(investigateCanonical.mock.calls[1][0]).toMatchObject({ thread_id: threadId });
  });

  it("clears an expired opaque thread so retry starts a new server thread", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    const expiredThread = "thr-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const replacementThread = "thr-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    const inventorySnapshot = {
      version: "2" as const,
      page_kind: "inventory" as const,
      page_id: "inventory" as const,
      coverage: { visible_count: 0, total_count: 0, complete: true },
      freshness: [],
      evidence: [],
    };
    const props = {
      open: true,
      onClose: vi.fn(),
      contextLabel: "Inventory",
      requestedScope: { subscription: ["sub-a"] },
      snapshot: inventorySnapshot,
      starterQuestions: [{ label: "Review inventory health" }],
    };
    investigateCanonical.mockResolvedValueOnce({
      ...canonicalResult(expiredThread, "server:seed"),
      data: {
        ...canonicalResult(expiredThread, "server:seed").data,
        citations: [],
      },
    });
    const seeded = render(<TestProviders><CopilotDrawer {...props} /></TestProviders>);
    fireEvent.click(screen.getByRole("button", { name: /Review inventory health/ }));
    await waitFor(() => expect(window.sessionStorage).toHaveLength(1));
    seeded.unmount();

    investigateCanonical.mockReset();
    investigateCanonical
      .mockRejectedValueOnce(new ApiError(
        404,
        "not_found",
        "Investigation thread not found",
        { field: "thread_id" },
      ))
      .mockResolvedValueOnce({
        data: {
          contract_version: "1",
          status: "empty",
          policy_status: "fallback",
          fallback_reason: "planner_unavailable",
          selected_specialists: ["inventory_data_health"],
          selected_tools: ["inventory_resources"],
          tool_results: [],
          uncertainty: [],
          coverage: { visible_count: 0, total_count: 0, complete: true },
          citations: [],
          thread_id: replacementThread,
          thread_revision: 1,
          mutation_authorized: false,
        },
        evidence: [],
        warnings: [],
      });

    render(
      <TestProviders>
        <CopilotDrawer {...props} />
      </TestProviders>,
    );
    await waitFor(() => {
      expect(screen.getByLabelText("root continuity")).toHaveTextContent(expiredThread);
    });
    fireEvent.click(screen.getByRole("button", { name: /Review inventory health/ }));
    expect(await screen.findByText(
      "This investigation is no longer available. Start a new investigation to continue.",
    )).toBeInTheDocument();
    expect(screen.queryByText("Investigation thread not found")).not.toBeInTheDocument();
    expect(window.sessionStorage).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: /Review inventory health/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalledTimes(2));
    expect(investigateCanonical.mock.calls[1][0]).not.toHaveProperty("thread_id");
    expect(window.sessionStorage).toHaveLength(1);
    expect(JSON.parse(
      window.sessionStorage.getItem(COPILOT_THREAD_STORAGE_KEY)!,
    )).toEqual({
      thread_id: replacementThread,
      thread_revision: 1,
    });
  });

  it("redacts the transcript and revalidates the retained thread when scope narrows", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    investigateCanonical.mockResolvedValue(
      canonicalResult("thr-11111111111111111111111111111111", "server:wide"),
    );
    const props = {
      open: true,
      onClose: vi.fn(),
      contextLabel: "Inventory",
      requestedScope: { subscription: ["sub-a", "sub-b"] },
      snapshot: canonicalSnapshot("os"),
      starterQuestions: [{ label: "Review inventory" }],
    };
    const view = render(<TestProviders><CopilotDrawer {...props} /></TestProviders>);

    fireEvent.click(screen.getByRole("button", { name: /Review inventory/ }));
    expect(await screen.findByText("server:wide")).toBeInTheDocument();
    expect(window.sessionStorage).toHaveLength(1);

    view.rerender(
      <TestProviders>
        <CopilotDrawer
          {...props}
          requestedScope={{ subscription: ["sub-a"] }}
        />
      </TestProviders>,
    );

    expect(screen.queryByText("server:wide")).not.toBeInTheDocument();
    expect(window.sessionStorage).toHaveLength(1);
    expect(screen.getByText(/Answers stay scoped/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Review inventory/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalledTimes(2));
    expect(investigateCanonical.mock.calls[1][0]).toMatchObject({
      requested_scope: { subscription: ["sub-a"] },
      thread_id: "thr-11111111111111111111111111111111",
    });
  });

  it("redacts the transcript but retains continuity when the page context changes", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    investigateCanonical.mockResolvedValue(
      canonicalResult("thr-22222222222222222222222222222222", "server:os"),
    );
    const props = {
      open: true,
      onClose: vi.fn(),
      contextLabel: "Inventory",
      requestedScope: { subscription: ["sub-a"] },
      snapshot: canonicalSnapshot("os"),
      starterQuestions: [{ label: "Review inventory" }],
    };
    const view = render(<TestProviders><CopilotDrawer {...props} /></TestProviders>);

    fireEvent.click(screen.getByRole("button", { name: /Review inventory/ }));
    expect(await screen.findByText("server:os")).toBeInTheDocument();

    view.rerender(
      <TestProviders>
        <CopilotDrawer {...props} snapshot={canonicalSnapshot("software")} />
      </TestProviders>,
    );

    expect(screen.queryByText("server:os")).not.toBeInTheDocument();
    expect(window.sessionStorage).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: /Review inventory/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalledTimes(2));
    expect(investigateCanonical.mock.calls[1][0]).toMatchObject({
      thread_id: "thr-22222222222222222222222222222222",
      snapshot: canonicalSnapshot("software"),
    });
  });

  it("ignores an in-flight response from the previous context", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    let resolveRequest: ((value: ReturnType<typeof canonicalResult>) => void) | undefined;
    investigateCanonical.mockReturnValue(new Promise((resolve) => {
      resolveRequest = resolve;
    }));
    const props = {
      open: true,
      onClose: vi.fn(),
      contextLabel: "Inventory",
      requestedScope: { subscription: ["sub-a"] },
      snapshot: canonicalSnapshot("os"),
      starterQuestions: [{ label: "Review inventory" }],
    };
    const view = render(<TestProviders><CopilotDrawer {...props} /></TestProviders>);

    fireEvent.click(screen.getByRole("button", { name: /Review inventory/ }));
    expect(screen.getByText(/Gathering the visible page evidence/)).toBeInTheDocument();
    view.rerender(
      <TestProviders>
        <CopilotDrawer {...props} snapshot={canonicalSnapshot("azure")} />
      </TestProviders>,
    );
    resolveRequest?.(
      canonicalResult("thr-33333333333333333333333333333333", "server:stale"),
    );

    await waitFor(() => {
      expect(screen.queryByText(/Gathering the visible page evidence/)).not.toBeInTheDocument();
    });
    expect(screen.queryByText("server:stale")).not.toBeInTheDocument();
    expect(window.sessionStorage).toHaveLength(0);
  });

  it("serializes requests within the same context", async () => {
    investigateCanonical.mockClear();
    window.sessionStorage.clear();
    investigateCanonical.mockReturnValue(new Promise(() => undefined));
    const props = {
      open: true,
      onClose: vi.fn(),
      contextLabel: "Inventory",
      requestedScope: { subscription: ["sub-a"] },
      snapshot: canonicalSnapshot("os"),
      starterQuestions: [{ label: "Review inventory" }],
    };
    render(<TestProviders><CopilotDrawer {...props} /></TestProviders>);

    const starter = screen.getByRole("button", { name: /Review inventory/ });
    fireEvent.click(starter);
    fireEvent.click(starter);
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "Concurrent question" },
    });
    fireEvent.keyDown(screen.getByRole("textbox"), {
      key: "Enter",
      code: "Enter",
    });

    expect(investigateCanonical).toHaveBeenCalledTimes(1);
    expect(starter).toBeDisabled();
  });

  it("persists an overview key and continues only the exact returned revision", async () => {
    investigateCanonical.mockReset();
    window.sessionStorage.clear();
    const threadId = "thr-dddddddddddddddddddddddddddddddd";
    const overviewSnapshot = {
      version: "2" as const,
      page_kind: "resource" as const,
      page_id: "operations-overview",
      coverage: { visible_count: 0, total_count: 0, complete: false },
      freshness: [],
      selected_entities: [],
      evidence: [],
      material_claims: [],
    };
    investigateCanonical.mockImplementation(async (request) => ({
      ...canonicalResult(threadId, "server:overview"),
      data: {
        ...canonicalResult(threadId, "server:overview").data,
        request_key: request.request_key,
        question: request.question,
        thread_revision: (request.expected_thread_revision ?? 0) + 1,
        status: "partial",
        synthesis: {
          status: "degraded",
          claims: [{ summary: "One situation requires review." }],
        },
      },
    }));
    render(
      <ScopeProvider>
        <CopilotDrawer
          open
          showPageInsight={false}
          onClose={vi.fn()}
          requestedScope={{ subscription: ["sub-a"] }}
          snapshot={overviewSnapshot}
          starterQuestions={[{ label: "Review overview" }]}
        />
      </ScopeProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    expect(await screen.findByText("One situation requires review.")).toBeInTheDocument();
    const first = investigateCanonical.mock.calls[0][0];
    expect(first.request_key).toMatch(/^req-[0-9]{13}-[a-f0-9]{32}$/);
    expect(first).not.toHaveProperty("thread_id");
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();

    fireEvent.change(screen.getByRole("textbox"), { target: { value: "And now?" } });
    fireEvent.click(screen.getByRole("button", { name: /^Send$/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalledTimes(2));
    const second = investigateCanonical.mock.calls[1][0];
    expect(second.thread_id).toBe(threadId);
    expect(second.expected_thread_revision).toBe(1);
    expect(second.request_key).not.toBe(first.request_key);
  });

  it.each([
    ["verified", { mode: "foundry", coordinator: { name: "executive", version: "2", model: "model" } }, true],
    ["unattributed", {}, false],
  ])("labels %s overview synthesis honestly", async (_case, provenance, attributed) => {
    investigateCanonical.mockReset();
    window.sessionStorage.clear();
    const threadId = "thr-dddddddddddddddddddddddddddddddd";
    investigateCanonical.mockImplementation(async (request) => ({
      ...canonicalResult(threadId, "server:overview"),
      data: {
        ...canonicalResult(threadId, "server:overview").data,
        request_key: request.request_key,
        question: request.question,
        synthesis: {
          status: "synthesized",
          claims: [{ summary: "One situation requires review." }],
          ...provenance,
        },
      },
    }));
    render(
      <ScopeProvider>
        <CopilotDrawer
          open
          showPageInsight={false}
          onClose={vi.fn()}
          requestedScope={{ subscription: ["sub-a"] }}
          snapshot={overviewRejectionSnapshot}
          starterQuestions={[{ label: "Review overview" }]}
        />
      </ScopeProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    expect(await screen.findByText("One situation requires review.")).toBeInTheDocument();
    expect(Boolean(screen.queryByText("Narrated by executive."))).toBe(attributed);
  });

  it.each([
    [400, "invalid_request"],
    [409, "conflict"],
  ] as const)("unblocks the drawer after a key-bound pre-admission %i", async (status, code) => {
    investigateCanonical.mockReset();
    window.sessionStorage.clear();
    investigateCanonical
      .mockImplementationOnce(async (request) => {
        throw new ApiError(status, code, "The overview request was rejected.", {
          admission_status: "rejected_before_admission",
          request_key: request.request_key,
        });
      })
      .mockImplementationOnce(async (request) => ({
        ...canonicalResult("thr-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "server:new"),
        data: {
          ...canonicalResult("thr-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "server:new").data,
          request_key: request.request_key,
          question: request.question,
        },
      }));
    render(
      <ScopeProvider>
        <CopilotDrawer
          open
          showPageInsight={false}
          onClose={vi.fn()}
          snapshot={overviewRejectionSnapshot}
          starterQuestions={[{ label: "Review overview" }]}
        />
      </ScopeProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    expect(await screen.findByText("The overview request was rejected.")).toBeInTheDocument();
    expect(screen.getByText("The request was rejected before admission. No provider work was dispatched."))
      .toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();
    expect(investigateCanonical).toHaveBeenCalledTimes(1);
    const firstKey = investigateCanonical.mock.calls[0][0].request_key;

    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Review again" } });
    fireEvent.click(screen.getByRole("button", { name: /^Send$/ }));
    await waitFor(() => expect(investigateCanonical).toHaveBeenCalledTimes(2));
    expect(investigateCanonical.mock.calls[1][0].request_key).not.toBe(firstKey);
  });

  it("clears a fenced stale-revision key without rebasing or replacing continuity", async () => {
    investigateCanonical.mockReset();
    window.sessionStorage.clear();
    const threadId = "thr-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    investigateCanonical
      .mockImplementationOnce(async (request) => ({
        ...canonicalResult(threadId, "server:first"),
        data: {
          ...canonicalResult(threadId, "server:first").data,
          request_key: request.request_key,
          question: request.question,
        },
      }))
      .mockImplementationOnce(async (request) => {
        throw new ApiError(409, "conflict", "The retained revision changed.", {
          admission_status: "rejected_before_admission",
          request_key: request.request_key,
        });
      });
    render(
      <TestProviders>
        <CopilotDrawer
          open
          showPageInsight={false}
          onClose={vi.fn()}
          snapshot={overviewRejectionSnapshot}
          starterQuestions={[{ label: "Review overview" }]}
        />
      </TestProviders>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    await waitFor(() => expect(screen.getByLabelText("root continuity")).toHaveTextContent(threadId));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "And now?" } });
    fireEvent.click(screen.getByRole("button", { name: /^Send$/ }));
    expect(await screen.findByText("The retained revision changed.")).toBeInTheDocument();
    expect(investigateCanonical.mock.calls[1][0]).toMatchObject({
      thread_id: threadId, expected_thread_revision: 1,
    });
    expect(screen.getByLabelText("root continuity")).toHaveTextContent(threadId);
    expect(JSON.parse(window.sessionStorage.getItem(COPILOT_THREAD_STORAGE_KEY) || "{}"))
      .toEqual({ thread_id: threadId, thread_revision: 1 });
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();
    expect(investigateCanonical).toHaveBeenCalledTimes(2);
  });

  it("inspects a lost rejection without dispatching or rebasing the drawer thread", async () => {
    investigateCanonical.mockReset();
    investigatePageInsight.mockReset();
    Object.values(recoveryMocks).forEach((mock) => mock.mockReset());
    window.sessionStorage.clear();
    const threadId = "thr-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    investigateCanonical
      .mockImplementationOnce(async (request) => ({
        ...canonicalResult(threadId, "server:first"),
        data: {
          ...canonicalResult(threadId, "server:first").data,
          request_key: request.request_key,
          question: request.question,
        },
      }))
      .mockRejectedValueOnce(new Error("The rejection response was lost."));
    const drawer = (
      <CopilotDrawer
        open
        showPageInsight={false}
        onClose={vi.fn()}
        snapshot={overviewRejectionSnapshot}
        starterQuestions={[{ label: "Review overview" }]}
      />
    );
    const view = render(<TestProviders>{drawer}</TestProviders>);
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    await waitFor(() => expect(screen.getByLabelText("root continuity")).toHaveTextContent(threadId));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "And now?" } });
    fireEvent.click(screen.getByRole("button", { name: /^Send$/ }));
    expect(await screen.findByText("The rejection response was lost.")).toBeInTheDocument();
    const request = investigateCanonical.mock.calls[1][0];
    expect(request).toMatchObject({ thread_id: threadId, expected_thread_revision: 1 });
    view.rerender(
      <TestProviders>
        {drawer}
        <CopilotInsights snapshot={overviewRejectionSnapshot} />
      </TestProviders>,
    );
    expect(await screen.findByText("A drawer request is unresolved. Inspect it in the Copilot drawer."))
      .toBeInTheDocument();
    recoveryMocks.requestReceipt.mockResolvedValue({
      data: {
        request_key: request.request_key,
        status: "rejected_before_admission",
        durability: "durable",
        thread_id: "",
        thread_revision: 0,
      },
    });

    fireEvent.click(screen.getByRole("button", { name: "Inspect request outcome" }));
    expect(await screen.findByText("The server confirmed that this request was rejected before admission."))
      .toBeInTheDocument();
    expect(screen.getByText("The request was rejected before admission. No provider work was dispatched."))
      .toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();
    expect(screen.getByLabelText("root continuity")).toHaveTextContent(threadId);
    expect(JSON.parse(window.sessionStorage.getItem(COPILOT_THREAD_STORAGE_KEY) || "{}"))
      .toEqual({ thread_id: threadId, thread_revision: 1 });
    expect(recoveryMocks.requestReceipt).toHaveBeenCalledWith(request.request_key, {});
    expect(recoveryMocks.retainedThread).not.toHaveBeenCalled();
    expect(recoveryMocks.retainedThreads).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByRole("button", { name: "Refresh insights" })).toBeEnabled());
    await act(async () => { await new Promise((resolve) => window.setTimeout(resolve, 10)); });
    expect(investigateCanonical).toHaveBeenCalledTimes(2);
    expect(investigatePageInsight).not.toHaveBeenCalled();
  });

  it("does not clear a newer key when a drawer inspection completes late", async () => {
    investigateCanonical.mockReset();
    Object.values(recoveryMocks).forEach((mock) => mock.mockReset());
    window.sessionStorage.clear();
    const earlier = beginOverviewRequest({}, "drawer");
    let resolveReceipt: ((value: unknown) => void) | undefined;
    recoveryMocks.requestReceipt.mockReturnValue(new Promise((resolve) => { resolveReceipt = resolve; }));
    render(
      <ScopeProvider>
        <CopilotDrawer
          open
          showPageInsight={false}
          onClose={vi.fn()}
          snapshot={overviewRejectionSnapshot}
          starterQuestions={[{ label: "Review overview" }]}
        />
      </ScopeProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Inspect request outcome" }));
    let current: ReturnType<typeof beginOverviewRequest> | undefined;
    await act(async () => {
      expect(clearRejectedOverviewRequest(earlier, new ApiError(400, "invalid_request", "Rejected", {
        request_key: earlier.requestKey,
        admission_status: "rejected_before_admission",
      }))).toBe(true);
      current = beginOverviewRequest({}, "insight");
      resolveReceipt?.({
        data: {
          request_key: earlier.requestKey,
          status: "rejected_before_admission",
          durability: "durable",
          thread_id: "",
          thread_revision: 0,
        },
      });
      await Promise.resolve();
    });
    expect(current?.requestKey).not.toBe(earlier.requestKey);
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending"))
      .toContain(current?.requestKey);
    expect(investigateCanonical).not.toHaveBeenCalled();
  });

  it("keeps a drawer key pending when its inspection returns after session end", async () => {
    investigateCanonical.mockReset();
    Object.values(recoveryMocks).forEach((mock) => mock.mockReset());
    window.sessionStorage.clear();
    const pending = beginOverviewRequest({}, "drawer");
    let resolveReceipt: ((value: unknown) => void) | undefined;
    recoveryMocks.requestReceipt.mockReturnValue(new Promise((resolve) => { resolveReceipt = resolve; }));
    render(
      <TestProviders>
        <SessionEndControl>
          <CopilotDrawer
            open
            showPageInsight={false}
            onClose={vi.fn()}
            snapshot={overviewRejectionSnapshot}
            starterQuestions={[{ label: "Review overview" }]}
          />
        </SessionEndControl>
      </TestProviders>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Inspect request outcome" }));
    fireEvent.click(screen.getByRole("button", { name: "End session" }));
    await act(async () => {
      resolveReceipt?.({
        data: {
          request_key: pending.requestKey,
          status: "rejected_before_admission",
          durability: "durable",
          thread_id: "",
          thread_revision: 0,
        },
      });
      await Promise.resolve();
    });
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending"))
      .toContain(pending.requestKey);
    expect(screen.queryByText("The server confirmed that this request was rejected before admission."))
      .not.toBeInTheDocument();
    expect(investigateCanonical).not.toHaveBeenCalled();
  });

  it.each(["wrong key", "accepted", "missing"] as const)(
    "keeps the drawer pending when inspection returns %s",
    async (kind) => {
      investigateCanonical.mockReset();
      Object.values(recoveryMocks).forEach((mock) => mock.mockReset());
      window.sessionStorage.clear();
      investigateCanonical.mockRejectedValue(new Error("The response was lost."));
      render(
        <ScopeProvider>
          <CopilotDrawer
            open
            showPageInsight={false}
            onClose={vi.fn()}
            snapshot={overviewRejectionSnapshot}
            starterQuestions={[{ label: "Review overview" }]}
          />
        </ScopeProvider>,
      );
      fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
      await screen.findByText("The response was lost.");
      const requestKey = investigateCanonical.mock.calls[0][0].request_key;
      if (kind === "missing") {
        recoveryMocks.requestReceipt.mockRejectedValue(new ApiError(404, "not_found", "Missing"));
      } else {
        recoveryMocks.requestReceipt.mockResolvedValue({
          data: {
            request_key: kind === "wrong key"
              ? "req-0000000000000-00000000000000000000000000000000" : requestKey,
            status: kind === "accepted" ? "accepted_outcome_unconfirmed" : "rejected_before_admission",
            durability: "durable",
            thread_id: "",
            thread_revision: 0,
          },
        });
        recoveryMocks.retainedThreads.mockResolvedValue({ data: { threads: [], has_more: false } });
      }

      fireEvent.click(screen.getByRole("button", { name: "Inspect request outcome" }));
      await waitFor(() => expect(screen.getByRole("button", { name: "Inspect request outcome" }))
        .toBeEnabled());
      expect(recoveryMocks.requestReceipt).toHaveBeenCalledWith(requestKey, {});
      if (kind === "accepted") expect(recoveryMocks.retainedThreads).toHaveBeenCalledOnce();
      else expect(recoveryMocks.retainedThreads).not.toHaveBeenCalled();
      expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toContain(requestKey);
      expect(investigateCanonical).toHaveBeenCalledTimes(1);
    },
  );

  it("does not inspect a drawer request from another scope", async () => {
    investigateCanonical.mockReset();
    Object.values(recoveryMocks).forEach((mock) => mock.mockReset());
    window.sessionStorage.clear();
    const pending = beginOverviewRequest({ subscription: ["sub-a"] }, "drawer");
    render(
      <ScopeProvider>
        <CopilotDrawer
          open
          showPageInsight={false}
          onClose={vi.fn()}
          requestedScope={{ subscription: ["sub-b"] }}
          snapshot={overviewRejectionSnapshot}
          starterQuestions={[{ label: "Review overview" }]}
        />
      </ScopeProvider>,
    );
    expect(await screen.findByText("Return to the original scope to inspect the request."))
      .toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Inspect request outcome" })).not.toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toContain(pending.requestKey);
    expect(recoveryMocks.requestReceipt).not.toHaveBeenCalled();
    expect(investigateCanonical).not.toHaveBeenCalled();
  });

  it("clears a late fenced rejection without restoring a signed-out transcript", async () => {
    investigateCanonical.mockReset();
    window.sessionStorage.clear();
    let rejectRequest: ((reason: unknown) => void) | undefined;
    investigateCanonical.mockReturnValue(new Promise((_, reject) => { rejectRequest = reject; }));
    render(
      <TestProviders>
        <SessionEndControl>
          <CopilotDrawer
            open
            showPageInsight={false}
            onClose={vi.fn()}
            snapshot={overviewRejectionSnapshot}
            starterQuestions={[{ label: "Review overview" }]}
          />
        </SessionEndControl>
      </TestProviders>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    const request = investigateCanonical.mock.calls[0][0];
    fireEvent.click(screen.getByRole("button", { name: "End session" }));
    await act(async () => {
      rejectRequest?.(new ApiError(400, "invalid_request", "Old session rejection", {
        admission_status: "rejected_before_admission",
        request_key: request.request_key,
      }));
      await Promise.resolve();
    });
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();
    expect(screen.queryByText("Old session rejection")).not.toBeInTheDocument();
    expect(investigateCanonical).toHaveBeenCalledTimes(1);
  });

  it("unblocks both overview surfaces without automatically dispatching another request", async () => {
    investigateCanonical.mockReset();
    investigatePageInsight.mockReset();
    window.sessionStorage.clear();
    let rejectRequest: ((reason: unknown) => void) | undefined;
    investigateCanonical.mockReturnValue(new Promise((_, reject) => { rejectRequest = reject; }));
    const drawer = (
      <CopilotDrawer
        open
        showPageInsight={false}
        onClose={vi.fn()}
        snapshot={overviewRejectionSnapshot}
        starterQuestions={[{ label: "Review overview" }]}
      />
    );
    const view = render(<ScopeProvider>{drawer}</ScopeProvider>);
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    const request = investigateCanonical.mock.calls[0][0];
    view.rerender(
      <ScopeProvider>
        {drawer}
        <CopilotInsights snapshot={overviewRejectionSnapshot} />
      </ScopeProvider>,
    );
    expect(await screen.findByText("A drawer request is unresolved. Inspect it in the Copilot drawer."))
      .toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh insights" })).toBeDisabled();
    await act(async () => {
      rejectRequest?.(new ApiError(400, "invalid_request", "Scope mismatch", {
        admission_status: "rejected_before_admission",
        request_key: request.request_key,
      }));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByRole("button", { name: "Refresh insights" })).toBeEnabled());
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Review later" } });
    expect(screen.getByRole("button", { name: /^Send$/ })).toBeEnabled();
    expect(investigateCanonical).toHaveBeenCalledTimes(1);
    expect(investigatePageInsight).not.toHaveBeenCalled();
  });

  it.each(["wrong key", "post-admission conflict", "unauthenticated", "timeout"] as const)(
    "keeps the drawer pending for %s",
    async (kind) => {
      investigateCanonical.mockReset();
      Object.values(recoveryMocks).forEach((mock) => mock.mockReset());
      window.sessionStorage.clear();
      investigateCanonical.mockImplementation(async (request) => {
        if (kind === "timeout") throw new Error("Overview request failed.");
        if (kind === "unauthenticated") {
          throw new ApiError(401, "unauthenticated", "Overview request failed.");
        }
        throw new ApiError(409, "conflict", "Overview request failed.", kind === "wrong key"
          ? {
              admission_status: "rejected_before_admission",
              request_key: "req-0000000000000-00000000000000000000000000000000",
            }
          : { request_key: request.request_key });
      });
      recoveryMocks.requestReceipt.mockRejectedValue(new ApiError(404, "not_found", "Missing"));
      render(
        <ScopeProvider>
          <CopilotDrawer
            open
            showPageInsight={false}
            onClose={vi.fn()}
            snapshot={overviewRejectionSnapshot}
            starterQuestions={[{ label: "Review overview" }]}
          />
        </ScopeProvider>,
      );
      fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
      expect(await screen.findByText("Overview request failed.")).toBeInTheDocument();
      const requestKey = investigateCanonical.mock.calls[0][0].request_key;
      expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toContain(requestKey);
      fireEvent.click(screen.getByRole("button", { name: "Inspect request outcome" }));
      expect(await screen.findByText(/The outcome remains unconfirmed.*no replacement request was sent/i))
        .toBeInTheDocument();
      expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toContain(requestKey);
      expect(investigateCanonical).toHaveBeenCalledTimes(1);
    },
  );

  it("does not replace another surface's newer thread when an overview response arrives late", async () => {
    investigateCanonical.mockReset();
    window.sessionStorage.clear();
    let resolveRequest: ((value: unknown) => void) | undefined;
    investigateCanonical.mockReturnValue(new Promise((resolve) => { resolveRequest = resolve; }));
    const snapshot = {
      version: "2" as const,
      page_kind: "resource" as const,
      page_id: "operations-overview",
      coverage: { visible_count: 0, total_count: 0, complete: false },
      freshness: [],
      selected_entities: [],
      evidence: [],
      material_claims: [],
    };
    const otherThread = "thr-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    function OtherSurface() {
      const continuity = useThreadContinuity();
      return (
        <>
          <button type="button" onClick={() => continuity.acceptServerState({
            threadId: otherThread, threadRevision: 4,
          })}>Change active investigation</button>
          <CopilotDrawer
            open
            showPageInsight={false}
            onClose={vi.fn()}
            snapshot={snapshot}
            starterQuestions={[{ label: "Review overview" }]}
          />
        </>
      );
    }
    render(<TestProviders><OtherSurface /></TestProviders>);
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    const request = investigateCanonical.mock.calls[0][0];
    fireEvent.click(screen.getByRole("button", { name: "Change active investigation" }));
    expect(screen.getByLabelText("root continuity")).toHaveTextContent(otherThread);

    await act(async () => {
      resolveRequest?.({
        ...canonicalResult("thr-cccccccccccccccccccccccccccccccc", "server:late"),
        data: {
          ...canonicalResult("thr-cccccccccccccccccccccccccccccccc", "server:late").data,
          question: request.question,
          request_key: request.request_key,
        },
      });
      await Promise.resolve();
    });
    expect(screen.getByLabelText("root continuity")).toHaveTextContent(otherThread);
    expect(screen.getByText("The active conversation changed. Its continuity was not replaced."))
      .toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending"))
      .toContain(request.request_key);
  });

  it("does not replace another active thread while inspecting a retained overview result", async () => {
    investigateCanonical.mockReset();
    Object.values(recoveryMocks).forEach((mock) => mock.mockReset());
    window.sessionStorage.clear();
    const pending = beginOverviewRequest({}, "drawer");
    const recoveredThread = "thr-dddddddddddddddddddddddddddddddd";
    const otherThread = "thr-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee";
    let resolveReceipt: ((value: unknown) => void) | undefined;
    recoveryMocks.requestReceipt.mockReturnValue(new Promise((resolve) => { resolveReceipt = resolve; }));
    recoveryMocks.retainedThread.mockResolvedValue({
      data: {
        thread_id: recoveredThread,
        thread_revision: 1,
        continuation_scope_match: true,
        turns: [{
          ...canonicalResult(recoveredThread, "server:retained").data,
          request_key: pending.requestKey,
          question: "Review overview",
          observation_status: "historical",
        }],
      },
    });
    const snapshot = {
      version: "2" as const,
      page_kind: "resource" as const,
      page_id: "operations-overview",
      coverage: { visible_count: 0, total_count: 0, complete: false },
      freshness: [],
      selected_entities: [],
      evidence: [],
      material_claims: [],
    };
    function OtherSurface() {
      const continuity = useThreadContinuity();
      return (
        <>
          <button type="button" onClick={() => continuity.acceptServerState({
            threadId: otherThread, threadRevision: 2,
          })}>Change active investigation</button>
          <CopilotDrawer
            open
            showPageInsight={false}
            onClose={vi.fn()}
            snapshot={snapshot}
            starterQuestions={[{ label: "Review overview" }]}
          />
        </>
      );
    }
    render(<TestProviders><OtherSurface /></TestProviders>);
    fireEvent.click(await screen.findByRole("button", { name: "Inspect request outcome" }));
    expect(recoveryMocks.requestReceipt).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Change active investigation" }));
    await act(async () => {
      resolveReceipt?.({
        data: {
          request_key: pending.requestKey,
          status: "completed",
          durability: "durable",
          thread_id: recoveredThread,
          thread_revision: 1,
        },
      });
      await Promise.resolve();
    });
    expect(screen.getByLabelText("root continuity")).toHaveTextContent(otherThread);
    expect(screen.getByText("The active conversation changed. Its continuity was not replaced."))
      .toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending"))
      .toContain(pending.requestKey);
    expect(investigateCanonical).not.toHaveBeenCalled();
  });

  it("does not discard overview continuity or its key on an ambiguous thread 404", async () => {
    investigateCanonical.mockReset();
    window.sessionStorage.clear();
    const threadId = "thr-ffffffffffffffffffffffffffffffff";
    window.sessionStorage.setItem(COPILOT_THREAD_STORAGE_KEY, JSON.stringify({
      thread_id: threadId, thread_revision: 3,
    }));
    investigateCanonical.mockRejectedValue(new ApiError(
      404, "not_found", "Thread not found", { field: "thread_id" },
    ));
    render(
      <TestProviders>
        <CopilotDrawer
          open
          showPageInsight={false}
          onClose={vi.fn()}
          snapshot={{
            version: "2", page_kind: "resource", page_id: "operations-overview",
            coverage: { visible_count: 0, total_count: 0, complete: false },
            freshness: [], selected_entities: [], evidence: [], material_claims: [],
          }}
          starterQuestions={[{ label: "Review overview" }]}
        />
      </TestProviders>,
    );
    await waitFor(() => expect(screen.getByLabelText("root continuity")).toHaveTextContent(threadId));
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    expect(await screen.findByText("Thread not found")).toBeInTheDocument();
    expect(screen.getByLabelText("root continuity")).toHaveTextContent(threadId);
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).not.toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it("keeps an unresolved overview key across remount and inspects without redispatch", async () => {
    investigateCanonical.mockReset();
    Object.values(recoveryMocks).forEach((mock) => mock.mockReset());
    window.sessionStorage.clear();
    const threadId = "thr-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee";
    const overviewSnapshot = {
      version: "2" as const,
      page_kind: "resource" as const,
      page_id: "operations-overview",
      coverage: { visible_count: 0, total_count: 0, complete: false },
      freshness: [],
      selected_entities: [],
      evidence: [],
      material_claims: [],
    };
    let resolveRequest: ((value: unknown) => void) | undefined;
    investigateCanonical.mockReturnValue(new Promise((resolve) => { resolveRequest = resolve; }));
    const props = {
      open: true,
      showPageInsight: false,
      onClose: vi.fn(),
      requestedScope: { subscription: ["sub-a"] },
      snapshot: overviewSnapshot,
      starterQuestions: [{ label: "Review overview" }],
    };
    const first = render(<ScopeProvider><CopilotDrawer {...props} /></ScopeProvider>);
    fireEvent.click(screen.getByRole("button", { name: /Review overview/ }));
    const key = investigateCanonical.mock.calls[0][0].request_key;
    first.unmount();
    render(<ScopeProvider><CopilotDrawer {...props} /></ScopeProvider>);
    expect(await screen.findByRole("button", { name: "Inspect request outcome" })).toBeInTheDocument();

    const result = {
      ...canonicalResult(threadId, "server:recovered").data,
      question: "Review overview",
      request_key: key,
      observation_status: "historical",
      synthesis: {
        status: "degraded",
        claims: [{ summary: "Recovered scoped finding." }],
      },
    };
    await act(async () => {
      resolveRequest?.({ data: result, evidence: [], warnings: [] });
      await Promise.resolve();
    });
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).not.toBeNull();
    expect(investigateCanonical).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: /Review overview/ })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();

    recoveryMocks.requestReceipt.mockResolvedValue({
      data: { request_key: key, status: "completed", durability: "durable", thread_id: threadId, thread_revision: 1 },
    });
    recoveryMocks.retainedThread.mockResolvedValue({
      data: { thread_id: threadId, thread_revision: 1, continuation_scope_match: true, turns: [result] },
    });
    fireEvent.click(screen.getByRole("button", { name: "Inspect request outcome" }));
    expect(await screen.findByText("Recovered scoped finding.")).toBeInTheDocument();
    expect(screen.getByText("Recovered historical evidence; it has not been rechecked.")).toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();
    expect(investigateCanonical).toHaveBeenCalledTimes(1);
  });
});
