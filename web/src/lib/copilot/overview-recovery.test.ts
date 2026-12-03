import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  beginOverviewRequest,
  clearRejectedOverviewRequest,
  finishRejectedOverviewRequest,
  finishOverviewRequest,
  pendingOverviewRequest,
  recoverOverviewRequest,
  sameOverviewScope,
} from "./overview-recovery";
import { ApiError } from "@/lib/types";

const mocks = vi.hoisted(() => ({
  requestReceipt: vi.fn(),
  retainedThread: vi.fn(),
  retainedThreads: vi.fn(),
}));

vi.mock("@/lib/services", () => ({ copilotApi: mocks }));

const threadId = "thr-1234567890abcdef1234567890abcdef";
const scope = { subscription: ["sub-a"] };

function turn(key: string, revision = 1) {
  return {
    question: "What needs attention?",
    request_key: key,
    thread_id: threadId,
    thread_revision: revision,
    mutation_authorized: false,
    observation_status: "historical",
    tool_results: [],
    citations: [],
  };
}

describe("overview request recovery", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
  });

  it("persists an opaque key before dispatch and refuses another unresolved request", () => {
    const pending = beginOverviewRequest(scope, "drawer");
    expect(pending.requestKey).toMatch(/^req-[0-9]{13}-[a-f0-9]{32}$/);
    expect(pendingOverviewRequest()).toEqual(pending);
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending"))
      .not.toContain("What needs attention");
    expect(() => beginOverviewRequest(scope, "insight")).toThrow(/unresolved/);
  });

  it("never clears a key for a mismatched request or thread revision", () => {
    const pending = beginOverviewRequest(scope, "drawer", { threadId, threadRevision: 3 });
    expect(() => finishOverviewRequest(pending, turn(pending.requestKey, 3))).toThrow(/exact/);
    expect(() => finishOverviewRequest(pending, turn("req-0000000000000-00000000000000000000000000000000", 4)))
      .toThrow(/exact/);
    expect(pendingOverviewRequest()).toEqual(pending);
    finishOverviewRequest(pending, turn(pending.requestKey, 4));
    expect(pendingOverviewRequest()).toBeNull();
  });

  it.each([
    [400, "invalid_request"],
    [403, "forbidden"],
    [404, "not_found"],
    [409, "conflict"],
  ] as const)("clears the exact key for a fenced %i rejection", (status, code) => {
    const pending = beginOverviewRequest(scope, "drawer");
    const error = new ApiError(status, code, "Rejected", {
      request_key: pending.requestKey,
      admission_status: "rejected_before_admission",
    });
    expect(clearRejectedOverviewRequest(pending, error)).toBe(true);
    expect(pendingOverviewRequest()).toBeNull();
  });

  it("preserves pending keys for incorrect, unauthenticated, and ambiguous signals", () => {
    const pending = beginOverviewRequest(scope, "insight");
    const signal = {
      request_key: pending.requestKey,
      admission_status: "rejected_before_admission",
    };
    const errors = [
      new ApiError(400, "invalid_request", "Wrong key", {
        ...signal,
        request_key: "req-0000000000000-00000000000000000000000000000000",
      }),
      new ApiError(409, "conflict", "Outcome unknown", { request_key: pending.requestKey }),
      new ApiError(400, "invalid_request", "Wrong status", {
        ...signal,
        admission_status: "accepted_outcome_unconfirmed",
      }),
      new ApiError(401, "unauthenticated", "Sign in", signal),
      new ApiError(503, "provider_unavailable", "Unavailable", signal),
      new ApiError(0, "unknown", "Network request failed"),
      new Error("Timeout"),
    ];
    for (const error of errors) {
      expect(clearRejectedOverviewRequest(pending, error)).toBe(false);
      expect(pendingOverviewRequest()).toEqual(pending);
    }
  });

  it("does not remove a newer pending key when an earlier rejection arrives", () => {
    const earlier = beginOverviewRequest(scope, "drawer");
    finishOverviewRequest(earlier, turn(earlier.requestKey));
    const current = beginOverviewRequest(scope, "insight");
    const error = new ApiError(409, "conflict", "Stale", {
      request_key: earlier.requestKey,
      admission_status: "rejected_before_admission",
    });
    expect(clearRejectedOverviewRequest(earlier, error)).toBe(false);
    expect(pendingOverviewRequest()).toEqual(current);
  });

  it("leaves a key pending when a rejected-key removal fails", () => {
    const pending = beginOverviewRequest(scope, "drawer");
    const error = new ApiError(400, "invalid_request", "Rejected", {
      request_key: pending.requestKey,
      admission_status: "rejected_before_admission",
    });
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => { throw new Error("blocked"); });
    expect(clearRejectedOverviewRequest(pending, error)).toBe(false);
    expect(pendingOverviewRequest()).toEqual(pending);
  });

  it("keeps a pending key when its receipt is missing", async () => {
    const pending = beginOverviewRequest(scope, "drawer");
    mocks.requestReceipt.mockRejectedValue(new ApiError(404, "not_found", "Receipt not found"));
    expect(await recoverOverviewRequest(pending)).toBeNull();
    expect(pendingOverviewRequest()).toEqual(pending);
  });

  it("verifies a durable rejection without clearing or reading history until finished", async () => {
    const pending = beginOverviewRequest(scope, "drawer");
    const receipt = {
      request_key: pending.requestKey,
      status: "rejected_before_admission",
      durability: "durable",
      thread_id: "",
      thread_revision: 0,
    };
    mocks.requestReceipt.mockResolvedValue({ data: receipt });

    const outcome = await recoverOverviewRequest(pending);
    expect(outcome).toEqual(receipt);
    expect(mocks.requestReceipt).toHaveBeenCalledWith(pending.requestKey, scope);
    expect(mocks.retainedThread).not.toHaveBeenCalled();
    expect(mocks.retainedThreads).not.toHaveBeenCalled();
    expect(pendingOverviewRequest()).toEqual(pending);
    finishRejectedOverviewRequest(pending, outcome);
    expect(pendingOverviewRequest()).toBeNull();
  });

  it.each([
    ["another key", { request_key: "req-0000000000000-00000000000000000000000000000000" }],
    ["non-durable storage", { durability: "unknown" }],
    ["a claimed retained turn", { thread_id: threadId, thread_revision: 1 }],
  ])("keeps the key for a rejection receipt with %s", async (_description, overrides) => {
    const pending = beginOverviewRequest(scope, "drawer");
    const receipt = {
      request_key: pending.requestKey,
      status: "rejected_before_admission",
      durability: "durable",
      thread_id: "",
      thread_revision: 0,
      ...overrides,
    };
    mocks.requestReceipt.mockResolvedValue({ data: receipt });
    await expect(recoverOverviewRequest(pending)).rejects.toThrow(/receipt/);
    expect(() => finishRejectedOverviewRequest(pending, receipt)).toThrow(/receipt/);
    expect(pendingOverviewRequest()).toEqual(pending);
  });

  it("keeps an accepted key pending when no exact retained turn is found", async () => {
    const pending = beginOverviewRequest(scope, "insight");
    mocks.requestReceipt.mockResolvedValue({
      data: {
        request_key: pending.requestKey,
        status: "accepted_outcome_unconfirmed",
        durability: "durable",
        thread_id: "",
        thread_revision: 0,
      },
    });
    mocks.retainedThreads.mockResolvedValue({ data: { threads: [], has_more: false } });
    expect(await recoverOverviewRequest(pending)).toBeNull();
    expect(pendingOverviewRequest()).toEqual(pending);
  });

  it("does not clear a newer key when an earlier rejection receipt arrives", async () => {
    const earlier = beginOverviewRequest(scope, "drawer");
    let resolveReceipt: ((value: unknown) => void) | undefined;
    mocks.requestReceipt.mockReturnValue(new Promise((resolve) => { resolveReceipt = resolve; }));
    const inspection = recoverOverviewRequest(earlier);
    expect(clearRejectedOverviewRequest(earlier, new ApiError(400, "invalid_request", "Rejected", {
      request_key: earlier.requestKey,
      admission_status: "rejected_before_admission",
    }))).toBe(true);
    const current = beginOverviewRequest(scope, "insight");
    expect(current.requestKey).not.toBe(earlier.requestKey);
    resolveReceipt?.({
      data: {
        request_key: earlier.requestKey,
        status: "rejected_before_admission",
        durability: "durable",
        thread_id: "",
        thread_revision: 0,
      },
    });
    const outcome = await inspection;
    expect(() => finishRejectedOverviewRequest(earlier, outcome)).toThrow(/pending request changed/i);
    expect(pendingOverviewRequest()).toEqual(current);
  });

  it.each([
    ["scope", { scope: { subscription: ["sub-b"] } }],
    ["surface", { surface: "insight" }],
    ["continuity", { threadId, expectedRevision: 1 }],
  ])("does not clear a pending request whose %s changed during inspection", async (_label, change) => {
    const pending = beginOverviewRequest(scope, "drawer");
    const receipt = {
      request_key: pending.requestKey,
      status: "rejected_before_admission",
      durability: "durable",
      thread_id: "",
      thread_revision: 0,
    };
    mocks.requestReceipt.mockResolvedValue({ data: receipt });
    const outcome = await recoverOverviewRequest(pending);
    const changed = { ...pending, ...change };
    window.sessionStorage.setItem("aiops.copilot.overview.pending", JSON.stringify(changed));
    expect(() => finishRejectedOverviewRequest(pending, outcome)).toThrow(/pending request changed/i);
    expect(pendingOverviewRequest()).toEqual(changed);
  });

  it("keeps a verified rejection pending when storage removal fails", async () => {
    const pending = beginOverviewRequest(scope, "drawer");
    const receipt = {
      request_key: pending.requestKey,
      status: "rejected_before_admission",
      durability: "durable",
      thread_id: "",
      thread_revision: 0,
    };
    mocks.requestReceipt.mockResolvedValue({ data: receipt });
    const outcome = await recoverOverviewRequest(pending);
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => { throw new Error("blocked"); });
    expect(() => finishRejectedOverviewRequest(pending, outcome)).toThrow(/storage/);
    expect(pendingOverviewRequest()).toEqual(pending);
  });

  it("recovers a completed receipt only through its exact historical revision", async () => {
    const pending = beginOverviewRequest(scope, "drawer", { threadId, threadRevision: 2 });
    mocks.requestReceipt.mockResolvedValue({
      data: {
        request_key: pending.requestKey,
        status: "completed",
        durability: "durable",
        thread_id: threadId,
        thread_revision: 3,
      },
    });
    mocks.retainedThread.mockResolvedValue({
      data: {
        thread_id: threadId,
        thread_revision: 3,
        continuation_scope_match: true,
        turns: [turn(pending.requestKey, 3)],
      },
    });
    const result = await recoverOverviewRequest(pending);
    expect(result?.request_key).toBe(pending.requestKey);
    expect(mocks.retainedThread).toHaveBeenCalledWith(threadId, 3, scope);
    expect(pendingOverviewRequest()).toEqual(pending);
    finishOverviewRequest(pending, result);
    expect(pendingOverviewRequest()).toBeNull();
  });

  it("keeps a completed receipt pending when its exact history is missing", async () => {
    const pending = beginOverviewRequest(scope, "drawer");
    mocks.requestReceipt.mockResolvedValue({
      data: {
        request_key: pending.requestKey,
        status: "completed",
        durability: "durable",
        thread_id: threadId,
        thread_revision: 1,
      },
    });
    mocks.retainedThread.mockRejectedValue(new ApiError(404, "not_found", "History missing"));
    expect(await recoverOverviewRequest(pending)).toBeNull();
    expect(pendingOverviewRequest()).toEqual(pending);
  });

  it("does not substitute a newer or mismatched retained result", async () => {
    const pending = beginOverviewRequest(scope, "drawer", { threadId, threadRevision: 2 });
    mocks.requestReceipt.mockResolvedValue({
      data: {
        request_key: pending.requestKey,
        status: "completed",
        durability: "durable",
        thread_id: threadId,
        thread_revision: 3,
      },
    });
    mocks.retainedThread.mockResolvedValue({
      data: {
        thread_id: threadId,
        thread_revision: 4,
        continuation_scope_match: true,
        turns: [turn(pending.requestKey, 3)],
      },
    });
    await expect(recoverOverviewRequest(pending)).rejects.toThrow(/revision and scope/);
    expect(pendingOverviewRequest()).toEqual(pending);
  });

  it("finds an unconfirmed continuation only at its exact next revision", async () => {
    const pending = beginOverviewRequest(scope, "drawer", { threadId, threadRevision: 3 });
    mocks.requestReceipt.mockResolvedValue({
      data: {
        request_key: pending.requestKey,
        status: "accepted_outcome_unconfirmed",
        durability: "durable",
        thread_id: "",
        thread_revision: 0,
      },
    });
    mocks.retainedThread.mockResolvedValue({
      data: {
        thread_id: threadId,
        thread_revision: 4,
        continuation_scope_match: true,
        turns: [turn(pending.requestKey, 4)],
      },
    });
    expect(await recoverOverviewRequest(pending)).toMatchObject({
      request_key: pending.requestKey, thread_id: threadId, thread_revision: 4,
    });
    expect(mocks.retainedThread).toHaveBeenCalledWith(threadId, 4, scope);
    expect(mocks.retainedThreads).not.toHaveBeenCalled();
    expect(pendingOverviewRequest()).toEqual(pending);
  });

  it("checks bounded history for an unconfirmed first request without redispatch", async () => {
    const pending = beginOverviewRequest(scope, "insight");
    mocks.requestReceipt.mockResolvedValue({
      data: {
        request_key: pending.requestKey,
        status: "accepted_outcome_unconfirmed",
        durability: "durable",
        thread_id: "",
        thread_revision: 0,
      },
    });
    mocks.retainedThreads.mockResolvedValue({
      data: {
        threads: Array.from({ length: 20 }, (_, index) => ({
          thread_id: `thr-${index.toString(16).padStart(32, "0")}`,
          thread_revision: 1,
        })),
        has_more: true,
      },
    });
    mocks.retainedThread.mockImplementation(async (id: string) => ({
      data: {
        thread_id: id,
        thread_revision: 1,
        continuation_scope_match: true,
        turns: [],
      },
    }));
    expect(await recoverOverviewRequest(pending)).toBeNull();
    expect(mocks.retainedThread).toHaveBeenCalledTimes(16);
    expect(pendingOverviewRequest()).toEqual(pending);
    expect(() => beginOverviewRequest(scope, "insight")).toThrow(/unresolved/);
  });

  it("fails closed when recovery storage is unavailable or corrupt", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
    expect(() => beginOverviewRequest(scope, "drawer")).toThrow(/no request was sent/);
    vi.restoreAllMocks();
    window.sessionStorage.setItem("aiops.copilot.overview.pending", "{bad");
    expect(() => beginOverviewRequest(scope, "drawer")).toThrow(/invalid/);
    expect(window.sessionStorage.getItem("aiops.copilot.overview.pending")).toBe("{bad");
  });

  it("only displays recovered data in the original UI scope", () => {
    expect(sameOverviewScope(scope, { subscription: ["SUB-A"] })).toBe(true);
    expect(sameOverviewScope(scope, { subscription: ["sub-b"] })).toBe(false);
    expect(sameOverviewScope({}, { subscription: ["  "] })).toBe(true);
  });
});
