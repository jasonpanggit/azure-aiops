import { StrictMode } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CopilotEvidenceSnapshotV2 } from "@/lib/copilot/page-adapters";
import type { CopilotPageSnapshot } from "@/lib/types";
import { ApiError } from "@/lib/types";
import { ThreadContinuityProvider, useThreadContinuity } from "@/lib/copilot/thread-context";
import {
  beginOverviewRequest,
  clearRejectedOverviewRequest,
} from "@/lib/copilot/overview-recovery";
import { ScopeProvider } from "@/lib/scope-context";
import { CopilotDrawer } from "./CopilotDrawer";
import { CopilotInsights } from "./CopilotInsights";

const { investigatePageInsight, investigateContext } = vi.hoisted(() => ({
  investigatePageInsight: vi.fn(),
  investigateContext: vi.fn(),
}));
const recoveryMocks = vi.hoisted(() => ({
  requestReceipt: vi.fn(),
  retainedThread: vi.fn(),
  retainedThreads: vi.fn(),
}));

vi.mock("@/lib/services", async () => {
  const actual = await vi.importActual<typeof import("@/lib/services")>(
    "@/lib/services",
  );
  return {
    ...actual,
    copilotApi: { ...actual.copilotApi, investigateContext, ...recoveryMocks },
    investigatePageInsight,
  };
});

const legacySnapshot: CopilotPageSnapshot = {
  version: "1",
  page_kind: "governance",
  page_id: "governance",
  selected_resources: [],
  filters: {},
  freshness: [],
  scope: { declared: {}, authorized: true },
  evidence: [{
    evidence_id: "governance:visible:0",
    section: "governance",
    status: "ok",
    data: { policy_count: 3 },
  }],
  question: "default",
  rechecks: [],
};

const canonicalSnapshot: CopilotEvidenceSnapshotV2 = {
  version: "2",
  page_kind: "inventory",
  page_id: "inventory",
  coverage: { visible_count: 1, total_count: 1, complete: true },
  freshness: [],
  evidence: [{
    evidence_id: "inventory:visible:0",
    source: "inventory/resources",
    status: "ok",
    observed_at: "2026-10-02T00:00:00Z",
    resource_id: "",
    source_key: "inventory",
    entity: {
      type: "domain",
      namespace: "inventory",
      kind: "resource",
      source_key: "inventory",
    },
    claim_type: "inventory_count",
    citations: [],
    selected: false,
    direct: false,
    actionable: false,
    severity: "unknown",
    quality: "high",
    data: { count: 1 },
  }],
  material_claims: [],
  selected_entities: [],
};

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

function overviewResult(requestKey: string, question: string) {
  return {
    contract_version: "1",
    status: "partial",
    policy_status: "accepted",
    fallback_reason: "",
    selected_specialists: [],
    selected_tools: [],
    tool_results: [],
    uncertainty: ["One source is unavailable.", "Another source is stale."],
    coverage: overviewSnapshot.coverage,
    citations: [],
    thread_id: "thr-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    thread_revision: 1,
    request_key: requestKey,
    question,
    mutation_authorized: false,
    synthesis: {
      status: "synthesized",
      claims: [{ summary: "Current scoped signal looks stable." }],
    },
  };
}

function EndSession() {
  const continuity = useThreadContinuity();
  return <button type="button" onClick={() => continuity.resetContinuity("session_end")}>End session</button>;
}

