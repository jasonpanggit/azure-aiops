import {
  type AccountInfo,
  type AuthenticationResult,
  InteractionRequiredAuthError,
  LogLevel,
  type PopupRequest,
  PublicClientApplication,
  type SilentRequest,
} from "@azure/msal-browser";
import {
  apiLoginRequest,
  getActiveAccount,
  isMsalConfigured,
  msalConfig,
} from "./auth";
import { resolveApiBaseUrl } from "./api-client";
import { delegationClaimsFromChallenge, mergeDelegationTokenClaims } from "./data-agent-claims";
import { scopeToSearchParams, type ScopeSelection } from "./scope";

const INITIAL_CLAIMS = '{"access_token":{"xms_cc":{"values":["cp1"]}}}';
const ENDPOINT_PATH = "/api/v1/fabric-data-agent/delegation-check";
const QUERY_PATH = "/api/v1/fabric-data-agent/query";
const GUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const ZERO_GUID = "00000000-0000-0000-0000-000000000000";
const MAX_INTERACTIVE_ATTEMPTS = 3;
let diagnosticInstance: PublicClientApplication | null = null;

/** Result of the delegation diagnostic, never an assertion of agent readiness. */
export type DelegationCheckStatus = "passed" | "denied" | "unavailable" | "interaction" | "cancelled";

/** A direct Fabric query and the user's selected application scope. */
export interface DataAgentQuery {
  question: string;
  scope: ScopeSelection;
}

/** Unverified output returned by the Fabric Data Agent. */
export interface DataAgentAnswer {
  text: string;
  warnings: string[];
}

type TokenStage = "primary" | "dedicated";
type TokenResult = { token: string } | { status: DelegationCheckStatus };

function applicationId(value: string | undefined): string | null {
  if (!value || !new RegExp(`^${GUID}$`, "i").test(value)) return null;
  const normalized = value.toLowerCase();
  return normalized === ZERO_GUID ? null : normalized;
}

function scopeApplication(value: string | undefined, canonical: boolean): string | null {
  if (!value || value.length > 256) return null;
  const expression = new RegExp(
    `^(?:api://)?(${GUID})/([\\x21\\x23-\\x5b\\x5d-\\x7e]{1,120})$`,
    canonical ? "" : "i",
  );
  const match = expression.exec(value);
  if (!match || match[2].startsWith(".")) return null;
  return applicationId(match[1]);
}

function dataAgentEndpoint(base: string, query: DataAgentQuery | null): string | null {
  try {
    const url = new URL(base);
    if (url.username || url.password || url.search || url.hash || url.pathname !== "/") return null;
    const loopback = url.hostname === "localhost" || url.hostname === "[::1]" || /^127(?:\.\d{1,3}){3}$/.test(url.hostname);
    if (url.protocol !== "https:" && !(url.protocol === "http:" && loopback)) return null;
    const endpoint = new URL(query ? QUERY_PATH : ENDPOINT_PATH, url.origin);
    if (query) endpoint.search = scopeToSearchParams(query.scope).toString();
    return endpoint.href;
  } catch {
    return null;
  }
}

function queryAnswer(value: unknown): DataAgentAnswer | null {
  if (!value || typeof value !== "object" || !("data" in value) || !("warnings" in value)) return null;
  const { data, warnings } = value;
  if (!data || typeof data !== "object" || !("answer" in data) || !("source" in data)) return null;
  if (
    data.source !== "Fabric Data Agent"
    || typeof data.answer !== "string"
    || !data.answer.trim()
    || data.answer.length > 8 * 1024 * 1024
    || !Array.isArray(warnings)
    || warnings.length > 8
    || !warnings.every((warning) => typeof warning === "string" && warning.length <= 1024)
  ) return null;
  return { text: data.answer, warnings };
}

function sameAccount(left: AccountInfo | null, right: AccountInfo | null): boolean {
  if (!left || !right) return false;
  return (["homeAccountId", "localAccountId", "tenantId", "environment"] as const).every((key) => (
    typeof left[key] === "string" && left[key].length > 0
    && typeof right[key] === "string" && left[key].toLowerCase() === right[key].toLowerCase()
  ));
}

function validAccessToken(value: string): boolean {
  return typeof value === "string" && value.length > 0 && value.length <= 32768 && /^[A-Za-z0-9._~-]+$/.test(value);
}

function diagnosticClient(): PublicClientApplication | null {
  try {
    // MSAL can replace the configured logger with a console logger via these debug keys.
    if (
      typeof window === "undefined"
      || window.sessionStorage.getItem("msal.browser.log.level")
      || window.sessionStorage.getItem("msal.browser.log.pii")?.toLowerCase() === "true"
    ) return null;
  } catch {
    return null;
  }
  if (!diagnosticInstance) {
    diagnosticInstance = new PublicClientApplication({
      ...msalConfig,
      auth: { ...msalConfig.auth },
      cache: { ...msalConfig.cache },
      system: {
        ...msalConfig.system,
        serverTelemetryEnabled: false,
        loggerOptions: {
          ...msalConfig.system?.loggerOptions,
          logLevel: LogLevel.Error,
          piiLoggingEnabled: false,
          loggerCallback: () => {},
        },
      },
    });
  }
  return diagnosticInstance;
}

