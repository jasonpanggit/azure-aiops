"use client";

import { useEffect, useId, useRef, useState } from "react";
import { useApi } from "@/hooks/useApi";
import { formatDateTime, titleize } from "@/lib/format";
import { scopeToSearchParams, type ScopeSelection } from "@/lib/scope";
import { governanceApi } from "@/lib/services";
import type { EnterpriseSettings, PatchExecutionPolicy } from "@/lib/types";

/** Existing portal-editable policy sections; roles and templates stay read only. */
export const EDITABLE_POLICY_SECTIONS = [
  "onboarding_policy", "architecture_policy", "vulnerability_policy",
  "agent_policy", "retention_policy",
] as const;
type Section = (typeof EDITABLE_POLICY_SECTIONS)[number];
type Draft = Record<string, Record<string, unknown>>;

const DESCRIPTIONS: Record<Section, Record<string, string>> = {
  onboarding_policy: {
    require_business_service: "Declare that new connections must name the business service they support.",
    require_environment_mapping: "Declare that inventory must be mapped to an environment such as development or production.",
    require_owner: "Declare that new connections must identify an accountable owner.",
    allow_self_service: "Declare whether teams may onboard their own connections instead of requesting central onboarding.",
    credential_expiry_warning_days: "Set how far in advance the policy calls for a credential-expiry warning.",
  },
  architecture_policy: {
    require_private_endpoints: "Declare that supported resources should use private endpoints.",
    require_nsg_on_subnets: "Declare that subnets should have a network security group.",
    deny_public_ip_on_vms: "Declare that virtual machines should not have a public IP address.",
    require_diagnostic_settings: "Declare that resources should send diagnostics to an approved destination.",
  },
  vulnerability_policy: {
    critical_sla_days: "Set the target number of days to remediate a critical finding.",
    high_sla_days: "Set the target number of days to remediate a high-severity finding.",
    medium_sla_days: "Set the target number of days to remediate a medium-severity finding.",
    low_sla_days: "Set the target number of days to remediate a low-severity finding.",
    auto_create_remediation_plan: "Declare whether eligible findings should produce draft remediation plans automatically. This setting does not submit patches.",
  },
  agent_policy: {
    allow_autonomous_remediation: "Declare whether agent-initiated remediation is permitted by policy. Saving this flag does not enable autonomous execution.",
    require_human_approval: "Require a named approver in the patch service. Turning this off does not bypass the separate Remediation approval workflow.",
    allow_self_approval: "Allow an operator with both approval and execution permissions to approve their own exact preview. Off keeps approval separate from execution.",
    max_concurrent_investigations: "Set the policy limit for investigations running at the same time.",
    investigation_timeout_seconds: "Set the policy time limit for an investigation, in seconds.",
  },
  retention_policy: {
    estate_snapshot_days: "Set how long policy calls for keeping estate inventory snapshots.",
    audit_log_days: "Set how long policy calls for keeping audit records.",
    investigation_history_days: "Set how long policy calls for keeping investigation history.",
    export_artifact_days: "Set how long policy calls for retaining exported artifacts.",
  },
};

const PATCH_EXECUTION_STATUS: Record<NonNullable<EnterpriseSettings["patch_execution_state"]>, string> = {
  disabled: "Disabled",
  eligible: "Enabled for this target. Azure permissions are checked when the approved patch is submitted.",
  expired: "Expired. No new submissions are permitted.",
  inactive_connection: "Blocked: no active connection matches the target subscription.",
  connection_unavailable: "Blocked: the connection registry could not be read.",
  deployment_managed: "Controlled by the deployment. This policy cannot be changed here.",
  storage_unavailable: "Blocked: durable policy storage is unavailable.",
};

function localDateTime(value: string) {
  const date = new Date(value);
  return Number.isFinite(date.getTime())
    ? new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
    : "";
}

/** Enterprise-wide policy review with an immutable base and no automatic replay. */
export function GovernanceSettingsEditor({ scope }: { scope: ScopeSelection }) {
  const query = scopeToSearchParams(scope); query.sort();
  return <Workspace key={query.toString()} scope={scope} />;
}

function Workspace({ scope }: { scope: ScopeSelection }) {
  const [readKey, setReadKey] = useState(0);
  return <Read key={readKey} scope={scope} reload={() => setReadKey(value => value + 1)} />;
}

function Read({ scope, reload }: { scope: ScopeSelection; reload: () => void }) {
  const result = useApi(signal => governanceApi.settings(scope, signal), []);
  if (result.loading) return <p role="status">Reading current enterprise-wide policy revision...</p>;
  if (result.error || !result.data?.data) return <div>
    <p role="alert">{result.error?.message ?? "Settings could not be read."} No editable defaults have been substituted.</p>
    <button className="button" onClick={reload}>Reload enterprise settings</button>
  </div>;
  return <Editor initial={result.data.data} reload={reload} />;
}

