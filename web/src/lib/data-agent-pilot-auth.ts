import {
  type AccountInfo,
  type Configuration,
  LogLevel,
  PublicClientApplication,
} from "@azure/msal-browser";

const clientId = process.env.NEXT_PUBLIC_ENTRA_CLIENT_ID ?? "";
const tenantId = process.env.NEXT_PUBLIC_ENTRA_TENANT_ID ?? "";
const primaryScope = process.env.NEXT_PUBLIC_ENTRA_API_SCOPE ?? "";
const guid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const nonzero = (value: string) => guid.test(value) && value !== "00000000-0000-0000-0000-000000000000";

/** This pilot never uses a development token or a default tenant. */
export const isMsalConfigured = nonzero(clientId) && nonzero(tenantId) && Boolean(primaryScope);
/** The registered SPA client and tenant for the pilot. */
export const msalConfig: Configuration = {
  auth: {
    clientId,
    authority: `https://login.microsoftonline.com/${tenantId}`,
    redirectUri: typeof window === "undefined" ? undefined : window.location.origin,
    postLogoutRedirectUri: typeof window === "undefined" ? undefined : window.location.origin,
  },
  cache: { cacheLocation: "memoryStorage" },
  system: {
    serverTelemetryEnabled: false,
    loggerOptions: { logLevel: LogLevel.Error, piiLoggingEnabled: false, loggerCallback: () => {} },
  },
};
/** Only the configured primary API audience is requested. */
export const apiLoginRequest = { scopes: primaryScope ? [primaryScope] : [] };

let instance: PublicClientApplication | null = null;

/** Reject browser overrides that can enable MSAL console logging. */
export function pilotBrowserSafe(): boolean {
  try {
    return typeof window !== "undefined"
      && !window.sessionStorage.getItem("msal.browser.log.level")
      && window.sessionStorage.getItem("msal.browser.log.pii")?.toLowerCase() !== "true";
  } catch {
    return false;
  }
}

/** Returns the pilot's single MSAL client. */
export function getPilotMsal(): PublicClientApplication {
  instance ??= new PublicClientApplication(msalConfig);
  return instance;
}

/** Refuse to guess between multiple cached accounts. */
export function getActiveAccount(): AccountInfo | null {
  if (!isMsalConfigured) return null;
  const client = getPilotMsal();
  const active = client.getActiveAccount();
  if (active) return active;
  const accounts = client.getAllAccounts();
  return accounts.length === 1 ? accounts[0] : null;
}
