import type { RemediationExecution, RemediationWorkflow } from "@/lib/services";

export interface RemediationEvidenceExport {
  manifest: {
    format: "azure-aiops-remediation-evidence";
    schema_version: "1.0";
    package_sha256: string;
    payload_encoding: "canonical-utf8-json";
  };
  payload: Record<string, unknown> & { review_status: "pending" };
  canonical_payload: string;
}

export interface RemediationEvidenceReview {
  execution_author_session_identity: string;
  reviewer_session_identity: string;
  package_sha256: string;
  criteria: string[];
  verdict: "pass" | "fail" | "inconclusive";
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value === "boolean" || typeof value === "string") {
    return JSON.stringify(value);
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new TypeError("Evidence payload contains a non-finite number.");
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => item === undefined ? "null" : canonicalJson(item)).join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const entries = Object.keys(record)
      .filter((key) => record[key] !== undefined)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`);
    return `{${entries.join(",")}}`;
  }
  throw new TypeError("Evidence payload contains a value that cannot be serialized as JSON.");
}

function digestHex(bytes: ArrayBuffer): string {
  return Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** Build the canonical, pending-only artifact; digest covers payload bytes, never its manifest. */
export async function buildRemediationEvidenceExport(
  workflow: RemediationWorkflow,
  execution: RemediationExecution,
  exportedAt = new Date().toISOString(),
): Promise<RemediationEvidenceExport> {
  const payload = {
    schema_version: "1.0",
    exported_at: exportedAt,
    plan: {
      plan_id: workflow.plan.plan_id,
      action_id: workflow.action.action_id,
      action_version: workflow.plan.action_version,
      title: workflow.plan.title,
      target: execution.execution_snapshot.target_id,
    },
    preview: execution.execution_snapshot,
    preview_hash: execution.execution_snapshot.snapshot_hash,
    run_mode: execution.run_mode ?? "role_approved",
    authorization_reason: execution.authorization_reason ?? "",
    execution_author: execution.requested_by,
    approval_decisions: workflow.approval.decisions,
    execution,
    rollback_guidance: execution.rollback_guidance,
    verification: {
      verified_state: execution.verified_state,
      evidence: execution.verification_evidence ?? {},
      reconciliation: execution.evidence_reconciliation ?? null,
    },
    review_status: "pending" as const,
  };
  const canonical_payload = canonicalJson(payload);
  const bytes = new TextEncoder().encode(canonical_payload);
  const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  return {
    manifest: {
      format: "azure-aiops-remediation-evidence",
      schema_version: "1.0",
      package_sha256: digestHex(digest),
      payload_encoding: "canonical-utf8-json",
    },
    payload,
    canonical_payload,
  };
}

/** Read-only reviewer contract: a distinct session and exact recomputed package digest are mandatory. */
export function validateRemediationEvidenceReview(
  report: RemediationEvidenceReview,
  expectedPackageSha256: string,
): boolean {
  if (
    !report
    || typeof report.execution_author_session_identity !== "string"
    || typeof report.reviewer_session_identity !== "string"
    || typeof report.package_sha256 !== "string"
    || !Array.isArray(report.criteria)
    || typeof report.verdict !== "string"
  ) return false;
  return Boolean(
    report.execution_author_session_identity.trim()
    && report.reviewer_session_identity.trim()
    && report.execution_author_session_identity.trim() !== report.reviewer_session_identity.trim()
    && /^[a-f0-9]{64}$/i.test(expectedPackageSha256)
    && report.package_sha256.toLowerCase() === expectedPackageSha256.toLowerCase()
    && report.criteria.length > 0
    && report.criteria.every((criterion) => typeof criterion === "string" && criterion.trim().length > 0)
    && ["pass", "fail", "inconclusive"].includes(report.verdict),
  );
}
