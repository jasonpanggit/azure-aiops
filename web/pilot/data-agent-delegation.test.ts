import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => {
  const tenant = "22222222-2222-2222-2222-222222222222";
  const primaryScope = "api://44444444-4444-4444-4444-444444444444/access_as_user";
  const dedicatedScope = "api://55555555-5555-5555-5555-555555555555/delegate";
  const account = { homeAccountId: "home", localAccountId: "local", environment: "login.microsoftonline.com", tenantId: tenant };
  class InteractionRequired extends Error {}
  return {
    tenant, primaryScope, dedicatedScope, account, InteractionRequired,
    active: vi.fn(), silent: vi.fn(), popup: vi.fn(), fetch: vi.fn(), initialize: vi.fn(),
  };
});

vi.mock("@azure/msal-browser", () => ({
  InteractionRequiredAuthError: mocks.InteractionRequired,
}));
vi.mock("../src/lib/data-agent-pilot-auth", () => ({
  apiLoginRequest: { scopes: [mocks.primaryScope] },
  isMsalConfigured: true,
  getActiveAccount: mocks.active,
  pilotBrowserSafe: () => true,
  getPilotMsal: () => ({ initialize: mocks.initialize, acquireTokenSilent: mocks.silent, acquireTokenPopup: mocks.popup }),
}));

import { DataAgentDelegationCheck, PILOT_QUESTION } from "./data-agent-delegation";
import { distinctApiOrigins, validDedicatedApiBase } from "./config.mjs";

const endpoint = "https://pilot-api.example.test/api/v1/fabric-data-agent/query";
function response(status: number, body: unknown, headers?: Record<string, string>, url = endpoint) {
  const result = new Response(JSON.stringify(body), { status, headers });
  Object.defineProperty(result, "url", { value: url });
  return result;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubEnv("NEXT_PUBLIC_ENTRA_CLIENT_ID", "33333333-3333-3333-3333-333333333333");
  vi.stubEnv("NEXT_PUBLIC_ENTRA_TENANT_ID", mocks.tenant);
  vi.stubEnv("NEXT_PUBLIC_ENTRA_API_SCOPE", mocks.primaryScope);
  vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE", mocks.dedicatedScope);
  vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_API_BASE_URL", "https://pilot-api.example.test");
  vi.stubEnv("NEXT_PUBLIC_AIOPS_API_BASE_URL", "https://production.example.test");
  vi.stubGlobal("fetch", mocks.fetch);
  mocks.active.mockReturnValue(mocks.account);
  mocks.initialize.mockResolvedValue(undefined);
  mocks.silent.mockImplementation(async ({ scopes }: { scopes: string[] }) => ({
    accessToken: scopes[0] === mocks.primaryScope ? "primary-token" : "dedicated-token",
    account: mocks.account,
  }));
  mocks.fetch.mockResolvedValue(response(200, {
    data: { answer: "42", source: "Fabric Data Agent" }, warnings: ["Unverified"],
  }));
  window.sessionStorage.clear();
});

afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

