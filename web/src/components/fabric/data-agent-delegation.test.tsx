import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => {
  const tenant = "22222222-2222-2222-2222-222222222222";
  const client = "33333333-3333-3333-3333-333333333333";
  const primaryScope = "api://44444444-4444-4444-4444-444444444444/access_as_user";
  const dedicatedScope = "api://55555555-5555-5555-5555-555555555555/delegate";
  const account = {
    homeAccountId: "home-account",
    localAccountId: "local-account",
    environment: "login.microsoftonline.com",
    tenantId: tenant,
    username: "test@example.test",
  };
  class InteractionRequired extends Error {}
  return {
    tenant,
    client,
    primaryScope,
    dedicatedScope,
    account,
    InteractionRequired,
    active: vi.fn(),
    construct: vi.fn(),
    init: vi.fn(),
    silent: vi.fn(),
    popup: vi.fn(),
    logout: vi.fn(),
    genericToken: vi.fn(),
    genericLogout: vi.fn(),
    resolveBase: vi.fn(),
    fetch: vi.fn(),
  };
});

vi.mock("@azure/msal-browser", () => ({
  InteractionRequiredAuthError: mocks.InteractionRequired,
  LogLevel: { Error: 0 },
  PublicClientApplication: class {
    constructor(configuration: unknown) { mocks.construct(configuration); }
    initialize = mocks.init;
    acquireTokenSilent = mocks.silent;
    acquireTokenPopup = mocks.popup;
    logoutRedirect = mocks.logout;
  },
}));
vi.mock("@/lib/auth", () => ({
  apiLoginRequest: { scopes: [mocks.primaryScope] },
  isMsalConfigured: true,
  getActiveAccount: mocks.active,
  msalConfig: {
    auth: { clientId: mocks.client, authority: `https://login.microsoftonline.com/${mocks.tenant}` },
    cache: { cacheLocation: "sessionStorage" },
    system: { loggerOptions: { loggerCallback: vi.fn() } },
  },
  getAccessToken: mocks.genericToken,
  forceReauthentication: mocks.genericLogout,
}));
vi.mock("@/lib/api-client", () => ({ resolveApiBaseUrl: mocks.resolveBase }));

import { DataAgentDelegationCheck } from "@/lib/data-agent-delegation";
import { ScopeProvider } from "@/lib/scope-context";
import { DataAgentDelegationDiagnostic } from "./data-agent-delegation";

const endpoint = "https://api.example.test/api/v1/fabric-data-agent/delegation-check";
const primaryToken = "primary-test-token";
const dedicatedToken = "dedicated-test-token";
const freshToken = "fresh-dedicated-test-token";
const challengeClaims = '{"access_token":{"polids":{"essential":true,"values":["policy-private-marker"]}}}';

function challenge(claims = challengeClaims) {
  const encoded = Buffer.from(claims, "utf8").toString("base64");
  return `Bearer realm="${mocks.tenant}", authorization_uri="https://login.microsoftonline.com/${mocks.tenant}/oauth2/v2.0/authorize", error="insufficient_claims", claims="${encoded}"`;
}

function response(status: number, header?: string, url = endpoint, redirected = false) {
  const result = new Response(null, { status, headers: header ? { "WWW-Authenticate": header } : undefined });
  Object.defineProperty(result, "url", { value: url });
  Object.defineProperty(result, "redirected", { value: redirected });
  return result;
}

function token(accessToken: string, account = mocks.account) {
  return { accessToken, account };
}

function interactionWithClaims(claims: string) {
  return Object.assign(new mocks.InteractionRequired("private provider error"), { claims });
}