/** Whether the optional public setup value enables the browser diagnostic. */
export function isDataAgentDelegationConfigured(): boolean {
  return Boolean(process.env.NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE);
}

/**
 * One user-initiated delegation check or query. Its challenge and account stay
 * in memory; it never invokes the generic API client's logout or retry logic.
 */
export class DataAgentDelegationCheck {
  private readonly signal: AbortSignal;
  private readonly query: DataAgentQuery | null;
  private answer: DataAgentAnswer | null = null;
  private instance: PublicClientApplication | null = null;
  private account: AccountInfo | null = null;
  private endpoint = "";
  private tenant = "";
  private scope = "";
  private claims = INITIAL_CLAIMS;
  private primaryClaims: string | null = null;
  private providerClaimsReceived = false;
  private challenged = false;
  private pending: TokenStage | null = null;
  private interactiveAttempts = 0;
  private busy = false;
  private started = false;
  private closed = false;

  constructor(signal: AbortSignal, query: DataAgentQuery | null = null) {
    this.signal = signal;
    this.query = query;
  }

  /** Begin silently; no API call is made until both user assertions are available. */
  async start(): Promise<DelegationCheckStatus> {
    if (this.started || this.closed || this.signal.aborted) return this.cancelledOrUnavailable();
    this.started = true;
    this.busy = true;
    try {
      const dedicatedScope = process.env.NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE;
      const primaryScope = process.env.NEXT_PUBLIC_ENTRA_API_SCOPE;
      const dedicated = scopeApplication(dedicatedScope, true);
      const primary = scopeApplication(primaryScope, false);
      const client = applicationId(process.env.NEXT_PUBLIC_ENTRA_CLIENT_ID);
      const tenant = applicationId(process.env.NEXT_PUBLIC_ENTRA_TENANT_ID);
      if (
        !isMsalConfigured || !dedicatedScope || !dedicated || !primary || !client || !tenant
        || dedicated === primary || dedicated === client
        || apiLoginRequest.scopes.length !== 1 || apiLoginRequest.scopes[0] !== primaryScope
      ) return "unavailable";
      this.tenant = tenant;
      this.scope = dedicatedScope;
      const activeAccount = getActiveAccount();
      this.account = activeAccount ? { ...activeAccount } : null;
      if (!sameAccount(this.account, this.account) || this.account?.tenantId.toLowerCase() !== tenant) {
        return "unavailable";
      }
      const endpoint = dataAgentEndpoint(await resolveApiBaseUrl(), this.query);
      if (this.cancelled()) return "cancelled";
      if (!endpoint || !this.currentAccountMatches()) return "unavailable";
      this.endpoint = endpoint;
      this.instance = diagnosticClient();
      if (!this.instance) return "unavailable";
      await this.instance.initialize();
      if (this.cancelled()) return "cancelled";
      if (!this.currentAccountMatches()) return "unavailable";
      return await this.attempt();
    } catch {
      return this.cancelledOrUnavailable();
    } finally {
      this.busy = false;
    }
  }

  /**
   * Continue a requested interaction. Call directly from a click handler so
   * MSAL opens its popup under the user's gesture, never automatically.
   */
  continueWithPopup(): Promise<DelegationCheckStatus> {
    if (this.busy || !this.pending || !this.instance || this.cancelled() || !this.currentAccountMatches()) {
      return Promise.resolve(this.cancelledOrUnavailable());
    }
    if (this.interactiveAttempts >= MAX_INTERACTIVE_ATTEMPTS) return Promise.resolve("unavailable");
    const stage = this.pending;
    this.pending = null;
    this.busy = true;
    this.interactiveAttempts += 1;
    const request: PopupRequest = stage === "primary"
      ? { ...apiLoginRequest, account: this.account!, ...(this.primaryClaims ? { claims: this.primaryClaims } : {}) }
      : { scopes: [this.scope], account: this.account!, claims: this.claims };
    try {
      return this.resumeAfterPopup(stage, this.instance.acquireTokenPopup(request));
    } catch {
      this.busy = false;
      return Promise.resolve(this.cancelledOrUnavailable());
    }
  }

  /** Retrieve and clear a completed query's answer. */
  takeAnswer(): DataAgentAnswer | null {
    const answer = this.answer;
    this.answer = null;
    return answer;
  }

  /** Drop retained challenge, answer, and account references when finished. */
  dispose(): void {
    this.closed = true;
    this.pending = null;
    this.claims = "";
    this.primaryClaims = null;
    this.account = null;
    this.instance = null;
    this.answer = null;
  }

