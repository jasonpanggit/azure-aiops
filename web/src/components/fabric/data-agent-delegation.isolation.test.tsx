import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { AuthenticationResult, PublicClientApplication } from "@azure/msal-browser";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const bridge = vi.hoisted(() => ({ instance: null as unknown }));

vi.mock("@azure/msal-react", () => ({
  AuthenticatedTemplate: () => null,
  UnauthenticatedTemplate: ({ children }: { children: React.ReactNode }) => children,
  useIsAuthenticated: () => false,
  useMsal: () => ({ instance: bridge.instance, inProgress: "none" }),
}));
vi.mock("@/lib/api-client", () => ({
  resolveApiBaseUrl: vi.fn().mockResolvedValue("https://api.example.test"),
}));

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
const { homeAccountId, localAccountId, environment, tenantId } = account;
const accountIdentity = { homeAccountId, localAccountId, environment, tenantId };
const privateClaims = '{"access_token":{"policy":{"value":"private-policy-marker"}}}';
const privateError = `private-provider-error private-token-marker ${privateClaims}`;

type TestController = {
  controller: {
    browserStorage: {
      setAccount: (entity: Record<string, string>, correlationId: string, kmsi: boolean, apiId: number) => Promise<void>;
    };
    eventHandler: {
      emitEvent: (eventType: string, correlationId: string, interactionType: string, payload: null, error: unknown) => void;
    };
  };
};

function controller(instance: PublicClientApplication) {
  return (instance as unknown as TestController).controller;
}

async function cacheAccount(instance: PublicClientApplication) {
  await controller(instance).browserStorage.setAccount({
    homeAccountId: account.homeAccountId,
    environment: account.environment,
    realm: tenant,
    localAccountId: account.localAccountId,
    username: account.username,
    authorityType: "MSSTS",
    lastUpdatedAt: "0",
  }, "", false, 0);
  instance.setActiveAccount(account);
}

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv("NEXT_PUBLIC_ENTRA_CLIENT_ID", client);
  vi.stubEnv("NEXT_PUBLIC_ENTRA_TENANT_ID", tenant);
  vi.stubEnv("NEXT_PUBLIC_ENTRA_API_SCOPE", primaryScope);
  vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE", dedicatedScope);
  vi.stubGlobal("BroadcastChannel", undefined);
  vi.stubGlobal("ResizeObserver", class {
    observe() {}
    unobserve() {}
    disconnect() {}
  });
  window.sessionStorage.clear();
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  bridge.instance = null;
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
  window.localStorage.clear();
});

