import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ScopeProvider, useScope } from "@/lib/scope-context";
import { buildCanonicalReply } from "@/test/assistance-fixtures";

const { ask, acceptServerState, agent } = vi.hoisted(() => ({
  ask: vi.fn(),
  acceptServerState: vi.fn(),
  agent: {
    create: vi.fn(),
    start: vi.fn(),
    continueWithPopup: vi.fn(),
    takeAnswer: vi.fn(),
    dispose: vi.fn(),
  },
}));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock("@/lib/data-agent-delegation", () => ({
  DataAgentDelegationCheck: class {
    constructor(signal: AbortSignal, query: unknown) { agent.create(signal, query); }
    start = agent.start;
    continueWithPopup = agent.continueWithPopup;
    takeAnswer = agent.takeAnswer;
    dispose = agent.dispose;
  },
}));
vi.mock("@/lib/copilot/thread-context", () => ({
  useOptionalThreadContinuity: () => ({ acceptServerState }),
}));
vi.mock("@/lib/services", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/services")>(),
  askCanonicalInvestigation: ask,
}));
import CopilotPage from "./page";

const envelope = () => ({ data: buildCanonicalReply(), scope: {}, evidence: [], knowledge_version: "layout" });
const renderPage = (initialScope = {}) => render(<ScopeProvider initialScope={initialScope}><CopilotPage /></ScopeProvider>);

function ScopeChange() {
  const { setScope } = useScope();
  return <button type="button" onClick={() => setScope({ environment: ["prod"] })}>Change scope</button>;
}