describe("pilot API isolation", () => {
  it.each([
    undefined, "", "http://localhost", "http://api.example.test", "https://user@api.example.test",
    "https://@api.example.test", "https://api.example.test/path", "https://api.example.test/a/..",
    "https://api.example.test/?a=b", "https://api.example.test/#x", "https://api.example.test\\bad",
    "https://api.example.test\n", " https://api.example.test",
  ])("rejects unsafe origin %s", (value) => {
    expect(validDedicatedApiBase(value)).toBe(false);
  });

  it("requires independently supplied distinct HTTPS production and pilot origins", () => {
    expect(distinctApiOrigins("https://pilot.example.test", "https://prod.example.test")).toBe(true);
    expect(distinctApiOrigins("https://prod.example.test:443/", "https://PROD.example.test")).toBe(false);
    expect(distinctApiOrigins("https://pilot.example.test", undefined)).toBe(false);
  });

  it("posts only to the dedicated origin without scope parameters or generic API calls", async () => {
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("prepared");
    expect(mocks.fetch).not.toHaveBeenCalled();
    expect(await check.submit()).toBe("passed");
    expect(check.takeAnswer()).toEqual({ text: "42", warnings: ["Unverified"] });
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
    const [url, options] = mocks.fetch.mock.calls[0];
    expect(url).toBe(endpoint);
    expect(options).toMatchObject({
      method: "POST",
      headers: {
        Authorization: "Bearer primary-token",
        "X-AIops-Data-Agent-Authorization": "Bearer dedicated-token",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ question: PILOT_QUESTION }),
      credentials: "omit", redirect: "error", cache: "no-store", referrerPolicy: "no-referrer",
    });
  });

  it("fails closed without a dedicated origin even when a production base exists", async () => {
    vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_API_BASE_URL", "");
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("unavailable");
    expect(mocks.silent).not.toHaveBeenCalled();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it.each(["primary", "dedicated"])("rejects a mismatched %s token account before dispatch", async (stage) => {
    mocks.silent.mockImplementation(async ({ scopes }: { scopes: string[] }) => ({
      accessToken: "token",
      account: (scopes[0] === mocks.primaryScope) === (stage === "primary")
        ? { ...mocks.account, localAccountId: "other" } : mocks.account,
    }));
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("unavailable");
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("rejects an active-account switch before dispatch", async () => {
    mocks.silent.mockImplementation(async () => {
      mocks.active.mockReturnValue({ ...mocks.account, homeAccountId: "different" });
      return { accessToken: "token", account: mocks.account };
    });
    expect(await new DataAgentDelegationCheck(new AbortController().signal).start()).toBe("unavailable");
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("rejects an interactive dedicated token returned for another account", async () => {
    mocks.silent.mockImplementation(async ({ scopes }: { scopes: string[] }) => {
      if (scopes[0] === mocks.dedicatedScope) throw new mocks.InteractionRequired();
      return { accessToken: "primary-token", account: mocks.account };
    });
    mocks.popup.mockResolvedValue({ accessToken: "dedicated-token", account: { ...mocks.account, localAccountId: "other" } });
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("interaction");
    expect(await check.continueWithPopup()).toBe("unavailable");
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("does not follow a redirected API response", async () => {
    mocks.fetch.mockResolvedValue(response(200, { data: { answer: "42", source: "Fabric Data Agent" }, warnings: [] }, undefined, "https://production.example.test/"));
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("prepared");
    expect(await check.submit()).toBe("unavailable");
  });

  it("does not retry a query after a claims challenge", async () => {
    const claims = Buffer.from('{"access_token":{"policy":{"value":"required"}}}').toString("base64");
    const header = `Bearer realm="${mocks.tenant}", authorization_uri="https://login.microsoftonline.com/${mocks.tenant}/oauth2/v2.0/authorize", error="insufficient_claims", claims="${claims}"`;
    mocks.fetch.mockResolvedValue(response(401, {}, { "WWW-Authenticate": header }));
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("prepared");
    expect(await check.submit()).toBe("unavailable");
    expect(await check.submit()).toBe("unavailable");
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
    expect(mocks.silent).toHaveBeenCalledTimes(2);
  });

  it("prepares after a popup without posting the query", async () => {
    mocks.silent.mockImplementation(async ({ scopes }: { scopes: string[] }) => {
      if (scopes[0] === mocks.dedicatedScope) throw new mocks.InteractionRequired();
      return { accessToken: "primary-token", account: mocks.account };
    });
    mocks.popup.mockResolvedValue({ accessToken: "dedicated-token", account: mocks.account });
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("interaction");
    expect(await check.continueWithPopup()).toBe("prepared");
    expect(mocks.fetch).not.toHaveBeenCalled();
    expect(await check.submit()).toBe("passed");
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
  });

  it("permits at most one concurrent submit", async () => {
    let resolve!: (value: Response) => void;
    mocks.fetch.mockImplementation(() => new Promise<Response>((done) => { resolve = done; }));
    const check = new DataAgentDelegationCheck(new AbortController().signal);
    expect(await check.start()).toBe("prepared");
    const first = check.submit();
    expect(await check.submit()).toBe("unavailable");
    resolve(response(200, { data: { answer: "42", source: "Fabric Data Agent" }, warnings: [] }));
    expect(await first).toBe("passed");
    expect(await check.submit()).toBe("unavailable");
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
  });
});
