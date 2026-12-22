"use client";

import { useEffect, useState } from "react";
import { SCOPE_DIMENSIONS, type ScopeSelection } from "@/lib/scope";
import { copilotApi } from "@/lib/services";
import {
  ApiError,
  type CanonicalCopilotResult,
  type CopilotRequestReceipt,
} from "@/lib/types";

const STORAGE_KEY = "aiops.copilot.overview.pending";
const CHANGE_EVENT = "aiops-copilot-overview-pending";
const KEY = /^req-[0-9]{13}-[a-f0-9]{32}$/;
const THREAD = /^thr-[a-f0-9]{32}$/;
const MAX_HISTORY_CANDIDATES = 16;

/** Untrusted same-tab recovery metadata; it never grants access to a result. */
export interface PendingOverviewRequest {
  requestKey: string;
  scope: ScopeSelection;
  surface: "drawer" | "insight";
  threadId: string | null;
  expectedRevision: number | null;
}

/** A server-returned turn that has passed exact key and revision checks. */
export type RecoveredOverviewTurn = CanonicalCopilotResult & { question: string };

/** A durable receipt proving that this request was fenced before admission. */
export type RecoveredOverviewRejection = CopilotRequestReceipt & {
  status: "rejected_before_admission";
  thread_id: "";
  thread_revision: 0;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function storage(): Storage {
  if (typeof window === "undefined") throw new Error("Request recovery storage is unavailable.");
  try {
    return window.sessionStorage;
  } catch {
    throw new Error("Request recovery storage is unavailable.");
  }
}

function parsePending(raw: string): PendingOverviewRequest {
  if (raw.length > 16_384) throw new Error("Request recovery metadata is invalid.");
  const parsed: unknown = JSON.parse(raw);
  if (!isRecord(parsed) || !isRecord(parsed.scope)) {
    throw new Error("Request recovery metadata is invalid.");
  }
  const dimensions = new Set<string>(SCOPE_DIMENSIONS);
  if (
    typeof parsed.requestKey !== "string"
    || !KEY.test(parsed.requestKey)
    || (parsed.surface !== "drawer" && parsed.surface !== "insight")
    || !Object.entries(parsed.scope).every(([key, values]) =>
      dimensions.has(key)
      && Array.isArray(values)
      && values.length <= 100
      && values.every((value) => typeof value === "string" && value.length <= 512))
    || !(
      (parsed.threadId === null && parsed.expectedRevision === null)
      || (
        typeof parsed.threadId === "string"
        && THREAD.test(parsed.threadId)
        && typeof parsed.expectedRevision === "number"
        && Number.isSafeInteger(parsed.expectedRevision)
        && parsed.expectedRevision >= 1
      )
    )
  ) {
    throw new Error("Request recovery metadata is invalid.");
  }
  return parsed as unknown as PendingOverviewRequest;
}

/** Read the pending key without removing it, including after a remount. */
export function pendingOverviewRequest(): PendingOverviewRequest | null {
  try {
    const raw = storage().getItem(STORAGE_KEY);
    return raw ? parsePending(raw) : null;
  } catch {
    throw new Error("Request recovery storage is unavailable or invalid.");
  }
}

function notify(): void {
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

/** Persist one fresh opaque key before any overview request can be sent. */
export function beginOverviewRequest(
  scope: ScopeSelection,
  surface: PendingOverviewRequest["surface"],
  thread?: { threadId: string; threadRevision: number } | null,
): PendingOverviewRequest {
  if (pendingOverviewRequest()) {
    throw new Error("An earlier overview request is unresolved. Inspect its outcome first.");
  }
  if (!globalThis.crypto?.getRandomValues) {
    throw new Error("Secure request-key generation is unavailable.");
  }
  const timestamp = Date.now();
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  const key = `req-${timestamp}-${Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
  const pending = parsePending(JSON.stringify({
    requestKey: key,
    scope,
    surface,
    threadId: thread?.threadId ?? null,
    expectedRevision: thread?.threadRevision ?? null,
  }));
  try {
    const encoded = JSON.stringify(pending);
    storage().setItem(STORAGE_KEY, encoded);
    if (storage().getItem(STORAGE_KEY) !== encoded) throw new Error("storage did not persist");
  } catch {
    throw new Error("Request recovery storage is unavailable; no request was sent.");
  }
  notify();
  return pending;
}

/** Compare UI scopes before displaying recovered data in the current view. */
export function sameOverviewScope(left: ScopeSelection, right: ScopeSelection): boolean {
  const normalized = (scope: ScopeSelection) => JSON.stringify(
    SCOPE_DIMENSIONS.map((dimension) => [
      dimension,
      Array.from(new Set(
        (scope[dimension] ?? []).map((value) => value.trim().toLowerCase()).filter(Boolean),
      )).sort(),
    ]),
  );
  return normalized(left) === normalized(right);
}

/** Reject any response that does not name this exact admitted turn. */
export function verifyOverviewResult(
  value: unknown,
  pending: PendingOverviewRequest,
): asserts value is RecoveredOverviewTurn {
  if (
    !isRecord(value)
    || value.request_key !== pending.requestKey
    || typeof value.thread_id !== "string"
    || !THREAD.test(value.thread_id)
    || value.thread_revision !== (pending.expectedRevision ?? 0) + 1
    || (pending.threadId !== null && value.thread_id !== pending.threadId)
    || typeof value.question !== "string"
    || !value.question
    || value.mutation_authorized !== false
    || !Array.isArray(value.tool_results)
    || !Array.isArray(value.citations)
  ) {
    throw new Error("The response did not confirm the exact admitted request and revision.");
  }
}

function clearPendingRequest(pending: PendingOverviewRequest): void {
  const current = pendingOverviewRequest();
  if (
    !current
    || current.requestKey !== pending.requestKey
    || current.surface !== pending.surface
    || !sameOverviewScope(current.scope, pending.scope)
    || current.threadId !== pending.threadId
    || current.expectedRevision !== pending.expectedRevision
  ) {
    throw new Error("The pending request changed before recovery completed.");
  }
  try {
    storage().removeItem(STORAGE_KEY);
  } catch {
    throw new Error("Request recovery storage is unavailable.");
  }
  notify();
}

/** Clear a pending key only after its exact retained turn is confirmed. */
export function finishOverviewRequest(
  pending: PendingOverviewRequest,
  result: unknown,
): void {
  verifyOverviewResult(result, pending);
  clearPendingRequest(pending);
}

function verifyRejectedOverviewReceipt(
  value: unknown,
  pending: PendingOverviewRequest,
): asserts value is RecoveredOverviewRejection {
  if (
    !isRecord(value)
    || value.status !== "rejected_before_admission"
    || value.request_key !== pending.requestKey
    || value.durability !== "durable"
    || value.thread_id !== ""
    || value.thread_revision !== 0
  ) {
    throw new Error("The rejection receipt could not be verified.");
  }
}

/** Clear only the pending request named by a verified durable rejection receipt. */
export function finishRejectedOverviewRequest(
  pending: PendingOverviewRequest,
  receipt: unknown,
): void {
  verifyRejectedOverviewReceipt(receipt, pending);
  clearPendingRequest(pending);
}

/** Clear only the exact pending key fenced by a definite pre-admission rejection. */
export function clearRejectedOverviewRequest(
  pending: PendingOverviewRequest,
  reason: unknown,
): boolean {
  if (
    !(reason instanceof ApiError)
    || !(
      (reason.status === 400 && reason.code === "invalid_request")
      || (reason.status === 403 && reason.code === "forbidden")
      || (reason.status === 404 && reason.code === "not_found")
      || (reason.status === 409 && reason.code === "conflict")
    )
    || reason.details?.admission_status !== "rejected_before_admission"
    || reason.details?.request_key !== pending.requestKey
  ) return false;
  try {
    clearPendingRequest(pending);
    return true;
  } catch {
    return false;
  }
}

async function historicalTurn(
  pending: PendingOverviewRequest,
  threadId: string,
  revision: number,
): Promise<RecoveredOverviewTurn | null> {
  try {
    const response = await copilotApi.retainedThread(threadId, revision, pending.scope);
    const history = response.data;
    if (
      history.thread_id !== threadId
      || history.thread_revision !== revision
      || history.continuation_scope_match !== true
      || !Array.isArray(history.turns)
    ) {
      throw new Error("The retained thread did not match the requested revision and scope.");
    }
    const matches = history.turns.filter((turn) =>
      isRecord(turn) && turn.request_key === pending.requestKey);
    if (matches.length !== 1 || !isRecord(matches[0]) || matches[0].observation_status !== "historical") {
      return null;
    }
    verifyOverviewResult(matches[0], pending);
    return matches[0];
  } catch (reason) {
    if (reason instanceof ApiError && (reason.status === 404 || reason.status === 409)) return null;
    throw reason;
  }
}

/** Inspect admission and exact historical evidence without reissuing provider work. */
export async function recoverOverviewRequest(
  pending: PendingOverviewRequest,
): Promise<RecoveredOverviewTurn | RecoveredOverviewRejection | null> {
  let receipt: CopilotRequestReceipt;
  try {
    receipt = (await copilotApi.requestReceipt(pending.requestKey, pending.scope)).data;
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 404) return null;
    throw reason;
  }
  if (!isRecord(receipt) || receipt.request_key !== pending.requestKey || receipt.durability !== "durable") {
    throw new Error("The request receipt could not be verified.");
  }
  if (receipt.status === "rejected_before_admission") {
    verifyRejectedOverviewReceipt(receipt, pending);
    return receipt;
  }
  if (receipt.status === "completed") {
    if (
      !THREAD.test(receipt.thread_id)
      || receipt.thread_revision !== (pending.expectedRevision ?? 0) + 1
      || (pending.threadId !== null && receipt.thread_id !== pending.threadId)
    ) {
      throw new Error("The receipt did not name the expected exact thread revision.");
    }
    return historicalTurn(pending, receipt.thread_id, receipt.thread_revision);
  }
  if (receipt.status !== "accepted_outcome_unconfirmed") {
    throw new Error("The request receipt has an unknown status.");
  }
  if (pending.threadId !== null && pending.expectedRevision !== null) {
    return historicalTurn(pending, pending.threadId, pending.expectedRevision + 1);
  }
  const catalog = (await copilotApi.retainedThreads(pending.scope)).data;
  if (!Array.isArray(catalog.threads)) throw new Error("Retained thread discovery is unavailable.");
  const candidates = catalog.threads
    .filter((thread) => THREAD.test(thread.thread_id) && thread.thread_revision === 1)
    .slice(0, MAX_HISTORY_CANDIDATES);
  for (const candidate of candidates) {
    const turn = await historicalTurn(pending, candidate.thread_id, 1);
    if (turn) return turn;
  }
  return null;
}

/** Observe same-tab recovery state without storing questions, tokens, or evidence. */
export function usePendingOverviewRequest(enabled = true): {
  pending: PendingOverviewRequest | null;
  error: string;
} {
  const [state, setState] = useState<{ pending: PendingOverviewRequest | null; error: string }>({
    pending: null,
    error: "",
  });
  useEffect(() => {
    if (!enabled) {
      setState({ pending: null, error: "" });
      return;
    }
    const update = () => {
      try {
        setState({ pending: pendingOverviewRequest(), error: "" });
      } catch {
        setState({ pending: null, error: "Request recovery storage is unavailable or invalid." });
      }
    };
    update();
    window.addEventListener(CHANGE_EVENT, update);
    window.addEventListener("storage", update);
    return () => {
      window.removeEventListener(CHANGE_EVENT, update);
      window.removeEventListener("storage", update);
    };
  }, [enabled]);
  return state;
}