function renderDiagnostic() {
  return render(<DataAgentDelegationDiagnostic />);
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubEnv("NEXT_PUBLIC_ENTRA_CLIENT_ID", mocks.client);
  vi.stubEnv("NEXT_PUBLIC_ENTRA_TENANT_ID", mocks.tenant);
  vi.stubEnv("NEXT_PUBLIC_ENTRA_API_SCOPE", mocks.primaryScope);
  vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE", mocks.dedicatedScope);
  vi.stubGlobal("fetch", mocks.fetch);
  mocks.active.mockReturnValue(mocks.account);
  mocks.init.mockResolvedValue(undefined);
  mocks.resolveBase.mockResolvedValue("https://api.example.test");
  mocks.silent.mockImplementation(async (request: { scopes: string[] }) => (
    token(request.scopes[0] === mocks.primaryScope ? primaryToken : dedicatedToken)
  ));
  mocks.popup.mockResolvedValue(token(dedicatedToken));
  mocks.fetch.mockResolvedValue(response(204));
  window.sessionStorage.clear();
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  expect(mocks.genericToken).not.toHaveBeenCalled();
  expect(mocks.genericLogout).not.toHaveBeenCalled();
  expect(mocks.logout).not.toHaveBeenCalled();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Data Agent delegation diagnostic", () => {
  it("is hidden and does no diagnostic work when the optional scope is absent", () => {
    vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE", "");
    renderDiagnostic();
    expect(screen.queryByText("Data Agent delegation diagnostic")).not.toBeInTheDocument();
    expect(mocks.resolveBase).not.toHaveBeenCalled();
    expect(mocks.construct).not.toHaveBeenCalled();
    expect(mocks.silent).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("sends two separately acquired assertions only after the user starts the check", async () => {
    renderDiagnostic();
    expect(mocks.fetch).not.toHaveBeenCalled();
    expect(mocks.silent).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    expect(screen.getByText(/does not establish Data Agent access, queryability, source isolation, or enrichment/)).toBeInTheDocument();
    expect(mocks.silent).toHaveBeenCalledTimes(2);
    const primary = mocks.silent.mock.calls[0][0];
    const dedicated = mocks.silent.mock.calls[1][0];
    expect(primary).toEqual({ scopes: [mocks.primaryScope], account: mocks.account });
    expect(dedicated.scopes).toEqual([mocks.dedicatedScope]);
    expect(dedicated.account).toEqual(mocks.account);
    expect(JSON.parse(dedicated.claims)).toEqual({ access_token: { xms_cc: { values: ["cp1"] } } });
    expect(primary).not.toHaveProperty("claims");
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
    const [url, options] = mocks.fetch.mock.calls[0];
    expect(url).toBe(endpoint);
    expect(options).toMatchObject({
      method: "POST",
      headers: {
        Authorization: `Bearer ${primaryToken}`,
        "X-AIops-Data-Agent-Authorization": `Bearer ${dedicatedToken}`,
      },
      redirect: "error",
      credentials: "omit",
      referrerPolicy: "no-referrer",
    });
    expect(options.headers).not.toHaveProperty("X-Correlation-ID");
    expect(screen.queryByText(primaryToken)).not.toBeInTheDocument();
    expect(screen.queryByText(dedicatedToken)).not.toBeInTheDocument();
  });

  it("reuses the isolated client for subsequent checks", async () => {
    const clients: unknown[] = [];
    mocks.silent.mockImplementation(function (this: unknown, request: { scopes: string[] }) {
      clients.push(this);
      return Promise.resolve(token(request.scopes[0] === mocks.primaryScope ? primaryToken : dedicatedToken));
    });
    const first = new DataAgentDelegationCheck(new AbortController().signal);
    const second = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await first.start()).toBe("passed");
    first.dispose();
    expect(await second.start()).toBe("passed");
    expect(clients).toHaveLength(4);
    expect(clients.every((instance) => instance === clients[0])).toBe(true);
    expect(mocks.construct.mock.calls.length).toBeLessThanOrEqual(1);
    expect(mocks.init).toHaveBeenCalledTimes(2);
  });

  it("can retry after an isolated client initialization failure", async () => {
    mocks.init.mockRejectedValueOnce(new Error("private initialization failure"));
    const first = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await first.start()).toBe("unavailable");
    const second = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await second.start()).toBe("passed");
    expect(mocks.init).toHaveBeenCalledTimes(2);
  });

  it("reacquires a fresh dedicated token and retries one verified challenge", async () => {
    mocks.silent.mockImplementation(async (request: { scopes: string[]; forceRefresh?: boolean }) => (
      token(request.scopes[0] === mocks.primaryScope ? primaryToken : request.forceRefresh ? freshToken : dedicatedToken)
    ));
    mocks.fetch.mockResolvedValueOnce(response(401, challenge())).mockResolvedValueOnce(response(204));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    expect(mocks.fetch).toHaveBeenCalledTimes(2);
    expect(mocks.silent).toHaveBeenCalledTimes(3);
    const refreshed = mocks.silent.mock.calls[2][0];
    expect(refreshed).toMatchObject({ scopes: [mocks.dedicatedScope], account: mocks.account, forceRefresh: true });
    expect(JSON.parse(refreshed.claims)).toEqual({
      access_token: {
        polids: { essential: true, values: ["policy-private-marker"] },
        xms_cc: { values: ["cp1"] },
      },
    });
    expect(mocks.fetch.mock.calls[1][1].headers).toEqual({
      Authorization: `Bearer ${primaryToken}`,
      "X-AIops-Data-Agent-Authorization": `Bearer ${freshToken}`,
    });
  });

  describe("Data Agent query delegation", () => {
    const queryEndpoint = "https://api.example.test/api/v1/fabric-data-agent/query";

    function answerResponse(body: unknown, url = queryEndpoint, status = 200) {
      const result = new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      });
      Object.defineProperty(result, "url", { value: url });
      return result;
    }

    const validAnswer = {
      data: { answer: "7534 entities", source: "Fabric Data Agent" },
      warnings: ["Fabric Data Agent output is not verified Copilot evidence."],
    };

    it("sends a question with both account-bound assertions and returns attributed output", async () => {
      mocks.fetch.mockResolvedValue(answerResponse(validAnswer));
      const controller = new AbortController();
      const check = new DataAgentDelegationCheck(controller.signal, {
        question: "How many entities?",
        scope: {},
      });
      expect(await check.start()).toBe("passed");
      const [url, options] = mocks.fetch.mock.calls[0];
      expect(url).toBe(queryEndpoint);
      expect(options.body).toBe(JSON.stringify({ question: "How many entities?" }));
      expect(options.headers["Content-Type"]).toBe("application/json");
      expect(options.headers.Authorization).toContain(primaryToken);
      expect(options.headers["X-AIops-Data-Agent-Authorization"]).toContain(dedicatedToken);
      expect(options.signal).toBe(controller.signal);
      expect(options.redirect).toBe("error");
      expect(check.takeAnswer()).toEqual({
        text: "7534 entities",
        warnings: ["Fabric Data Agent output is not verified Copilot evidence."],
      });
      expect(check.takeAnswer()).toBeNull();
      check.dispose();
    });

    it("sends selected scope rather than silently widening it", async () => {
      const orderedEndpoint = `${queryEndpoint}?environment=prod&subscription=one&subscription=two`;
      mocks.fetch.mockResolvedValue(response(403, undefined, orderedEndpoint));
      const check = new DataAgentDelegationCheck(new AbortController().signal, {
        question: "How many?",
        scope: { subscription: ["one", "two"], environment: ["prod"] },
      });
      expect(await check.start()).toBe("denied");
      expect(mocks.fetch.mock.calls[0][0]).toBe(orderedEndpoint);
      expect(check.takeAnswer()).toBeNull();
    });

    it("retries a valid claims challenge with the same question and scope", async () => {
      mocks.fetch
        .mockResolvedValueOnce(response(401, challenge(), queryEndpoint))
        .mockResolvedValueOnce(answerResponse(validAnswer));
      const check = new DataAgentDelegationCheck(new AbortController().signal, {
        question: "How many entities?",
        scope: {},
      });
      expect(await check.start()).toBe("passed");
      expect(mocks.fetch).toHaveBeenCalledTimes(2);
      expect(mocks.fetch.mock.calls.map((call) => call[1].body)).toEqual([
        JSON.stringify({ question: "How many entities?" }),
        JSON.stringify({ question: "How many entities?" }),
      ]);
      expect(check.takeAnswer()?.text).toBe("7534 entities");
    });

    it.each([
      { data: { answer: "", source: "Fabric Data Agent" }, warnings: [] },
      { data: { answer: "Result", source: "Other" }, warnings: [] },
      { data: { answer: "Result", source: "Fabric Data Agent" }, warnings: ["x", 1] },
      { data: { answer: "Result", source: "Fabric Data Agent" } },
    ])("rejects malformed or unattributed query output", async (body) => {
      mocks.fetch.mockResolvedValue(answerResponse(body));
      const check = new DataAgentDelegationCheck(new AbortController().signal, {
        question: "How many?",
        scope: {},
      });
      expect(await check.start()).toBe("unavailable");
      expect(check.takeAnswer()).toBeNull();
    });

    it("does not consume an answer from a different URL", async () => {
      mocks.fetch.mockResolvedValue(answerResponse(validAnswer, "https://other.example/query"));
      const check = new DataAgentDelegationCheck(new AbortController().signal, {
        question: "How many?",
        scope: {},
      });
      expect(await check.start()).toBe("unavailable");
      expect(check.takeAnswer()).toBeNull();
    });

    it("discards an answer if the signed-in account changes while reading it", async () => {
      const result = answerResponse(validAnswer);
      vi.spyOn(result, "json").mockImplementation(async () => {
        mocks.active.mockReturnValue({ ...mocks.account, localAccountId: "other-account" });
        return validAnswer;
      });
      mocks.fetch.mockResolvedValue(result);
      const check = new DataAgentDelegationCheck(new AbortController().signal, {
        question: "How many?",
        scope: {},
      });
      expect(await check.start()).toBe("unavailable");
      expect(check.takeAnswer()).toBeNull();
    });
  });

  describe("asking a question in the web app", () => {
    const queryEndpoint = "https://api.example.test/api/v1/fabric-data-agent/query";
    const warning = "Fabric Data Agent output is not verified Copilot evidence.";

    function queryResponse(status: number) {
      const result = new Response(
        status === 200
          ? JSON.stringify({ data: { answer: "7534 entities", source: "Fabric Data Agent" }, warnings: [warning] })
          : null,
        { status },
      );
      Object.defineProperty(result, "url", { value: queryEndpoint });
      return result;
    }

    function ask(question = "How many entities?") {
      fireEvent.change(screen.getByRole("textbox", { name: "Question for the Data Agent" }), {
        target: { value: question },
      });
      fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
    }

    it("sends no scope even when one is selected, and shows the answer with its warning", async () => {
      mocks.fetch.mockResolvedValue(queryResponse(200));
      render(
        <ScopeProvider initialScope={{ subscription: ["one"], environment: ["prod"] }}>
          <DataAgentDelegationDiagnostic />
        </ScopeProvider>,
      );
      expect(screen.getByText(/not limited to the scope selected in the app/)).toBeInTheDocument();
      ask(" How many entities? ");
      expect(await screen.findByText("7534 entities")).toBeInTheDocument();
      expect(screen.getByText(warning)).toBeInTheDocument();
      expect(mocks.fetch).toHaveBeenCalledTimes(1);
      const [url, options] = mocks.fetch.mock.calls[0];
      expect(url).toBe(queryEndpoint);
      expect(options.body).toBe(JSON.stringify({ question: "How many entities?" }));
    });

    it("shows a structured finding as its summary, resource names and sources, not raw JSON", async () => {
      const finding = JSON.stringify({
        resource_ids: ["/subscriptions/one/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm1"],
        citations: [{ gold_table: "ontology_relationships", row_key: "r1", as_of: "2026-12-31T05:47:07Z" }],
        degraded: true,
        degraded_reason: "No scope was supplied.",
        summary: "vm1 depends on nic1.",
      });
      const result = new Response(
        JSON.stringify({
          data: { answer: `${finding}\n\nA file was generated.`, source: "Fabric Data Agent" },
          warnings: [warning],
        }),
      );
      Object.defineProperty(result, "url", { value: queryEndpoint });
      mocks.fetch.mockResolvedValue(result);
      renderDiagnostic();
      ask();
      expect(await screen.findByText("vm1 depends on nic1.")).toBeInTheDocument();
      expect(screen.getByText("Resources: vm1")).toBeInTheDocument();
      expect(screen.getByText("Sources: ontology_relationships, as of 2026-12-31T05:47:07Z")).toBeInTheDocument();
      expect(screen.getByText(/No scope was supplied/, { ignore: "pre" })).toBeInTheDocument();
      expect(screen.getByText("A file was generated.")).toBeInTheDocument();
      expect(screen.queryByText(/resource_ids/, { ignore: "pre" })).not.toBeInTheDocument();
      // The full resource IDs and citations stay available.
      expect(screen.getByRole("region", { name: "Answer as returned", hidden: true }).textContent)
        .toBe(`${finding}\n\nA file was generated.`);
    });

    it("marks a finding the agent did not confirm as in scope", async () => {
      const result = new Response(
        JSON.stringify({
          data: {
            answer: JSON.stringify({ summary: "vm2 exists.", scope_ok: false, degraded: false }),
            source: "Fabric Data Agent",
          },
          warnings: [warning],
        }),
      );
      Object.defineProperty(result, "url", { value: queryEndpoint });
      mocks.fetch.mockResolvedValue(result);
      renderDiagnostic();
      ask();
      expect(await screen.findByText("vm2 exists.")).toBeInTheDocument();
      expect(screen.getByText(/did not confirm this answer is complete and within scope/)).toBeInTheDocument();
    });

    it("reads long resource IDs short and keeps the answer as returned", async () => {
      const id = "/subscriptions/one/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/net/subnets/app";
      const text = `vm1 uses **${id}**.\nFile(s) path.csv were generated as a result of the query.`;
      const result = new Response(
        JSON.stringify({
          data: { answer: text, source: "Fabric Data Agent" },
          warnings: [warning, "Non-text Data Agent output was omitted."],
        }),
      );
      Object.defineProperty(result, "url", { value: queryEndpoint });
      mocks.fetch.mockResolvedValue(result);
      renderDiagnostic();
      ask();
      expect(await screen.findByText("…/rg/virtualNetworks/net/subnets/app")).toBeInTheDocument();
      expect(screen.getByText(warning)).toBeInTheDocument();
      const details = screen.getByText("Details").closest("details")!;
      expect(details).not.toHaveAttribute("open");
      expect(details).toHaveTextContent("path.csv");
      expect(details).toHaveTextContent("Non-text Data Agent output was omitted.");
      expect(details.querySelector("pre")!.textContent).toBe(text);
    });

    it("keeps wildcards, lines and IDs from two subscriptions as returned", async () => {
      const vm = (subscription: string) =>
        `/subscriptions/${subscription}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm1`;
      const text = `allows * to * on *.contoso.com and *.fabrikam.com\n${vm("one")}\n${vm("two")}`;
      const result = new Response(
        JSON.stringify({ data: { answer: text, source: "Fabric Data Agent" }, warnings: [warning] }),
      );
      Object.defineProperty(result, "url", { value: queryEndpoint });
      mocks.fetch.mockResolvedValue(result);
      renderDiagnostic();
      ask();
      await screen.findByText(warning);
      expect(document.querySelector(".data-agent-text")!.textContent).toBe(text);
    });

    it("cannot send a blank question", () => {
      renderDiagnostic();
      expect(screen.getByRole("button", { name: "Ask Data Agent" })).toBeDisabled();
      ask("   ");
      expect(mocks.silent).not.toHaveBeenCalled();
    });

    it("shows that a refused question was denied", async () => {
      mocks.fetch.mockResolvedValue(queryResponse(403));
      renderDiagnostic();
      ask();
      expect(await screen.findByText(/Your question was denied for this account/)).toBeInTheDocument();
      expect(screen.queryByText("7534 entities")).not.toBeInTheDocument();
    });

    it("offers the continue button when sign-in interaction is required", async () => {
      mocks.silent
        .mockResolvedValueOnce(token(primaryToken))
        .mockRejectedValueOnce(new mocks.InteractionRequired("interaction"))
        .mockResolvedValueOnce(token(primaryToken));
      mocks.fetch.mockResolvedValue(queryResponse(200));
      renderDiagnostic();
      ask();
      expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Check delegation" })).toBeDisabled();
      expect(mocks.popup).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
      expect(await screen.findByText("7534 entities")).toBeInTheDocument();
    });
  });

  it("preserves additional capabilities requested by the first valid challenge", async () => {
    const claims = '{"access_token":{"xms_cc":{"essential":true,"values":["cp1","other"]}}}';
    mocks.fetch.mockResolvedValueOnce(response(401, challenge(claims))).mockResolvedValueOnce(response(204));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    expect(JSON.parse(mocks.silent.mock.calls[2][0].claims)).toEqual(JSON.parse(claims));
    expect(mocks.silent.mock.calls[2][0].forceRefresh).toBe(true);
  });

  it("requires a user click before a popup, including a challenged retry", async () => {
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockResolvedValueOnce(token(dedicatedToken))
      .mockRejectedValueOnce(new mocks.InteractionRequired("private provider error"))
      .mockResolvedValueOnce(token(primaryToken));
    mocks.popup.mockResolvedValue(token(freshToken));
    mocks.fetch.mockResolvedValueOnce(response(401, challenge())).mockResolvedValueOnce(response(204));
    let handlingClick = false;
    mocks.popup.mockImplementation(() => {
      expect(handlingClick).toBe(true);
      return Promise.resolve(token(freshToken));
    });
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    expect(mocks.popup).not.toHaveBeenCalled();
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
    expect(document.body.textContent).not.toContain("policy-private-marker");
    expect(setItem).not.toHaveBeenCalled();
    handlingClick = true;
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    handlingClick = false;
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    expect(mocks.popup).toHaveBeenCalledTimes(1);
    const popup = mocks.popup.mock.calls[0][0];
    expect(popup.scopes).toEqual([mocks.dedicatedScope]);
    expect(popup.account).toEqual(mocks.account);
    expect(JSON.parse(popup.claims)).toEqual({
      access_token: {
        polids: { essential: true, values: ["policy-private-marker"] },
        xms_cc: { values: ["cp1"] },
      },
    });
    expect(mocks.fetch).toHaveBeenCalledTimes(2);
    expect(document.body.textContent).not.toContain(freshToken);
    expect(document.body.textContent).not.toContain("policy-private-marker");
  });

  it("merges MSAL interaction claims with an existing API challenge before the popup", async () => {
    const providerClaims = '{"access_token":{"acrs":{"value":"additional-private-policy"}}}';
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockResolvedValueOnce(token(dedicatedToken))
      .mockRejectedValueOnce(interactionWithClaims(providerClaims))
      .mockResolvedValueOnce(token(primaryToken));
    mocks.fetch.mockResolvedValueOnce(response(401, challenge())).mockResolvedValueOnce(response(204));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    expect(mocks.popup).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    expect(JSON.parse(mocks.popup.mock.calls[0][0].claims)).toEqual({
      access_token: {
        polids: { essential: true, values: ["policy-private-marker"] },
        acrs: { value: "additional-private-policy" },
        xms_cc: { values: ["cp1"] },
      },
    });
    expect(document.body.textContent).not.toContain("additional-private-policy");
  });

  it("preserves an MSAL ID-token policy in a dedicated-audience popup", async () => {
    const providerClaims = '{"id_token":{"auth_time":{"essential":true}}}';
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockRejectedValueOnce(interactionWithClaims(providerClaims))
      .mockResolvedValueOnce(token(primaryToken));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    expect(JSON.parse(mocks.popup.mock.calls[0][0].claims)).toEqual({
      access_token: { xms_cc: { values: ["cp1"] } },
      id_token: { auth_time: { essential: true } },
    });
  });

  it("preserves initial MSAL claims when a later API challenge adds requirements", async () => {
    const providerClaims = '{"access_token":{"acrs":{"value":"initial-private-policy"}}}';
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockRejectedValueOnce(interactionWithClaims(providerClaims))
      .mockResolvedValueOnce(token(primaryToken))
      .mockResolvedValueOnce(token(freshToken));
    mocks.fetch.mockResolvedValueOnce(response(401, challenge())).mockResolvedValueOnce(response(204));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    const refreshed = mocks.silent.mock.calls[3][0];
    expect(refreshed.forceRefresh).toBe(true);
    expect(JSON.parse(refreshed.claims)).toEqual({
      access_token: {
        polids: { essential: true, values: ["policy-private-marker"] },
        acrs: { value: "initial-private-policy" },
        xms_cc: { values: ["cp1"] },
      },
    });
  });

  it.each([
    '{"access_token":{"polids":{"value":"conflicting-policy"}}}',
    '{"access_token":{"xms_cc":{"values":["other"]}}}',
    '{"access_token":{"polids":{"value":1,"value":2}}}',
    `{"access_token":{"policy":{"value":"${"x".repeat(4096)}"}}}`,
  ])("rejects conflicting or malformed MSAL interaction claims", async (claims) => {
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockResolvedValueOnce(token(dedicatedToken))
      .mockRejectedValueOnce(interactionWithClaims(claims));
    mocks.fetch.mockResolvedValueOnce(response(401, challenge()));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(mocks.popup).not.toHaveBeenCalled();
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
  });

  it("offers a popup for primary-token interaction without adding cp1 to it", async () => {
    mocks.silent
      .mockRejectedValueOnce(new mocks.InteractionRequired("interaction"))
      .mockResolvedValueOnce(token(dedicatedToken));
    mocks.popup.mockResolvedValue(token(primaryToken));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    expect(mocks.popup).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    expect(mocks.popup.mock.calls[0][0]).toEqual({ scopes: [mocks.primaryScope], account: mocks.account });
  });

  it("sanitizes a synchronously thrown popup failure", async () => {
    const errorLog = vi.spyOn(console, "error").mockImplementation(() => {});
    const warningLog = vi.spyOn(console, "warn").mockImplementation(() => {});
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockRejectedValueOnce(new mocks.InteractionRequired("interaction"));
    mocks.popup.mockImplementation(() => { throw new Error("private popup failure"); });
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("private popup failure");
    expect(errorLog).not.toHaveBeenCalled();
    expect(warningLog).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("retains primary MSAL policy claims without adding cp1 to the primary token request", async () => {
    const providerClaims = '{"access_token":{"auth":{"value":"primary-private-policy"}}}';
    mocks.silent
      .mockRejectedValueOnce(interactionWithClaims(providerClaims))
      .mockResolvedValueOnce(token(dedicatedToken));
    mocks.popup.mockResolvedValue(token(primaryToken));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    expect(JSON.parse(mocks.popup.mock.calls[0][0].claims)).toEqual(JSON.parse(providerClaims));
    expect(mocks.popup.mock.calls[0][0].claims).not.toContain("cp1");
    expect(document.body.textContent).not.toContain("primary-private-policy");
  });

  it("rejects a primary MSAL challenge that would request cp1 on the wrong audience", async () => {
    mocks.silent.mockRejectedValueOnce(interactionWithClaims('{"access_token":{"xms_cc":{"values":["cp1"]}}}'));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(mocks.popup).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("supports starting and continuing the check with the keyboard", async () => {
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockRejectedValueOnce(new mocks.InteractionRequired("interaction"))
      .mockResolvedValueOnce(token(primaryToken));
    const user = userEvent.setup();
    renderDiagnostic();
    // The question box comes first in the tab order; the check sits below it.
    screen.getByRole("button", { name: "Check delegation" }).focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    screen.getByRole("button", { name: "Continue sign-in" }).focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
  });

  it.each([
    [403, /Delegation was denied for this account/],
    [404, /delegation check is unavailable/i],
    [503, /delegation check is unavailable/i],
    [500, /delegation check is unavailable/i],
  ])("shows a sanitized status for HTTP %i", async (status, message) => {
    mocks.fetch.mockResolvedValue(response(status));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
    expect(mocks.popup).not.toHaveBeenCalled();
  });

  it.each([
    ["missing challenge", undefined, endpoint, false],
    ["untrusted realm", challenge().replace(mocks.tenant, "66666666-6666-6666-6666-666666666666"), endpoint, false],
    ["malformed claims", challenge('{"access_token":{"xms_cc":{"values":["other"]}}}'), endpoint, false],
    ["oversized claims", challenge(`{"access_token":{"policy":{"value":"${"x".repeat(4096)}"}}}`), endpoint, false],
    ["wrong response URL", challenge(), "https://evil.example/api/v1/fabric-data-agent/delegation-check", false],
    ["redirected response", challenge(), endpoint, true],
  ])("does not retry a %s", async (_label, header, url, redirected) => {
    mocks.fetch.mockResolvedValue(response(401, header, url, redirected));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
    expect(mocks.silent).toHaveBeenCalledTimes(2);
    expect(mocks.popup).not.toHaveBeenCalled();
  });

  it("does not retry a repeated challenge", async () => {
    mocks.fetch.mockResolvedValue(response(401, challenge()));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(mocks.fetch).toHaveBeenCalledTimes(2);
    expect(mocks.silent).toHaveBeenCalledTimes(3);
    expect(mocks.popup).not.toHaveBeenCalled();
  });

  it("suppresses provider details and does not store or render tokens or claims", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockResolvedValueOnce(token(dedicatedToken))
      .mockRejectedValueOnce(new Error(`provider ${freshToken} ${challengeClaims}`));
    mocks.fetch.mockResolvedValueOnce(response(401, challenge()));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(warn).not.toHaveBeenCalled();
    expect(error).not.toHaveBeenCalled();
    expect(setItem).not.toHaveBeenCalled();
    for (const secret of [primaryToken, dedicatedToken, freshToken, "policy-private-marker", challengeClaims]) {
      expect(document.body.textContent).not.toContain(secret);
      expect(JSON.stringify(window.sessionStorage)).not.toContain(secret);
      expect(JSON.stringify(window.localStorage)).not.toContain(secret);
    }
  });

  it.each([
    "http://api.example.test",
    "https://user:password@api.example.test",
    "https://api.example.test/?query=secret",
    "https://api.example.test/#fragment",
    "https://api.example.test/prefix",
    "javascript:alert(1)",
  ])("rejects unsafe API base URL %s before acquiring either token", async (base) => {
    mocks.resolveBase.mockResolvedValue(base);
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(mocks.init).not.toHaveBeenCalled();
    expect(mocks.silent).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("fails closed if MSAL debug settings cannot be read", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("storage unavailable"); });
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("unavailable");
    expect(mocks.init).not.toHaveBeenCalled();
    expect(mocks.silent).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("allows explicit loopback HTTP without allowing redirects", async () => {
    const loopback = "http://127.0.0.1:8080/api/v1/fabric-data-agent/delegation-check";
    mocks.resolveBase.mockResolvedValue("http://127.0.0.1:8080");
    mocks.fetch.mockResolvedValue(response(204, undefined, loopback));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
    expect(mocks.fetch.mock.calls[0][1].redirect).toBe("error");
  });

  it.each([
    "api://00000000-0000-0000-0000-000000000000/delegate",
    "api://55555555-5555-5555-5555-55555555555A/delegate",
    "api://55555555-5555-5555-5555-555555555555/.default",
    "api://55555555-5555-5555-5555-555555555555/delegate scope",
    "api://55555555-5555-5555-5555-555555555555/",
    "https://api.fabric.microsoft.com/.default",
    mocks.primaryScope,
    `api://${mocks.client}/delegate`,
  ])("rejects invalid or non-dedicated scope %s before network or token acquisition", async (scope) => {
    vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE", scope);
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(mocks.resolveBase).not.toHaveBeenCalled();
    expect(mocks.silent).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("accepts a canonical bare-GUID dedicated scope", async () => {
    vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE", "55555555-5555-5555-5555-555555555555/delegate");
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/The delegation exchange succeeded/)).toBeInTheDocument();
  });

  it("rejects missing primary configuration before network or token acquisition", async () => {
    vi.stubEnv("NEXT_PUBLIC_ENTRA_API_SCOPE", "");
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(mocks.resolveBase).not.toHaveBeenCalled();
    expect(mocks.silent).not.toHaveBeenCalled();
  });

  it("rejects a missing account or a result from a different account", async () => {
    mocks.active.mockReturnValueOnce(null);
    const missing = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await missing.start()).toBe("unavailable");
    expect(mocks.silent).not.toHaveBeenCalled();
    mocks.active.mockReturnValue(mocks.account);
    mocks.silent.mockResolvedValueOnce(token(primaryToken, { ...mocks.account, localAccountId: "other-account" }));
    const different = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await different.start()).toBe("unavailable");
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("rejects a dedicated token from a different account", async () => {
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockResolvedValueOnce(token(dedicatedToken, { ...mocks.account, homeAccountId: "other-account" }));
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("unavailable");
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("rejects malformed assertions before the API request", async () => {
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockResolvedValueOnce(token("bad!assertion"));
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("unavailable");
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("rejects an account identity mutated in place during token acquisition", async () => {
    const mutableAccount = { ...mocks.account };
    mocks.active.mockReturnValue(mutableAccount);
    mocks.silent.mockImplementationOnce(async () => {
      mutableAccount.localAccountId = "other-account";
      return token(primaryToken, mutableAccount);
    });
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("unavailable");
    expect(mocks.silent).toHaveBeenCalledTimes(1);
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("rejects an account switch while resolving the intended API", async () => {
    let finishBase!: (base: string) => void;
    const pending = new Promise<string>((resolve) => { finishBase = resolve; });
    mocks.resolveBase.mockReturnValueOnce(pending);
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    const result = check.start();
    mocks.active.mockReturnValue({ ...mocks.account, localAccountId: "other-account" });
    finishBase("https://api.example.test");
    expect(await result).toBe("unavailable");
    expect(mocks.init).not.toHaveBeenCalled();
    expect(mocks.silent).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("rejects an account switch while MSAL is initializing", async () => {
    let finishInitialization!: () => void;
    const pending = new Promise<void>((resolve) => { finishInitialization = resolve; });
    mocks.init.mockReturnValueOnce(pending);
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    const result = check.start();
    await waitFor(() => expect(mocks.init).toHaveBeenCalledTimes(1));
    mocks.active.mockReturnValue({ ...mocks.account, localAccountId: "other-account" });
    finishInitialization();
    expect(await result).toBe("unavailable");
    expect(mocks.silent).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("does not report success if the account changes while the API request is in flight", async () => {
    mocks.fetch.mockImplementationOnce(async () => {
      mocks.active.mockReturnValue({ ...mocks.account, localAccountId: "other-account" });
      return response(204);
    });
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("unavailable");
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
  });

  it("rejects an account switch before the user-initiated popup", async () => {
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockRejectedValueOnce(new mocks.InteractionRequired("interaction"));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    mocks.active.mockReturnValue({ ...mocks.account, localAccountId: "other-account" });
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(mocks.popup).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("rejects a popup result for a switched account", async () => {
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockRejectedValueOnce(new mocks.InteractionRequired("interaction"));
    mocks.popup.mockResolvedValue(token(dedicatedToken, { ...mocks.account, homeAccountId: "other-account" }));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    expect(await screen.findByText(/delegation check is unavailable/i)).toBeInTheDocument();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("cancels while silent acquisition is pending without sending a token", async () => {
    let complete!: (result: ReturnType<typeof token>) => void;
    const pending = new Promise<ReturnType<typeof token>>((resolve) => { complete = resolve; });
    mocks.silent.mockReturnValueOnce(pending);
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    await waitFor(() => expect(mocks.silent).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("status")).toHaveTextContent("Checking delegation");
    fireEvent.click(screen.getByRole("button", { name: "Cancel check" }));
    expect(screen.getByRole("status")).toHaveTextContent("Delegation check cancelled");
    await act(async () => { complete(token(primaryToken)); await pending; });
    expect(mocks.fetch).not.toHaveBeenCalled();
    expect(mocks.silent).toHaveBeenCalledTimes(1);
  });

  it("aborts an in-flight API request when cancelled", async () => {
    mocks.fetch.mockImplementation((_url: string, options: { signal: AbortSignal }) => (
      new Promise((_resolve, reject) => {
        options.signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
      })
    ));
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    await waitFor(() => expect(mocks.fetch).toHaveBeenCalledTimes(1));
    const signal = mocks.fetch.mock.calls[0][1].signal as AbortSignal;
    fireEvent.click(screen.getByRole("button", { name: "Cancel check" }));
    expect(signal.aborted).toBe(true);
    expect(screen.getByRole("status")).toHaveTextContent("Delegation check cancelled");
    await act(async () => { await Promise.resolve(); });
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
  });

  it("drops a pending token result after unmount", async () => {
    let complete!: (result: ReturnType<typeof token>) => void;
    const pending = new Promise<ReturnType<typeof token>>((resolve) => { complete = resolve; });
    mocks.silent.mockReturnValueOnce(pending);
    const { unmount } = renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    await waitFor(() => expect(mocks.silent).toHaveBeenCalledTimes(1));
    unmount();
    await act(async () => { complete(token(primaryToken)); await pending; });
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("does not send a popup result after the user cancels", async () => {
    mocks.silent
      .mockResolvedValueOnce(token(primaryToken))
      .mockRejectedValueOnce(new mocks.InteractionRequired("interaction"));
    let complete!: (result: ReturnType<typeof token>) => void;
    const pending = new Promise<ReturnType<typeof token>>((resolve) => { complete = resolve; });
    mocks.popup.mockReturnValueOnce(pending);
    renderDiagnostic();
    fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
    expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel check" }));
    await act(async () => { complete(token(dedicatedToken)); await pending; });
    expect(screen.getByRole("status")).toHaveTextContent("Delegation check cancelled");
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("does nothing when already aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    expect(await new DataAgentDelegationCheck(controller.signal).start()).toBe("cancelled");
    expect(mocks.resolveBase).not.toHaveBeenCalled();
    expect(mocks.silent).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });
});
