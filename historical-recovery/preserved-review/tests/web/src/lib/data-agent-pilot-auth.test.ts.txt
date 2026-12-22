import { beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ active: vi.fn(), accounts: vi.fn() }));
vi.mock("@azure/msal-browser", () => ({
  LogLevel: { Error: 0 },
  PublicClientApplication: class {
    getActiveAccount = mocks.active;
    getAllAccounts = mocks.accounts;
  },
}));

beforeEach(() => {
  vi.resetModules();
  vi.clearAllMocks();
  vi.stubEnv("NEXT_PUBLIC_ENTRA_CLIENT_ID", "33333333-3333-3333-3333-333333333333");
  vi.stubEnv("NEXT_PUBLIC_ENTRA_TENANT_ID", "22222222-2222-2222-2222-222222222222");
  vi.stubEnv("NEXT_PUBLIC_ENTRA_API_SCOPE", "api://44444444-4444-4444-4444-444444444444/read");
  window.sessionStorage.clear();
});

it("uses in-memory tokens and refuses to guess between multiple accounts", async () => {
  const auth = await import("./data-agent-pilot-auth");
  expect(auth.msalConfig.cache?.cacheLocation).toBe("memoryStorage");
  mocks.active.mockReturnValue(null);
  mocks.accounts.mockReturnValue([{ homeAccountId: "one" }, { homeAccountId: "two" }]);
  expect(auth.getActiveAccount()).toBeNull();
  mocks.accounts.mockReturnValue([{ homeAccountId: "one" }]);
  expect(auth.getActiveAccount()?.homeAccountId).toBe("one");
});

it("fails closed if MSAL logging has been overridden", async () => {
  const auth = await import("./data-agent-pilot-auth");
  expect(auth.pilotBrowserSafe()).toBe(true);
  window.sessionStorage.setItem("msal.browser.log.level", "Trace");
  expect(auth.pilotBrowserSafe()).toBe(false);
  window.sessionStorage.clear();
  window.sessionStorage.setItem("msal.browser.log.pii", "true");
  expect(auth.pilotBrowserSafe()).toBe(false);
});