describe("CopilotInsights", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage.clear();
  });

  it("uses shared neutral refresh and AI follow-up actions without changing their behavior", async () => {
    const onOpenCopilot = vi.fn();
    render(
      <CopilotInsights
        snapshot={{ ...legacySnapshot, evidence: [] }}
        onOpenCopilot={onOpenCopilot}
      />,
    );

    expect(screen.getByRole("button", { name: "Refresh insights" }))
      .toHaveClass("button", "button-secondary");
    const followUp = screen.getByRole("button", { name: "Ask a follow-up" });
    expect(followUp).toHaveClass("button", "button-ai");
    fireEvent.click(followUp);
    expect(onOpenCopilot).toHaveBeenCalledOnce();
    await screen.findByText("No page evidence is available for a grounded insight yet.");
  });

  it("renders grounded narration for a legacy contextual snapshot", async () => {
    investigateContext.mockResolvedValue({
      data: {
        findings: [],
        tool_calls: [],
        synthesis_mode: "foundry",
        synthesis_agent: "Inventory agent",
        synthesis: {
          mode: "foundry",
          narration: "Inventory coverage is current and complete.",
        },
        warnings: [],
      },
      evidence: [],
      warnings: [],
    });

    render(
      <CopilotInsights
        snapshot={legacySnapshot}
        contextLabel="Inventory"
      />,
    );

    expect(
      await screen.findByText("Inventory coverage is current and complete."),
    ).toBeInTheDocument();
    expect(screen.getByText("Grounded LLM insight")).toBeInTheDocument();
    expect(investigateContext).toHaveBeenCalledWith(
      expect.objectContaining({
        question: expect.stringContaining("Inventory"),
      }),
    );
  });

  it.each([
    ["verified provider", {
      mode: "foundry",
      coordinator: { name: "executive", version: "2", model: "model" },
    }, "Grounded LLM insight", "accepted"],
    ["missing provider", {}, "Grounded insight", "accepted"],
    ["incomplete provider", {
      mode: "foundry",
      coordinator: { name: "executive", version: "", model: "model" },
    }, "Grounded insight", "accepted"],
    ["verified provider after planner fallback", {
      mode: "foundry",
      coordinator: { name: "executive", version: "2", model: "model" },
    }, "Grounded LLM insight", "fallback"],
    ["unattributed synthesis after planner fallback", {}, "Grounded insight", "fallback"],
  ])("renders canonical synthesis with %s and refreshes on demand", async (
    _case,
    provenance,
    label,
    policyStatus,
  ) => {
    investigatePageInsight.mockResolvedValue({
      data: {
        contract_version: "1",
        status: "ok",
        policy_status: policyStatus,
        fallback_reason: policyStatus === "fallback" ? "planner_unavailable" : "",
        selected_specialists: ["inventory_data_health"],
        selected_tools: ["inventory_resources"],
        tool_results: [],
        uncertainty: [],
        coverage: canonicalSnapshot.coverage,
        citations: [],
        thread_id: "thr-00000000000000000000000000000000",
        thread_revision: 1,
        mutation_authorized: false,
        synthesis: {
          status: "synthesized",
          reason: "operations_copilot_coordinator",
          domain_count: 1,
          warning: "",
          ...provenance,
          claims: [{
            finding_id: "inventory-1",
            summary: "One inventory source requires attention.",
            evidence_refs: ["tool:finops:0"],
            confidence: "high",
            freshness: "fresh",
            uncertainty: [],
          }],
        },
      },
      evidence: [],
      warnings: [],
    });

    render(
      <CopilotInsights
        snapshot={canonicalSnapshot}
        requestedScope={{ subscription: ["sub-a"] }}
        contextLabel="Inventory"
      />,
    );

    expect(
      await screen.findByText(
        "One inventory source requires attention.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(label)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Refresh insights" }));
    await waitFor(() => expect(investigatePageInsight).toHaveBeenCalledTimes(2));
  });

  it("labels deterministic findings as evidence-only fallback", async () => {
    investigateContext.mockResolvedValue({
      data: {
        findings: [{ summary: "Two inventory sources are stale." }],
        tool_calls: [],
        synthesis_mode: "deterministic",
        synthesis_agent: "",
        synthesis: null,
        warnings: ["Foundry narration unavailable"],
      },
      evidence: [],
      warnings: [],
    });

    render(<CopilotInsights snapshot={legacySnapshot} />);

    expect(
      await screen.findByText("Two inventory sources are stale."),
    ).toBeInTheDocument();
    expect(screen.getByText("Evidence-only fallback")).toBeInTheDocument();
  });

  it("preserves canonical tool evidence when synthesis is degraded", async () => {
    investigatePageInsight.mockResolvedValue({
      data: {
        contract_version: "1",
        status: "partial",
        policy_status: "accepted",
        fallback_reason: "",
        selected_specialists: ["inventory_data_health"],
        selected_tools: ["inventory_resources"],
        tool_results: [{
          call_id: "call-1",
          specialist_id: "inventory_data_health",
          tool: "inventory_resources",
          status: "ok",
          data: { total_count: 42 },
          evidence: [],
          warning: "",
        }],
        uncertainty: ["Executive synthesis was unavailable."],
        coverage: canonicalSnapshot.coverage,
        citations: [],
        thread_id: "thr-00000000000000000000000000000000",
        thread_revision: 1,
        mutation_authorized: false,
        synthesis: {
          status: "degraded",
          reason: "narrator_unavailable",
          domain_count: 1,
          warning: "Direct specialist evidence is shown.",
          claims: [],
        },
      },
      evidence: [],
      warnings: [],
    });

    render(<CopilotInsights snapshot={canonicalSnapshot} />);

    expect(
      await screen.findByText(
        "Inventory Resources returned 42 governed records.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Evidence-only fallback")).toBeInTheDocument();
  });

  it("waits for overview readiness and dispatches once in strict mode with a stored key", async () => {
    investigatePageInsight.mockImplementation(async (request) => {
      expect(window.sessionStorage.getItem("aiops.copilot.overview.pending"))
        .toContain(request.request_key);
      return { data: overviewResult(request.request_key, request.question) };
    });
    const view = render(
      <StrictMode><CopilotInsights ready={false} snapshot={overviewSnapshot} /></StrictMode>,
    );
    expect(screen.getByText("Waiting for overview sources…")).toBeInTheDocument();
    expect(investigatePageInsight).not.toHaveBeenCalled();
    view.rerender(<StrictMode><CopilotInsights ready snapshot={overviewSnapshot} /></StrictMode>);

    expect(await screen.findByText("Current scoped signal looks stable.")).toBeInTheDocument();
    expect(screen.getByText(/One source is unavailable.*Another source is stale/)).toBeInTheDocument();
    expect(investigatePageInsight).toHaveBeenCalledTimes(1);
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();
  });

  it.each([
    [400, "invalid_request"],
    [409, "conflict"],
  ] as const)("unblocks insights after a key-bound pre-admission %i", async (status, code) => {
    investigatePageInsight
      .mockImplementationOnce(async (request) => {
        throw new ApiError(status, code, "The overview insight was rejected.", {
          admission_status: "rejected_before_admission",
          request_key: request.request_key,
        });
      })
      .mockImplementationOnce(async (request) => ({
        data: overviewResult(request.request_key, request.question),
      }));
    render(<CopilotInsights snapshot={overviewSnapshot} />);
    expect(await screen.findByText("The overview insight was rejected.")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Refresh insights" })).toBeEnabled());
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();
    expect(investigatePageInsight).toHaveBeenCalledTimes(1);
    const firstKey = investigatePageInsight.mock.calls[0][0].request_key;

    fireEvent.click(screen.getByRole("button", { name: "Refresh insights" }));
    expect(await screen.findByText("Current scoped signal looks stable.")).toBeInTheDocument();
    expect(investigatePageInsight).toHaveBeenCalledTimes(2);
    expect(investigatePageInsight.mock.calls[1][0].request_key).not.toBe(firstKey);
  });

  it.each(["wrong key", "post-admission conflict", "unauthenticated", "timeout"] as const)(
    "keeps insights pending for %s",
    async (kind) => {
      investigatePageInsight.mockImplementationOnce(async (request) => {
        if (kind === "timeout") throw new Error("Overview insight failed.");
        if (kind === "unauthenticated") {
          throw new ApiError(401, "unauthenticated", "Overview insight failed.");
        }
        throw new ApiError(409, "conflict", "Overview insight failed.", kind === "wrong key"
          ? {
              admission_status: "rejected_before_admission",
              request_key: "req-0000000000000-00000000000000000000000000000000",
            }
          : { request_key: request.request_key });
      });
      render(<CopilotInsights snapshot={overviewSnapshot} />);
      await waitFor(() => expect(screen.getByText(/previous insight outcome is unconfirmed/i))
        .toBeInTheDocument());
      const requestKey = investigatePageInsight.mock.calls[0][0].request_key;
      expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toContain(requestKey);
      expect(screen.getByRole("button", { name: "Refresh insights" })).toBeDisabled();
      expect(investigatePageInsight).toHaveBeenCalledTimes(1);
    },
  );

  it("unblocks the drawer when an insight receives its exact fenced rejection", async () => {
    let rejectRequest: ((reason: unknown) => void) | undefined;
    investigatePageInsight.mockReturnValue(new Promise((_, reject) => { rejectRequest = reject; }));
    render(
      <ScopeProvider>
        <CopilotInsights snapshot={overviewSnapshot} />
        <CopilotDrawer
          open
          showPageInsight={false}
          onClose={vi.fn()}
          snapshot={overviewSnapshot}
          starterQuestions={[{ label: "Review overview" }]}
        />
      </ScopeProvider>,
    );
    await waitFor(() => expect(investigatePageInsight).toHaveBeenCalledOnce());
    const request = investigatePageInsight.mock.calls[0][0];
    expect(await screen.findByText(/overview insight request is unresolved/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Review overview/ })).toBeDisabled();
    await act(async () => {
      rejectRequest?.(new ApiError(400, "invalid_request", "Scope mismatch", {
        admission_status: "rejected_before_admission",
        request_key: request.request_key,
      }));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByRole("button", { name: /Review overview/ })).toBeEnabled());
    expect(screen.getByRole("button", { name: "Refresh insights" })).toBeEnabled();
    expect(investigatePageInsight).toHaveBeenCalledTimes(1);
  });

  it("restores a historical insight after a lost response without dispatching again", async () => {
    investigatePageInsight.mockRejectedValue(new Error("Connection lost"));
    const props = { snapshot: overviewSnapshot, requestedScope: { subscription: ["sub-a"] } };
    const view = render(<CopilotInsights {...props} />);
    await waitFor(() => expect(
      screen.getByRole("button", { name: "Inspect request outcome" }),
    ).toBeEnabled());
    const request = investigatePageInsight.mock.calls[0][0];
    view.unmount();
    render(<CopilotInsights {...props} />);
    expect(await screen.findByText(/previous insight outcome is unconfirmed/i)).toBeInTheDocument();
    expect(investigatePageInsight).toHaveBeenCalledTimes(1);

    const result = {
      ...overviewResult(request.request_key, request.question),
      policy_status: "fallback",
      observation_status: "historical",
      synthesis: {
        status: "degraded",
        claims: [{ summary: "Recovered evidence-only finding." }],
      },
    };
    recoveryMocks.requestReceipt.mockResolvedValue({
      data: {
        request_key: request.request_key, status: "completed", durability: "durable",
        thread_id: result.thread_id, thread_revision: 1,
      },
    });
    recoveryMocks.retainedThread.mockResolvedValue({
      data: {
        thread_id: result.thread_id, thread_revision: 1,
        continuation_scope_match: true, turns: [result],
      },
    });
    fireEvent.click(screen.getByRole("button", { name: "Inspect request outcome" }));
    expect(await screen.findByText("Recovered evidence-only finding.")).toBeInTheDocument();
    expect(screen.getByText(/Recovered historical evidence; it has not been rechecked.*One source is unavailable/))
      .toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();
    expect(investigatePageInsight).toHaveBeenCalledTimes(1);
  });

  it("inspects a lost insight rejection without dispatching another request", async () => {
    investigatePageInsight.mockRejectedValueOnce(new Error("The rejection response was lost."));
    const insight = <CopilotInsights snapshot={overviewSnapshot} requestedScope={{ subscription: ["sub-a"] }} />;
    const view = render(<ScopeProvider>{insight}</ScopeProvider>);
    expect(await screen.findByRole("button", { name: "Inspect request outcome" })).toBeEnabled();
    const request = investigatePageInsight.mock.calls[0][0];
    view.rerender(
      <ScopeProvider>
        {insight}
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
    expect(await screen.findByText(/overview insight request is unresolved/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Review overview/ })).toBeDisabled();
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
    expect(await screen.findByText("The request was rejected before admission. No provider work was dispatched."))
      .toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBeNull();
    expect(screen.getByRole("button", { name: "Refresh insights" })).toBeEnabled();
    expect(recoveryMocks.requestReceipt).toHaveBeenCalledWith(request.request_key, { subscription: ["sub-a"] });
    expect(recoveryMocks.retainedThread).not.toHaveBeenCalled();
    expect(recoveryMocks.retainedThreads).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByRole("button", { name: /Review overview/ })).toBeEnabled());
    await act(async () => { await new Promise((resolve) => window.setTimeout(resolve, 10)); });
    expect(investigatePageInsight).toHaveBeenCalledTimes(1);
  });

  it("does not clear a newer key when an insight inspection completes late", async () => {
    const earlier = beginOverviewRequest({}, "insight");
    let resolveReceipt: ((value: unknown) => void) | undefined;
    recoveryMocks.requestReceipt.mockReturnValue(new Promise((resolve) => { resolveReceipt = resolve; }));
    render(<CopilotInsights snapshot={overviewSnapshot} />);
    fireEvent.click(await screen.findByRole("button", { name: "Inspect request outcome" }));
    let current: ReturnType<typeof beginOverviewRequest> | undefined;
    await act(async () => {
      expect(clearRejectedOverviewRequest(earlier, new ApiError(400, "invalid_request", "Rejected", {
        request_key: earlier.requestKey,
        admission_status: "rejected_before_admission",
      }))).toBe(true);
      current = beginOverviewRequest({}, "drawer");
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
    expect(investigatePageInsight).not.toHaveBeenCalled();
  });

  it("keeps an insight key pending when its inspection returns after session end", async () => {
    const pending = beginOverviewRequest({}, "insight");
    let resolveReceipt: ((value: unknown) => void) | undefined;
    recoveryMocks.requestReceipt.mockReturnValue(new Promise((resolve) => { resolveReceipt = resolve; }));
    render(
      <ScopeProvider><ThreadContinuityProvider>
        <EndSession />
        <CopilotInsights snapshot={overviewSnapshot} />
      </ThreadContinuityProvider></ScopeProvider>,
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
    expect(screen.queryByText("The request was rejected before admission. No provider work was dispatched."))
      .not.toBeInTheDocument();
    expect(screen.getAllByText("The session changed. Refresh insights after signing in.").length)
      .toBeGreaterThan(0);
    expect(investigatePageInsight).not.toHaveBeenCalled();
  });

  it.each(["wrong key", "accepted", "missing"] as const)(
    "keeps insights pending when inspection returns %s",
    async (kind) => {
      investigatePageInsight.mockRejectedValueOnce(new Error("The response was lost."));
      render(<CopilotInsights snapshot={overviewSnapshot} />);
      expect(await screen.findByRole("button", { name: "Inspect request outcome" })).toBeEnabled();
      const requestKey = investigatePageInsight.mock.calls[0][0].request_key;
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
      expect(screen.getByRole("button", { name: "Refresh insights" })).toBeDisabled();
      expect(investigatePageInsight).toHaveBeenCalledTimes(1);
    },
  );

  it("does not inspect an insight request from another scope", async () => {
    const pending = beginOverviewRequest({ subscription: ["sub-a"] }, "insight");
    render(<CopilotInsights snapshot={overviewSnapshot} requestedScope={{ subscription: ["sub-b"] }} />);
    expect(await screen.findByText("Return to the original scope to inspect the request."))
      .toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Inspect request outcome" })).not.toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toContain(pending.requestKey);
    expect(recoveryMocks.requestReceipt).not.toHaveBeenCalled();
    expect(investigatePageInsight).not.toHaveBeenCalled();
  });

  it("redacts a completed overview insight on session end without dispatching another", async () => {
    investigatePageInsight.mockImplementation(async (request) => ({
      data: overviewResult(request.request_key, request.question),
    }));
    render(
      <ScopeProvider><ThreadContinuityProvider>
        <EndSession />
        <CopilotInsights snapshot={overviewSnapshot} />
      </ThreadContinuityProvider></ScopeProvider>,
    );
    expect(await screen.findByText("Current scoped signal looks stable.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "End session" }));
    expect(screen.queryByText("Current scoped signal looks stable.")).not.toBeInTheDocument();
    expect(screen.getByText("The session changed. Refresh insights after signing in.")).toBeInTheDocument();
    expect(investigatePageInsight).toHaveBeenCalledTimes(1);
  });

  it("keeps a late overview response unresolved after the session ends", async () => {
    let resolveRequest: ((value: unknown) => void) | undefined;
    investigatePageInsight.mockReturnValue(new Promise((resolve) => { resolveRequest = resolve; }));
    render(
      <ScopeProvider><ThreadContinuityProvider>
        <EndSession />
        <CopilotInsights snapshot={overviewSnapshot} />
      </ThreadContinuityProvider></ScopeProvider>,
    );
    await waitFor(() => expect(investigatePageInsight).toHaveBeenCalledOnce());
    const request = investigatePageInsight.mock.calls[0][0];
    fireEvent.click(screen.getByRole("button", { name: "End session" }));
    await act(async () => {
      resolveRequest?.({ data: overviewResult(request.request_key, request.question) });
      await Promise.resolve();
    });
    expect(screen.queryByText("Current scoped signal looks stable.")).not.toBeInTheDocument();
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending"))
      .toContain(request.request_key);
    expect(investigatePageInsight).toHaveBeenCalledTimes(1);
  });

  it("clears a late fenced rejection without restoring a signed-out insight", async () => {
    let rejectRequest: ((reason: unknown) => void) | undefined;
    investigatePageInsight.mockReturnValue(new Promise((_, reject) => { rejectRequest = reject; }));
    render(
      <ScopeProvider><ThreadContinuityProvider>
        <EndSession />
        <CopilotInsights snapshot={overviewSnapshot} />
      </ThreadContinuityProvider></ScopeProvider>,
    );
    await waitFor(() => expect(investigatePageInsight).toHaveBeenCalledOnce());
    const request = investigatePageInsight.mock.calls[0][0];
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
    expect(screen.getByText("The session changed. Refresh insights after signing in.")).toBeInTheDocument();
    expect(investigatePageInsight).toHaveBeenCalledTimes(1);
  });
});