describe("diagnostic MSAL isolation", () => {
  it.each(["silent", "popup"] as const)(
    "keeps %s failures private without suppressing concurrent primary-client errors",
    async (stage) => {
      const browser = await import("@azure/msal-browser");
      const auth = await import("@/lib/auth");
      const api = await import("@/lib/api-client");
      vi.mocked(api.resolveApiBaseUrl).mockResolvedValue("https://api.example.test");
      const { AuthGate } = await import("@/components/AuthGate");
      const { DataAgentDelegationDiagnostic } = await import("./data-agent-delegation");
      auth.msalConfig.system!.serverTelemetryEnabled = true;
      const primaryLogger = auth.msalConfig.system!.loggerOptions!.loggerCallback;
      const primary = auth.getMsalInstance();
      bridge.instance = primary;
      await cacheAccount(primary);
      expect(primary.getActiveAccount()).toMatchObject(accountIdentity);
      expect(auth.getActiveAccount()).toMatchObject(accountIdentity);
      expect(auth.apiLoginRequest.scopes).toEqual([primaryScope]);
      expect(auth.isMsalConfigured).toBe(true);
      vi.spyOn(primary, "handleRedirectPromise").mockResolvedValue(null);
      const initialize = vi.spyOn(browser.PublicClientApplication.prototype, "initialize").mockResolvedValue(undefined);
      const logout = vi.spyOn(browser.PublicClientApplication.prototype, "logoutRedirect").mockResolvedValue();
      const errorLog = vi.spyOn(console, "error").mockImplementation(() => {});
      const warningLog = vi.spyOn(console, "warn").mockImplementation(() => {});
      const infoLog = vi.spyOn(console, "info").mockImplementation(() => {});
      const debugLog = vi.spyOn(console, "debug").mockImplementation(() => {});
      const generalLog = vi.spyOn(console, "log").mockImplementation(() => {});
      let rejectPending!: (error: Error) => void;
      const pending = new Promise<AuthenticationResult>((_resolve, reject) => { rejectPending = reject; });
      const diagnosticClients: PublicClientApplication[] = [];
      let handlingPopupClick = false;
      const silent = vi.spyOn(browser.PublicClientApplication.prototype, "acquireTokenSilent")
        .mockImplementation(function (this: PublicClientApplication, request) {
          diagnosticClients.push(this);
          if (stage === "silent") return pending;
          if (request.scopes[0] === primaryScope) {
            return Promise.resolve({ account: request.account, accessToken: "primary-test-token" } as AuthenticationResult);
          }
          return Promise.reject(new browser.InteractionRequiredAuthError(
            "interaction_required", "", privateError, undefined, undefined, undefined, privateClaims,
          ));
        });
      const popup = vi.spyOn(browser.PublicClientApplication.prototype, "acquireTokenPopup")
        .mockImplementation(function (this: PublicClientApplication) {
          expect(handlingPopupClick).toBe(true);
          diagnosticClients.push(this);
          return pending;
        });
      render(<><AuthGate>Protected</AuthGate><DataAgentDelegationDiagnostic /></>);
      fireEvent.click(screen.getByRole("button", { name: "Check delegation" }));
      await waitFor(() => expect(initialize).toHaveBeenCalledOnce());
      if (stage === "popup") {
        await waitFor(() => expect(silent).toHaveBeenCalledTimes(2));
        expect(await screen.findByText(/Additional sign-in is required/)).toBeInTheDocument();
        expect(popup).not.toHaveBeenCalled();
        handlingPopupClick = true;
        fireEvent.click(screen.getByRole("button", { name: "Continue sign-in" }));
        handlingPopupClick = false;
        expect(popup).toHaveBeenCalledOnce();
      } else {
        await waitFor(() => expect(silent).toHaveBeenCalledOnce());
        expect(popup).not.toHaveBeenCalled();
      }

      expect(diagnosticClients.length).toBeGreaterThan(0);
      const isolated = diagnosticClients[0];
      expect(isolated).not.toBe(primary);
      expect(diagnosticClients.every((instance) => instance === isolated)).toBe(true);
      expect(isolated.getActiveAccount()).toMatchObject(accountIdentity);
      expect(isolated.getConfiguration().auth.clientId).toBe(primary.getConfiguration().auth.clientId);
      expect(isolated.getConfiguration().auth.authority).toBe(primary.getConfiguration().auth.authority);
      expect(isolated.getConfiguration().cache).toEqual(primary.getConfiguration().cache);
      expect(isolated.getConfiguration().system.loggerOptions.piiLoggingEnabled).toBe(false);
      expect(isolated.getConfiguration().system.loggerOptions.logLevel).toBe(browser.LogLevel.Error);
      expect(isolated.getConfiguration().system.serverTelemetryEnabled).toBe(false);
      expect(primary.getConfiguration().system.serverTelemetryEnabled).toBe(true);
      expect(auth.msalConfig.system!.serverTelemetryEnabled).toBe(true);
      expect(auth.msalConfig.system!.loggerOptions!.loggerCallback).toBe(primaryLogger);
      expect(auth.msalConfig.auth.clientCapabilities).toBeUndefined();
      expect(isolated.getConfiguration().auth.clientCapabilities).not.toContain("cp1");

      const emitFailure = (instance: PublicClientApplication, message: string) => {
        controller(instance).eventHandler.emitEvent(
          browser.EventType.ACQUIRE_TOKEN_FAILURE, "", browser.InteractionType.Silent, null,
          { errorMessage: message, claims: privateClaims },
        );
      };
      isolated.getLogger().error(privateError, "");
      act(() => emitFailure(isolated, privateError));
      primary.getLogger().error("ordinary-primary-log", "");
      act(() => emitFailure(primary, "Ordinary sign-in error"));
      expect(screen.getByText("Ordinary sign-in error")).toBeInTheDocument();
      expect(errorLog).toHaveBeenCalledWith(expect.stringContaining("ordinary-primary-log"));
      expect(document.body.textContent).not.toContain(privateError);

      fireEvent.click(screen.getByRole("button", { name: "Cancel check" }));
      act(() => emitFailure(primary, "Another ordinary sign-in error"));
      isolated.getLogger().error(privateError, "");
      act(() => emitFailure(isolated, privateError));
      expect(screen.getByText("Another ordinary sign-in error")).toBeInTheDocument();
      await act(async () => { rejectPending(new Error(privateError)); await pending.catch(() => {}); });
      expect(screen.getByRole("status")).toHaveTextContent("Delegation check cancelled");
      expect(logout).not.toHaveBeenCalled();
      for (const secret of ["private-provider-error", "private-token-marker", "private-policy-marker"]) {
        expect(document.body.textContent).not.toContain(secret);
        expect(JSON.stringify(errorLog.mock.calls)).not.toContain(secret);
        expect(JSON.stringify(warningLog.mock.calls)).not.toContain(secret);
        expect(JSON.stringify(infoLog.mock.calls)).not.toContain(secret);
        expect(JSON.stringify(debugLog.mock.calls)).not.toContain(secret);
        expect(JSON.stringify(generalLog.mock.calls)).not.toContain(secret);
        expect(JSON.stringify(window.sessionStorage)).not.toContain(secret);
        expect(JSON.stringify(window.localStorage)).not.toContain(secret);
      }
    },
    15000,
  );

  it.each([
    ["msal.browser.log.level", "Verbose"],
    ["msal.browser.log.level", "Error"],
    ["msal.browser.log.pii", "TRUE"],
  ])("fails closed when MSAL debug storage may override its logger (%s)", async (key, value) => {
    window.sessionStorage.setItem(key, value);
    vi.spyOn(console, "info").mockImplementation(() => {});
    vi.spyOn(console, "debug").mockImplementation(() => {});
    vi.spyOn(console, "log").mockImplementation(() => {});
    const browser = await import("@azure/msal-browser");
    const auth = await import("@/lib/auth");
    const api = await import("@/lib/api-client");
    vi.mocked(api.resolveApiBaseUrl).mockResolvedValue("https://api.example.test");
    const { DataAgentDelegationCheck } = await import("@/lib/data-agent-delegation");
    const primary = auth.getMsalInstance();
    await cacheAccount(primary);
    const errorLog = vi.spyOn(console, "error").mockImplementation(() => {});
    const initialize = vi.spyOn(browser.PublicClientApplication.prototype, "initialize");
    const silent = vi.spyOn(browser.PublicClientApplication.prototype, "acquireTokenSilent");
    const popup = vi.spyOn(browser.PublicClientApplication.prototype, "acquireTokenPopup");
    const result = await new DataAgentDelegationCheck(new AbortController().signal).start();
    expect(result).toBe("unavailable");
    expect(initialize).not.toHaveBeenCalled();
    expect(silent).not.toHaveBeenCalled();
    expect(popup).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem(key)).toBe(value);
    primary.getLogger().error("ordinary-debug-enabled-error", "");
    expect(errorLog).toHaveBeenCalledWith(expect.stringContaining("ordinary-debug-enabled-error"));
  });
});
