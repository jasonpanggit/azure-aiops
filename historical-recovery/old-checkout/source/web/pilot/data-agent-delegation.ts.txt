import {
  type AccountInfo,
  type AuthenticationResult,
  InteractionRequiredAuthError,
  type PopupRequest,
  type PublicClientApplication,
  type SilentRequest,
} from "@azure/msal-browser";
import {
  apiLoginRequest,
  getActiveAccount,
  getPilotMsal,
  isMsalConfigured,
  pilotBrowserSafe,
} from "../src/lib/data-agent-pilot-auth";
import { mergeDelegationTokenClaims } from "../src/lib/data-agent-claims";
import { validDedicatedApiBase } from "./config.mjs";

const INITIAL_CLAIMS = '{"access_token":{"xms_cc":{"values":["cp1"]}}}';
const QUERY_PATH = "/api/v1/fabric-data-agent/query";
const GUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const ZERO_GUID = "00000000-0000-0000-0000-000000000000";
const MAX_INTERACTIVE_ATTEMPTS = 3;

/** The only question allowed in the isolated pilot. */
export const PILOT_QUESTION = "How many rows are in the ontology_entities table in the current context lakehouse?";

/** Result of token preparation or the single pilot query. */
export type DelegationCheckStatus = "prepared" | "passed" | "denied" | "unavailable" | "interaction" | "cancelled";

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

function dataAgentEndpoint(base: string | undefined): string | null {
  return validDedicatedApiBase(base) ? new URL(QUERY_PATH, base).href : null;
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
  return pilotBrowserSafe() ? getPilotMsal() : null;
}

/** Prepare both user assertions separately from the one permitted query. */
export class DataAgentDelegationCheck {
  private readonly signal: AbortSignal;
  private answer: DataAgentAnswer | null = null;
  private primaryToken: string | null = null;
  private dedicatedToken: string | null = null;
  private instance: PublicClientApplication | null = null;
  private account: AccountInfo | null = null;
  private endpoint = "";
  private scope = "";
  private claims = INITIAL_CLAIMS;
  private primaryClaims: string | null = null;
  private providerClaimsReceived = false;
  private pending: TokenStage | null = null;
  private interactiveAttempts = 0;
  private busy = false;
  private started = false;
  private submitted = false;
  private closed = false;

  constructor(signal: AbortSignal) {
    this.signal = signal;
  }

  /** Prepare assertions without sending a query. */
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
      this.scope = dedicatedScope;
      const activeAccount = getActiveAccount();
      this.account = activeAccount ? { ...activeAccount } : null;
      if (!sameAccount(this.account, this.account) || this.account?.tenantId.toLowerCase() !== tenant) {
        return "unavailable";
      }
      const endpoint = dataAgentEndpoint(process.env.NEXT_PUBLIC_DATA_AGENT_API_BASE_URL);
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
    if (this.busy || this.submitted || !this.pending || !this.instance || this.cancelled() || !this.currentAccountMatches()) {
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

  /** Submit the fixed question once; failures and claims challenges are not retried. */
  async submit(): Promise<DelegationCheckStatus> {
    if (this.busy || this.submitted || this.cancelled()) return this.cancelledOrUnavailable();
    this.submitted = true;
    this.busy = true;
    const primary = this.primaryToken;
    const dedicated = this.dedicatedToken;
    this.primaryToken = null;
    this.dedicatedToken = null;
    try {
      if (!primary || !dedicated || !this.currentAccountMatches()) return this.cancelledOrUnavailable();
      const response = await fetch(this.endpoint, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${primary}`,
          "X-AIops-Data-Agent-Authorization": `Bearer ${dedicated}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ question: PILOT_QUESTION }),
        credentials: "omit",
        cache: "no-store",
        redirect: "error",
        referrerPolicy: "no-referrer",
        signal: this.signal,
      });
      if (!this.currentAccountMatches()) return this.cancelledOrUnavailable();
      if (response.redirected || response.type === "opaqueredirect" || response.url !== this.endpoint) return "unavailable";
      if (response.status === 403) return "denied";
      if (response.status !== 200) return "unavailable";
      const answer = queryAnswer(await response.json());
      if (!this.currentAccountMatches()) return this.cancelledOrUnavailable();
      if (!answer) return "unavailable";
      this.answer = answer;
      return "passed";
    } catch {
      return this.cancelledOrUnavailable();
    } finally {
      this.busy = false;
    }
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
    this.primaryToken = null;
    this.dedicatedToken = null;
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
      : { scopes: [this.scope], account: this.account, claims: this.claims };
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
    this.primaryToken = primary;
    this.dedicatedToken = dedicated;
    return "prepared";
  }
}