function Editor({ initial, reload }: { initial: EnterpriseSettings; reload: () => void }) {
  const fieldPrefix = useId();
  const [base, setBase] = useState(initial);
  const createDraft = (settings: EnterpriseSettings): Draft => Object.fromEntries(
    EDITABLE_POLICY_SECTIONS.map(section => [section, Object.fromEntries(
      Object.entries(settings[section] ?? {}).filter(([key]) =>
        section !== "agent_policy" || (key !== "patch_execution" && key !== "patch_execution_change"),
      ),
    )]),
  );
  const [draft, setDraft] = useState(() => createDraft(initial));
  const [patchDraft, setPatchDraft] = useState(initial.agent_policy?.patch_execution);
  const [reason, setReason] = useState("");
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  const policy = base.agent_policy?.patch_execution;
  const policyStatus = base.patch_execution_state;
  const policyChange = base.agent_policy?.patch_execution_change;
  const patchChanged = Boolean(policy && patchDraft && JSON.stringify(policy) !== JSON.stringify(patchDraft));
  const changes = EDITABLE_POLICY_SECTIONS.flatMap(section =>
    Object.entries(draft[section]).filter(([key, value]) =>
      JSON.stringify(base[section]?.[key]) !== JSON.stringify(value),
    ).map(([key, value]) => ({ section, key, before: base[section]?.[key], after: value })),
  );
  if (patchChanged) {
    changes.push({ section: "agent_policy", key: "patch_execution", before: policy, after: patchDraft });
  }
  const validNumbers = changes.every(change => typeof change.before !== "number"
    || (typeof change.after === "number" && Number.isSafeInteger(change.after) && change.after > 0));
  const validPatch = !patchChanged || !patchDraft?.enabled || Boolean(
    patchDraft.connection_id.trim() && patchDraft.target_id.trim() && Date.parse(patchDraft.expires_at) > Date.now(),
  );
  const valid = validNumbers && validPatch;
  const writable = base.can_write === true && base.persistent === true
    && typeof base.revision === "number" && Number.isSafeInteger(base.revision) && base.revision >= 0
    && base.revision < Number.MAX_SAFE_INTEGER;
  const locked = !writable || busy || blocked;
  const patchLocked = locked || !policyStatus || policyStatus === "deployment_managed";

  function change(section: Section, key: string, value: unknown) {
    setReview(false); setNotice("");
    setDraft(previous => ({ ...previous, [section]: { ...previous[section], [key]: value } }));
  }

  function changePatch(value: PatchExecutionPolicy) {
    setReview(false); setNotice(""); setPatchDraft(value);
  }

  async function save() {
    if (locked || request.current || !review || !valid || !changes.length || !reason.trim() || base.revision === undefined) return;
    const controller = new AbortController(); request.current = controller;
    setBusy(true); setError(""); setNotice("");
    const patch: Draft = {};
    for (const item of changes) (patch[item.section] ??= {})[item.key] = item.after;
    try {
      const response = await governanceApi.updateSettings({
        expected_revision: base.revision, reason: reason.trim(), changes: patch,
      }, controller.signal);
      if (!controller.signal.aborted) {
        setBase(response.data); setDraft(createDraft(response.data));
        setPatchDraft(response.data.agent_policy?.patch_execution);
        setReview(false); setReason("");
        setNotice(`Enterprise-wide settings saved at revision ${response.data.revision}.`);
      }
    } catch (failure) {
      if (!controller.signal.aborted) {
        setBlocked(true); setReview(false);
        setError(`${failure instanceof Error ? failure.message : "Save was not confirmed."} Reload and review the current revision before another attempt. No change will be replayed automatically.`);
      }
    } finally {
      if (!controller.signal.aborted) { setBusy(false); request.current = null; }
    }
  }

  return <div className="governance-settings-editor">
    <p><strong>Enterprise-wide settings</strong> require an unrestricted administrator grant. Inventory filters do not limit this change. The patch execution policy itself covers only its named target.</p>
    <p>Reviewed revision: {base.revision ?? "unavailable"}. Last attributed change only, not a complete audit history or proof that every subsystem has applied a policy.</p>
    {base.last_change && <p className="table-wrap">Last change by {base.last_change.actor} at {formatDateTime(base.last_change.recorded_at)}: {base.last_change.reason}</p>}
    {!writable && <p role="status">Read only: durable versioned settings and an unrestricted administrator grant are required.</p>}
    <button className="button" disabled={busy} onClick={reload}>Reload enterprise settings</button>
    <fieldset disabled={locked} className="governance-settings-fields">
      <legend>Policy settings</legend>
      {policy && patchDraft && policyStatus && <fieldset className="patch-policy-fields" disabled={patchLocked}>
        <legend>Remediation execution</legend>
        <p>Current policy: {PATCH_EXECUTION_STATUS[policyStatus]}</p>
        <p id={`${fieldPrefix}-patch-help`}>Permit new patch submissions for one Azure VM or Arc machine until the expiry. A patch still needs its own approval and explicit Run.</p>
        {policy.expires_at && <p>Saved expiry: {formatDateTime(policy.expires_at)}</p>}
        {policyChange && <p>Patch policy revision {policyChange.revision} was saved by {policyChange.actor} at {formatDateTime(policyChange.recorded_at)}: {policyChange.reason}</p>}
        <label className="patch-policy-toggle">
          <input type="checkbox" aria-describedby={`${fieldPrefix}-patch-help`} checked={patchDraft.enabled} onChange={event => {
            const enabled = event.target.checked;
            changePatch({ ...(enabled ? patchDraft : policy), enabled });
          }} />
          Enable patch execution
        </label>
        <label>Connection ID
          <input type="text" maxLength={63} value={patchDraft.connection_id} disabled={!patchDraft.enabled}
            onChange={event => changePatch({ ...patchDraft, connection_id: event.target.value })} />
        </label>
        <label>Target resource ID
          <input type="text" maxLength={512} value={patchDraft.target_id} disabled={!patchDraft.enabled}
            onChange={event => changePatch({ ...patchDraft, target_id: event.target.value })} />
        </label>
        <label>Expires (local time)
          <input type="datetime-local" value={localDateTime(patchDraft.expires_at)} disabled={!patchDraft.enabled}
            onChange={event => changePatch({
              ...patchDraft,
              expires_at: event.target.value ? new Date(event.target.value).toISOString() : "",
            })} />
        </label>
      </fieldset>}
      <div className="policy-editor">
        {EDITABLE_POLICY_SECTIONS.filter(section => Object.keys(draft[section]).length).map(section =>
          <section key={section} className="policy-editor-group" aria-labelledby={`${fieldPrefix}-${section}`}>
            <h3 id={`${fieldPrefix}-${section}`}>{titleize(section.replace("_policy", ""))}</h3>
            {Object.entries(draft[section]).map(([key, value]) => {
              const id = `${fieldPrefix}-${section}-${key}`;
              const enforced = section === "agent_policy" && (key === "require_human_approval" || key === "allow_self_approval");
              const copy = DESCRIPTIONS[section][key];
              const description = typeof copy === "string" ? copy : "This policy extension has no documented Workbench behavior.";
              return <div key={key} className="policy-editor-field">
                <div>
                  <label htmlFor={id}>{titleize(key)}</label>
                  <p id={`${id}-help`} className="policy-editor-description">
                    {description}{!enforced && " Saved as policy only; not enforced by this setting."}
                  </p>
                </div>
                {typeof value === "boolean" ? <input id={id} aria-describedby={`${id}-help`}
                  type="checkbox" checked={value} onChange={event => change(section, key, event.target.checked)} />
                  : typeof base[section]?.[key] === "number" ? <input id={id} aria-describedby={`${id}-help`}
                    type="number" min={1} step={1} value={typeof value === "number" || typeof value === "string" ? value : ""}
                    onChange={event => change(section, key, event.target.value === "" ? "" : Number(event.target.value))} />
                    : <span className="table-wrap muted">{Array.isArray(value) ? value.join(", ") : String(value)}</span>}
              </div>;
            })}
          </section>,
        )}
      </div>
      <label className="governance-settings-reason">Change reason
        <textarea maxLength={1200} rows={3} value={reason} onChange={event => { setReason(event.target.value); setReview(false); }} />
      </label>
    </fieldset>
    {!validNumbers && <p role="alert">Changed numeric settings must be positive whole numbers.</p>}
    {!validPatch && <p role="alert">Enabling patch execution requires a connection ID, a full target resource ID, and a future expiry.</p>}
    {review && <div className="governance-settings-review">
      <h3>Review enterprise-wide change</h3>
      <p>Compare the current revision with your proposed values before confirming.</p>
      <div className="table-scroll" role="region" aria-label="Policy change comparison" tabIndex={0}>
        <table className="operations-table"><thead><tr><th>Setting</th><th>Before</th><th>Proposed</th></tr></thead>
          <tbody>{changes.map(item => <tr key={`${item.section}.${item.key}`}>
            <th scope="row">{titleize(item.section)}<br />{titleize(item.key)}</th>
            <td>{JSON.stringify(item.before)}</td><td>{JSON.stringify(item.after)}</td>
          </tr>)}</tbody></table>
      </div>
      <p className="table-wrap"><strong>Reason:</strong> {reason.trim()}</p>
    </div>}
    <div className="policy-editor-actions">
      {review ? <><button className="button" disabled={locked} onClick={() => void save()}>{busy ? "Saving..." : "Confirm enterprise-wide change"}</button>
        <button className="button" disabled={busy} onClick={() => setReview(false)}>Back to editing</button></>
        : <button className="button" disabled={locked || !changes.length || !reason.trim() || !valid} onClick={() => setReview(true)}>Review {changes.length} {changes.length === 1 ? "change" : "changes"}</button>}
    </div>
    {busy && <p role="status">Saving the reviewed enterprise-wide revision...</p>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </div>;
}
