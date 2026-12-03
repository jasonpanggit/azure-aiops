import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiRequest } from "@/lib/api-client";
import { investigateCanonical, investigatePageInsight } from "@/lib/services";
import { ApiError } from "@/lib/types";

const auth = vi.hoisted(() => ({
  getAccessToken: vi.fn().mockResolvedValue("old-token"),
  refreshAccessToken: vi.fn().mockResolvedValue("fresh-token"),
  forceReauthentication: vi.fn(),
  clearReauthenticationAttempt: vi.fn(),
}));
vi.mock("@/lib/auth", () => auth);

function mockFetch(response: { status: number; body: unknown; headers?: Record<string, string> }) {
  global.fetch = vi.fn().mockResolvedValue({
    ok: response.status >= 200 && response.status < 300,
    status: response.status,
    statusText: "",
    headers: {
      get: (key: string) => response.headers?.[key] ?? null,
    },
    json: async () => response.body,
  } as unknown as Response);
}

describe("apiRequest", () => {
  beforeEach(() => {
    auth.getAccessToken.mockResolvedValue("old-token");
    auth.refreshAccessToken.mockResolvedValue("fresh-token");
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.clearAllMocks();
    vi.unstubAllGlobals();
  });

  it("returns the envelope data on success", async () => {
    mockFetch({
      status: 200,
      body: { data: { id: "1" }, evidence: [], scope: {}, knowledge_version: "v1" },
    });
    const envelope = await apiRequest<{ id: string }>("/subscription-connections/1", { anonymous: true });
    expect(envelope.data).toEqual({ id: "1" });
  });

  it("throws a typed ApiError for an error contract response", async () => {
    mockFetch({
      status: 404,
      body: { error: { code: "not_found", message: "no such connection", details: {} } },
      headers: { "X-Correlation-ID": "abc-123" },
    });
    await expect(apiRequest("/subscription-connections/missing", { anonymous: true })).rejects.toMatchObject({
      code: "not_found",
      status: 404,
      correlationId: "abc-123",
    });
  });

  it("marks 501 responses as isNotImplemented", async () => {
    mockFetch({
      status: 501,
      body: {
        error: {
          code: "not_implemented",
          message: "network.topology is not implemented",
          details: { capability: "network.topology", roadmap: "Prompt 16" },
        },
      },
    });
    try {
      await apiRequest("/network/topology", { anonymous: true });
      throw new Error("expected apiRequest to throw");
    } catch (err) {
      expect(err).toBeInstanceOf(ApiError);
      expect((err as ApiError).isNotImplemented).toBe(true);
      expect((err as ApiError).details?.roadmap).toBe("Prompt 16");
    }
  });

  it.each([investigateCanonical, investigatePageInsight])(
    "does not replay an admitted overview POST after a 401",
    async (submit) => {
      const error = { error: { code: "unauthenticated", message: "Unauthorized" } };
      const fetchMock = vi.fn(async (url: string) => {
        if (url === "/api/config") return { ok: true, json: async () => ({}) };
        return {
          ok: false, status: 401, statusText: "Unauthorized",
          headers: { get: (): null => null }, json: async () => error,
          clone: () => ({ json: async () => error }),
        };
      });
      vi.stubGlobal("fetch", fetchMock);
      const request = {
        contract_version: "1" as const,
        question: "Review the overview",
        requested_scope: {},
        request_key: "req-1234567890123-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        snapshot: {
          version: "2" as const,
          page_kind: "resource" as const,
          page_id: "operations-overview",
          coverage: { visible_count: 0, total_count: 0, complete: false },
          freshness: [], selected_entities: [], evidence: [], material_claims: [],
        },
      };
      await expect(submit(request, {})).rejects.toMatchObject({ status: 401 });
      expect(fetchMock.mock.calls.filter(([url]) => url.includes("/copilot/investigations")))
        .toHaveLength(1);
      expect(auth.refreshAccessToken).toHaveBeenCalledOnce();
      expect(auth.forceReauthentication).not.toHaveBeenCalled();
    },
  );

  it.each([
    [investigateCanonical, null],
    [investigateCanonical, "old-token"],
    [investigatePageInsight, null],
    [investigatePageInsight, "old-token"],
  ] as const)(
    "starts normal sign-in on an unrecoverable overview 401 without replaying (%#)",
    async (submit, refreshedToken) => {
      auth.refreshAccessToken.mockResolvedValue(refreshedToken);
      const error = { error: { code: "unauthenticated", message: "Unauthorized" } };
      const fetchMock = vi.fn(async (url: string) => {
        if (url === "/api/config") return { ok: true, json: async () => ({}) };
        return {
          ok: false, status: 401, statusText: "Unauthorized",
          headers: { get: (): null => null }, json: async () => error,
          clone: () => ({ json: async () => error }),
        };
      });
      vi.stubGlobal("fetch", fetchMock);
      await expect(submit({
        contract_version: "1",
        question: "Review the overview",
        requested_scope: {},
        request_key: "req-1234567890123-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        snapshot: {
          version: "2", page_kind: "resource", page_id: "operations-overview",
          coverage: { visible_count: 0, total_count: 0, complete: false },
          freshness: [], selected_entities: [], evidence: [], material_claims: [],
        },
      }, {})).rejects.toMatchObject({ status: 401 });
      expect(fetchMock.mock.calls.filter(([url]) => url.includes("/copilot/investigations")))
        .toHaveLength(1);
      expect(auth.refreshAccessToken).toHaveBeenCalledOnce();
      expect(auth.forceReauthentication).toHaveBeenCalledOnce();
    },
  );

  it("preserves the existing token-refresh retry for inventory investigations", async () => {
    const error = { error: { code: "unauthenticated", message: "Unauthorized" } };
    let attempts = 0;
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/config") return { ok: true, json: async () => ({}) };
      attempts += 1;
      if (attempts === 1) return {
        ok: false, status: 401, statusText: "Unauthorized",
        headers: { get: (): null => null }, json: async () => error,
        clone: () => ({ json: async () => error }),
      };
      return {
        ok: true, status: 200, headers: { get: (): null => null },
        json: async () => ({ data: {}, evidence: [], scope: {} }),
      };
    });
    vi.stubGlobal("fetch", fetchMock);
    await investigateCanonical({
      contract_version: "1",
      question: "Review inventory",
      requested_scope: {},
      snapshot: {
        version: "2", page_kind: "inventory", page_id: "inventory",
        coverage: { visible_count: 0, total_count: 0, complete: false },
        freshness: [], selected_entities: [], evidence: [], material_claims: [],
      },
    }, {});
    expect(attempts).toBe(2);
    expect(auth.refreshAccessToken).toHaveBeenCalledOnce();
  });
});