  private cancelled(): boolean {
    return this.closed || this.signal.aborted;
  }

  private cancelledOrUnavailable(): DelegationCheckStatus {
    return this.cancelled() ? "cancelled" : "unavailable";
  }

  private currentAccountMatches(): boolean {
    try {
      return !this.cancelled() && sameAccount(this.account, getActiveAccount());
    } catch {
      return false;
    }
  }

  private tokenFrom(result: AuthenticationResult): string | null {
    return this.currentAccountMatches() && sameAccount(this.account, result.account) && validAccessToken(result.accessToken)
      ? result.accessToken
      : null;
  }

  private async silentToken(stage: TokenStage): Promise<TokenResult> {
    if (!this.instance || !this.account || !this.currentAccountMatches()) {
      return { status: this.cancelledOrUnavailable() };
    }
    const request: SilentRequest = stage === "primary"
      ? { ...apiLoginRequest, account: this.account, ...(this.primaryClaims ? { claims: this.primaryClaims, forceRefresh: true } : {}) }
      : { scopes: [this.scope], account: this.account, claims: this.claims, forceRefresh: this.challenged };
    try {
      const result = await this.instance.acquireTokenSilent(request);
      const token = this.tokenFrom(result);
      return token ? { token } : { status: this.cancelledOrUnavailable() };
    } catch (error) {
      if (this.cancelled()) return { status: "cancelled" };
      if (error instanceof InteractionRequiredAuthError && this.currentAccountMatches() && this.interactiveAttempts < MAX_INTERACTIVE_ATTEMPTS) {
        if (error.claims !== undefined && error.claims !== "") {
          if (typeof error.claims !== "string") return { status: "unavailable" };
          const merged = mergeDelegationTokenClaims(
            stage === "dedicated" ? this.claims : this.primaryClaims,
            error.claims,
            stage === "dedicated",
            stage === "dedicated" && !this.providerClaimsReceived,
          );
          if (!merged) return { status: "unavailable" };
          if (stage === "dedicated") {
            this.claims = merged;
            this.providerClaimsReceived = true;
          } else this.primaryClaims = merged;
        }
        this.pending = stage;
        return { status: "interaction" };
      }
      return { status: "unavailable" };
    }
  }

  private async resumeAfterPopup(stage: TokenStage, popup: Promise<AuthenticationResult>): Promise<DelegationCheckStatus> {
    try {
      const result = await popup;
      const token = this.tokenFrom(result);
      if (!token) return this.cancelledOrUnavailable();
      return await this.attempt(stage === "primary" ? token : undefined, stage === "dedicated" ? token : undefined);
    } catch {
      return this.cancelledOrUnavailable();
    } finally {
      this.busy = false;
    }
  }

  private async attempt(primary?: string, dedicated?: string): Promise<DelegationCheckStatus> {
    if (!primary) {
      const result = await this.silentToken("primary");
      if ("status" in result) return result.status;
      primary = result.token;
    }
    if (!dedicated) {
      const result = await this.silentToken("dedicated");
      if ("status" in result) return result.status;
      dedicated = result.token;
    }
    if (!this.currentAccountMatches()) return this.cancelledOrUnavailable();

    let response: Response;
    try {
      response = await fetch(this.endpoint, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${primary}`,
          "X-AIops-Data-Agent-Authorization": `Bearer ${dedicated}`,
          ...(this.query ? { "Content-Type": "application/json" } : {}),
        },
        ...(this.query ? { body: JSON.stringify({ question: this.query.question }) } : {}),
        credentials: "omit",
        cache: "no-store",
        redirect: "error",
        referrerPolicy: "no-referrer",
        signal: this.signal,
      });
    } catch {
      return this.cancelledOrUnavailable();
    }
    if (!this.currentAccountMatches()) return this.cancelledOrUnavailable();
    if (response.redirected || response.type === "opaqueredirect" || response.url !== this.endpoint) return "unavailable";
    if (!this.query && response.status === 204) return "passed";
    if (this.query && response.status === 200) {
      try {
        const answer = queryAnswer(await response.json());
        if (!this.currentAccountMatches()) return this.cancelledOrUnavailable();
        if (!answer) return "unavailable";
        this.answer = answer;
        return "passed";
      } catch {
        return this.cancelledOrUnavailable();
      }
    }
    if (response.status === 403) return "denied";
    if (response.status !== 401 || this.challenged) return "unavailable";
    const claims = delegationClaimsFromChallenge(response.headers.get("WWW-Authenticate"), this.tenant);
    if (!claims) return "unavailable";
    const merged = mergeDelegationTokenClaims(this.claims, claims, true, !this.providerClaimsReceived);
    if (!merged) return "unavailable";
    this.challenged = true;
    this.claims = merged;
    this.providerClaimsReceived = true;
    return this.attempt(primary);
  }
}