describe("Operations Copilot presentation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    ask.mockResolvedValue(envelope());
    agent.start.mockReset().mockResolvedValue("passed");
    agent.continueWithPopup.mockReset().mockResolvedValue("passed");
    agent.takeAnswer.mockReset().mockReturnValue({
      text: "7534 entities",
      warnings: ["Fabric Data Agent output is not verified Copilot evidence."],
    });
  });

  it("keeps canonical continuity, uncertainty and citations outside supporting output", async () => {
    renderPage();
    expect(screen.getByRole("form", { name: "Ask Operations Copilot" })).toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "Operational question" }), { target: { value: "Review Payments" } });
    fireEvent.click(screen.getByRole("button", { name: /^Ask Copilot$/ }));
    expect(await screen.findByLabelText("Copilot degradation")).toHaveTextContent("Specialist evidence is shown; narration is unavailable.");
    expect(screen.getByLabelText("Copilot uncertainty")).toHaveTextContent("coverage is incomplete");
    expect(screen.getByLabelText("Copilot citations")).toHaveTextContent("Azure Resource Graph");
    expect(screen.getByText("Inventory evidence is stale; validate current state.")).toBeVisible();
    expect(screen.getByText("The vulnerability provider is unavailable; absence of exposure is not established.")).toBeVisible();
    expect(screen.getByText("Inspect tool output").closest("details")).not.toHaveAttribute("open");
    expect(ask).toHaveBeenCalledWith("Review Payments", {}, { sessionId: "aiops-root-copilot" });
    expect(acceptServerState).toHaveBeenCalledWith({ threadId: buildCanonicalReply().thread_id, threadRevision: 2 });
  });

  it("blocks duplicate submission while preserving Shift+Enter and visible failures", async () => {
    let rejectRequest!: (reason: Error) => void;
    ask.mockImplementation(() => new Promise((_, reject) => { rejectRequest = reject; }));
    renderPage();
    const input = screen.getByRole("textbox", { name: "Operational question" });
    fireEvent.change(input, { target: { value: "Review Payments" } });
    fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
    expect(ask).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByRole("button", { name: /^Ask Copilot$/ })).toBeDisabled();
    fireEvent.change(input, { target: { value: "Next question" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(ask).toHaveBeenCalledTimes(1);
    await act(async () => rejectRequest(new Error("Canonical source is unavailable.")));
    expect(await screen.findByRole("alert")).toHaveTextContent("Canonical source is unavailable.");
    await waitFor(() => expect(screen.getByRole("button", { name: /^Ask Copilot$/ })).toBeEnabled());
    expect(input).toHaveValue("Next question");
  });

  it("queries Fabric explicitly and separates its output from Copilot evidence", async () => {
    const scope = {};
    renderPage(scope);
    fireEvent.click(screen.getByRole("button", { name: "Fabric Data Agent" }));
    expect(screen.getByText(/Only an unrestricted application scope is supported/)).toBeVisible();
    expect(screen.getByRole("form", { name: "Ask Fabric Data Agent" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Operational question" })).toHaveAttribute("placeholder", "Ask about your Fabric data");
    expect(screen.queryByText("Does not invent answers or execute remediation.")).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "Operational question" }), {
      target: { value: "How many entities?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
    expect(await screen.findByText("7534 entities")).toBeVisible();
    expect(agent.create).toHaveBeenCalledWith(
      expect.any(AbortSignal),
      { question: "How many entities?", scope },
    );
    expect(ask).not.toHaveBeenCalled();
    expect(acceptServerState).not.toHaveBeenCalled();
    expect(screen.getByText("Fabric Data Agent output is not verified Copilot evidence.")).toBeVisible();
    expect(screen.queryByText("No matching operational context was found in this scope.")).not.toBeInTheDocument();
    expect(agent.dispose).toHaveBeenCalledOnce();
  });

  it("does not discard a selected restricted scope when Fabric denies the request", async () => {
    const scope = { environment: ["prod"] };
    agent.start.mockResolvedValueOnce("denied");
    renderPage(scope);
    fireEvent.click(screen.getByRole("button", { name: "Fabric Data Agent" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Operational question" }), {
      target: { value: "How many?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("access was denied");
    expect(agent.create).toHaveBeenCalledWith(
      expect.any(AbortSignal),
      { question: "How many?", scope },
    );
    expect(ask).not.toHaveBeenCalled();
  });

  it("requires a user gesture for sign-in and prevents duplicate requests while waiting", async () => {
    agent.start.mockResolvedValueOnce("interaction");
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Fabric Data Agent" }));
    const input = screen.getByRole("textbox", { name: "Operational question" });
    fireEvent.change(input, { target: { value: "How many?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeVisible();
    expect(agent.continueWithPopup).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "Another question" } });
    expect(screen.getByRole("button", { name: "Ask Data Agent" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Operations Copilot" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    expect(agent.continueWithPopup).toHaveBeenCalledOnce();
    expect(await screen.findByText("7534 entities")).toBeVisible();
    expect(agent.start).toHaveBeenCalledOnce();
    expect(input).toHaveValue("Another question");
  });

  it("cancels an in-flight Fabric request and ignores its late result", async () => {
    let finish!: (status: string) => void;
    agent.start.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Fabric Data Agent" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Operational question" }), {
      target: { value: "How many?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
    expect(screen.getByRole("status")).toHaveTextContent("Querying Fabric Data Agent");
    const signal = agent.create.mock.calls[0][0] as AbortSignal;
    fireEvent.click(screen.getByRole("button", { name: "Cancel request" }));
    expect(signal.aborted).toBe(true);
    expect(screen.getByRole("alert")).toHaveTextContent("Fabric Data Agent request cancelled.");
    await act(async () => finish("passed"));
    expect(screen.queryByText("7534 entities")).not.toBeInTheDocument();
    expect(agent.takeAnswer).not.toHaveBeenCalled();
  });

  it.each([
    ["denied", "access was denied"],
    ["unavailable", "is unavailable"],
  ])("shows a clear Fabric %s failure", async (status, message) => {
    agent.start.mockResolvedValueOnce(status);
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Fabric Data Agent" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Operational question" }), {
      target: { value: "How many?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(ask).not.toHaveBeenCalled();
  });

  it("aborts a pending Fabric request when the page unmounts", () => {
    agent.start.mockImplementationOnce(() => new Promise(() => {}));
    const { unmount } = renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Fabric Data Agent" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Operational question" }), {
      target: { value: "How many?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
    const signal = agent.create.mock.calls[0][0] as AbortSignal;
    unmount();
    expect(signal.aborted).toBe(true);
    expect(agent.dispose).toHaveBeenCalledOnce();
  });

  it("cancels a Fabric request and ignores its result when the scope changes", async () => {
    let finish!: (status: string) => void;
    agent.start.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    render(<ScopeProvider><ScopeChange /><CopilotPage /></ScopeProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Fabric Data Agent" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Operational question" }), {
      target: { value: "How many?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
    const signal = agent.create.mock.calls[0][0] as AbortSignal;
    fireEvent.click(screen.getByRole("button", { name: "Change scope" }));
    expect(signal.aborted).toBe(true);
    expect(screen.getByRole("status")).toHaveTextContent("scope changed");
    await act(async () => finish("passed"));
    expect(screen.queryByText("7534 entities")).not.toBeInTheDocument();
    expect(agent.takeAnswer).not.toHaveBeenCalled();
  });

  it("does not display a previous Fabric answer after the scope changes", async () => {
    render(<ScopeProvider><ScopeChange /><CopilotPage /></ScopeProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Fabric Data Agent" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Operational question" }), {
      target: { value: "How many?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
    expect(await screen.findByText("7534 entities")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Change scope" }));
    expect(screen.queryByText("7534 entities")).not.toBeInTheDocument();
  });
});
