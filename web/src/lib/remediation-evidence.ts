import type { RemediationExecution, RemediationWorkflow } from "@/lib/services";

export interface RemediationEvidenceExport {
  manifest: {
    format: "azure-aiops-remediation-evidence";
    schema_version: "1.0";
    package_sha256: string;
    payload_encoding: "canonical-utf8-json";
  };
  payload: Record<string, unknown>;
  canonical_payload: string;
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

/** Build the canonical evidence artifact; the digest covers the payload bytes, never the manifest. */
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
