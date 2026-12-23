/**
 * TypeScript mirrors of the Operations API contract described in
 * docs/OPERATIONS_API.md and src/api/models.py. Kept intentionally close to
 * the Pydantic shapes so a schema drift is a visible diff, not a silent bug.
 */

import type { ScopeSelection } from "./scope";

export type Confidence = "high" | "medium" | "low" | "unknown";
export type Freshness = "fresh" | "aging" | "stale" | "unknown";

/** Only allowlisted typed change-state values cross this read contract. */
export type ChangeStateCell = { status: "reported"; value: string | boolean } | { status: "unreported" | "withheld" };

/** An independent source observation, not an incident link or approval. */
export interface ChangeObservation {
  observation_id: string;
  change_id: string;
  change_type: string;
  category: string;
  changed_at: string;
  source: string;
  summary: string;
  resource_name: string;
  business_service: string;
  application: string;
  environment: string;
  configuration: {
    basis: "change_states";
    fields: Array<{ field: string; before: ChangeStateCell; after: ChangeStateCell; comparison: "changed" | "unchanged" | "not_comparable" }>;
    withheld_field_count: number;
  };
}

/** Counts and facets cover authorized rows in the loaded projection, never the estate. */
export interface ChangeObservationFeed {
  observations: ChangeObservation[];
  facets: { category: string[]; source: string[] };
  facet_metadata: Record<"category" | "source", { total: number; returned: number; truncated: boolean }>;
  authorized_count: number;
  extent: "loaded_change_projection";
  read_only: true;
}

export interface EvidenceItem {
  source_engine: string;
  source_table: string;
  timestamp: string;
  subscription_connection?: string | null;
  resource_id?: string | null;
  confidence: Confidence;
  freshness: Freshness;
  freshness_threshold_seconds?: number | null;
  freshness_source_family?: string;
}

/** Explicit server captures, private to the exact caller/effective scope. */
export interface OverviewHistory {
  schema_version: 1;
  actor: string;
  scope: Record<string, string[]>;
  revision: number;
  observations: OverviewObservation[];
}

/** Exact-caller/effective-scope server captures, not an inferred service time series. */
export interface ServicePortfolioHistory {
  schema_version: 1;
  actor: string;
  scope: Record<string, string[]>;
  revision: number;
  observations: ServicePortfolioObservation[];
}

export interface PortfolioService {
  service_key: string;
  kind: "service" | "unmapped";
  name: string;
  connection_rows: number;
  mapped_rows: number;
  missing_owner: number;
  missing_support_team: number;
  missing_environment: number;
  subscription_count: number;
  incident_associations: number;
  critical_associations: number;
}

/** The 100-row incident extent and reported freshness remain explicit. */
export interface ServicePortfolioObservation {
  observation_id: string;
  captured_at: string;
  services: PortfolioService[];
  sources: Array<{
    id: "connections" | "incidents";
    started_at: string;
    finished_at: string;
    observed_at: string[];
    source_tables: string[];
    knowledge_version: string;
    reported_freshness: Freshness[];
    loaded: number;
    total: number;
    partial: boolean;
    warning_count: number;
  }>;
}

/** Capture time is collection time, not an assertion that all source data was fresh. */
export interface OverviewObservation {
  observation_id: string;
  captured_at: string;
  formula_version: "overview-v1";
  critical_situations: number;
  exposed_findings: number;
  network_gaps: number;
  sources: Array<{
    id: "situations" | "network" | "exposure";
    started_at: string;
    finished_at: string;
    observed_at: string[];
    source_tables: string[];
    knowledge_version: string;
    loaded: number | null;
    total: number | null;
    partial: boolean;
    warning_count: number;
  }>;
}

export interface RemediationDecision {
  decision_id: string;
  plan_id: string;
  decision: "approved" | "rejected" | "expired";
  approver: string;
  decided_at: string;
  reason: string;
  scope: Record<string, string[]>;
  action_version: string;
  expires_at: string;
  revalidation: { status: string; checks: string[] };
  execution_authorized: boolean;
  execution_performed: boolean;
  read_only: boolean;
  approver_roles: string[];
  approval_policy_version: string;
  /** Which single approval_requirements row (by role_id) this decision
   * attests (Phase 03.5 CR-05 fix) -- "" for legacy pre-fix decisions and
   * for rejected/expired decisions, which carry no role attestation. */
  approval_role_id: string;
  /** True when this decision's role attestation was an explicit admin
   * override rather than a literal organizational role claim (Phase 03.5
   * CR-05 fix) -- always recorded truthfully, never silently implied. */
  admin_override: boolean;
  self_approved: boolean;
  self_approval_policy_id?: string;
}

export interface Pagination {
  offset: number;
  limit: number;
  total: number;
  next_offset: number | null;
}

/** Honest server-side collection coverage. Optional on additive consumers so
 * payloads from an older API remain valid during rolling deployment. */
export interface CollectionCoverage {
  total: number;
  returned: number;
  truncated: boolean;
}

/** Every successful response body: `{ data, evidence[], scope{}, knowledge_version, warnings[], pagination? }`. */
export interface Envelope<T, TPagination = Pagination> {
  data: T;
  evidence: EvidenceItem[];
  scope: Record<string, string[]>;
  knowledge_version?: string;
  graph_freshness?: string;
  live_observed_at?: string;
  source_status?: Record<string, string>;
  warnings?: string[];
  pagination?: TPagination | null;
}

export type InventorySourceType = "azure_vm" | "arc" | "logs";
export type InventorySourceState = "ready" | "partial" | "stale" | "degraded" | "unavailable";

export interface InventoryEvidence {
  source_engine: string;
  source_table: string;
  observed_at: string;
  source_id: string;
  query_version: string;
}

export interface InventorySourceStatus {
  source_type: InventorySourceType;
  state: InventorySourceState;
  observed_at: string;
  query_version: string;
  row_count: number;
  error: string;
}

export interface OsInventoryGroup {
  key: string;
  os_name: string;
  os_version: string;
  machine_count: number;
  source_types: InventorySourceType[];
  lifecycle_status: string;
  support_end: string | null;
  days_remaining: number | null;
  review_required: boolean;
  support_channel: "mainstream" | "extended" | "";
  lifecycle_evidence: string[];
}

export interface OsInventoryMachine {
  resource_id: string;
  machine_name: string;
  source_type: InventorySourceType;
  os_name: string;
  os_version: string;
  subscription_id: string;
  resource_group: string;
  environment: string;
  observed_at: string;
  evidence: InventoryEvidence[];
  source_status: InventorySourceState;
  lifecycle_status: string;
  support_end: string | null;
  days_remaining: number | null;
  review_required: boolean;
  support_channel: "mainstream" | "extended" | "";
  lifecycle_evidence: string[];
}

export interface LifecycleCandidate {
  candidate_id: string;
  date: string;
  source_kind: "endoflife.date" | "official_vendor" | "web_search";
  citation: string;
  retrieved_at: string;
  extracted_claim: string;
  confidence: number;
  support_channel: "mainstream" | "extended";
}

export interface LifecycleReview {
  normalized_os_key: string;
  os_name: string;
  os_version: string;
  status: "catalog_hit" | "review_required" | "confirmed";
  catalog_revision: number;
  classification: {
    status: string;
    support_end: string | null;
    days_remaining: number | null;
    support_channel: "mainstream" | "extended";
    confidence: number;
    evidence: string[];
  };
  candidates: LifecycleCandidate[];
  provenance: Record<string, unknown> | null;
}

/** Facets count authorized groups, not distinct machines or installations. */
export interface InventoryGroupMetadata {
  facets?: Record<string, Array<{ value: string; count: number }>>;
  represented_group_count?: number;
  summary?: Partial<Record<"machine_count" | "install_count" | "unlinked_count" | "resource_count" | "review_group_count" | "expired_machine_count" | "expiring_machine_count" | "provider_count", number>>;
}

export interface OsInventoryCollection extends InventoryGroupMetadata {
  groups: OsInventoryGroup[];
  source_status: Record<InventorySourceType, InventorySourceStatus>;
  observed_at: string;
  query_version: string;
  generation_id: string;
  requested_scope: Record<string, string[]>;
}

export interface OsInventoryDetail {
  group: OsInventoryGroup;
  machines: OsInventoryMachine[];
  source_status: Record<InventorySourceType, InventorySourceStatus>;
  observed_at: string;
  query_version: string;
  generation_id: string;
  requested_scope: Record<string, string[]>;
}

export interface PaasInventoryGroup {
  key: string;
  resource_type: string;
  sku: string;
  tier: string;
  resource_count: number;
}

export interface PaasInventoryResource {
  resource_id: string;
  resource_name: string;
  resource_type: string;
  family: string;
  tenant_id: string;
  subscription_id: string;
  resource_group: string;
  location: string;
  sku: string;
  tier: string;
  runtime: string;
  provisioning_state: string;
  os_name: string;
  os_version: string;
  observed_at: string;
  query_version: string;
  tags: Record<string, string>;
}

export interface PaasInventoryCollection extends InventoryGroupMetadata {
  groups: PaasInventoryGroup[];
  source_status: Record<string, InventorySourceStatus>;
  observed_at: string;
  query_version: string;
  generation_id: string;
  requested_scope: Record<string, string[]>;
}

export interface PaasInventoryDetail {
  group: PaasInventoryGroup;
  resources: PaasInventoryResource[];
  source_status: Record<string, InventorySourceStatus>;
  observed_at: string;
  query_version: string;
  generation_id: string;
  requested_scope: Record<string, string[]>;
}

/** Durable allowlisted inventory capture; not a queued worker or download receipt. */
export interface InventoryExportManifest {
  schema_version: 1;
  export_id: string;
  actor: string;
  scope: Record<string, string[]>;
  revision: number;
  status: "ready" | "cancelled" | "expired";
  generation_id: string;
  query_version: string;
  observed_at: string;
  created_at: string;
  expires_at: string;
  total: number;
  sha256: string;
  columns: string[];
  batch_size: 500;
  resume_basis: "captured_rows_not_active_generation";
}

/** An immutable, separately downloadable batch within a retained capture. */
export interface InventoryExportBatch {
  manifest: InventoryExportManifest;
  resources: Record<string, string>[];
  offset: number;
  next_offset: number | null;
}

export interface FlatInventoryResource {
  family: string;
  resource_id: string;
  resource_name: string;
  resource_type: string;
  subscription_id: string;
  resource_group: string;
  environment: string;
}

export interface InventoryFamilyAvailability {
  family: string;
  state: InventorySourceState;
  row_count: number;
  logical_dataset: string;
}

export interface FlatResourceCollection {
  resources: FlatInventoryResource[];
  family_availability: Record<string, InventoryFamilyAvailability>;
  requested_scope: Record<string, string[]>;
  query_version: string;
  generation_id?: string;
  facets?: Record<string, Array<{ value: string; count: number }>>;
  represented_count?: number;
  aggregate_basis?: "authorized_published_observations";
  /** Unsupported attribution must not be interpreted as an authoritative zero. */
  scope_qualification?: {
    status: "supported" | "unsupported";
    unsupported_dimensions: string[];
    reason?: string;
  };
}

/** Normalized exact-identity details; raw provider properties/tags are excluded. */
export interface InventoryAsset extends FlatInventoryResource {
  location?: string;
  sku?: string;
  tier?: string;
  runtime?: string;
  provisioning_state?: string;
  os_name?: string;
  os_version?: string;
  source_type?: string;
  observed_at?: string;
  containment: {
    management_group_id: string | null;
    subscription_id: string | null;
    resource_group_id: string | null;
  };
}

/** Filter the published authorized resource projection before server pagination. */
export interface InventoryResourceQuery {
  q?: string;
  family?: string;
  resource_type?: string;
  resource_group?: string;
}

export interface InventoryNarrativeCitation {
  source_engine: string;
  source_table: string;
  timestamp: string;
  reference: string;
}

export interface InventoryNarrativeFact {
  label: string;
  value: string;
}

export interface InventoryNarrative {
  fact_summary: string;
  fact_items: InventoryNarrativeFact[];
  narrated_summary: string | null;
  narrated_by: string;
  model: string;
  confidence: Confidence;
  citations: InventoryNarrativeCitation[];
  source_status: Record<string, InventorySourceStatus>;
  requested_scope: { dimensions: string[] };
  status: "narrated" | "fact_only";
}

export interface TwinEntity {
  id: string;
  kind: string;
  name: string;
  version: string;
  state: string;
  confidence: Confidence;
  provenance: Array<Record<string, unknown>>;
  properties: Record<string, unknown>;
}

export interface TwinRelationship {
  id: string;
  source: string;
  target: string;
  type: string;
  confidence: Confidence;
  provenance: Array<Record<string, unknown>>;
}

export interface TwinTimelineEvent {
  timestamp: string;
  type: string;
  entity: string;
  summary: string;
  provenance?: Record<string, unknown>;
}

export interface TwinTemporalState {
  current_state_version: string;
  previous_state_version: string | null;
  change_history: Array<Record<string, unknown>>;
  risk_trend: Array<Record<string, unknown>>;
  dependency_evolution: Array<Record<string, unknown>>;
}

export interface TwinSnapshot {
  twin_id: string;
  version: string;
  previous_version: string | null;
  observed_at: string;
  scope: Record<string, string[]>;
  entities: TwinEntity[];
  relationships: TwinRelationship[];
  timeline: TwinTimelineEvent[];
  provenance: Array<Record<string, unknown>>;
  confidence: Confidence;
  temporal: TwinTemporalState;
  warnings?: string[];
  live_observed_at?: string;
  source_status?: Record<string, string>;
}

export interface TwinQueryResult {
  query: string;
  version: string;
  entities: TwinEntity[];
  relationships: TwinRelationship[];
  timeline: TwinTimelineEvent[];
}

export interface TwinComparison {
  current_version: string;
  previous_version: string | null;
  comparison_available: boolean;
  added: TwinEntity[];
  removed: TwinEntity[];
  changed: Array<Record<string, unknown>>;
  summary: string;
}

export interface TwinScenarioResult {
  scenario: string;
  target: string;
  version: string;
  likely_impact: string;
  risk_delta: null;
  analysis_kind: "bounded_topology_review";
  authority: "none";
  impacted_total: number;
  truncated: boolean;
  traversal: { direction: "undirected"; max_hops: number; max_entities: number };
  impacted_entities: TwinEntity[];
  assumptions: string[];
}

export interface TwinTraversal {
  resource_id: string;
  path: TwinEntity[];
  relationships: TwinRelationship[];
  business_consequence: string[];
}

export interface TwinExport {
  format: string;
  exported_at: string;
  snapshot: TwinSnapshot;
}

export interface AgentDeploymentStatus {
  id?: string;
  name?: string;
  version?: string;
  model?: string;
  /** Catalog availability is independent from runtime activation. */
  status: "unavailable" | "available_inactive" | "active";
  configured: boolean;
  activation_source?: string;
  version_pinning_required?: boolean;
  degraded_reason?: string;
  candidate?: {
    name: string;
    provider_version_id: string;
    candidate_version: string;
    validated_at: string;
    source: "validated_candidate_artifact";
    source_revision: string;
    release: string;
  };
}

/** Cached process observations; absent providers have no readiness evidence. */
export interface AgentRuntimeReadiness {
  source: "api.ProviderRuntime";
  report_kind: "cached_process_state";
  reported_at: string;
  providers: Record<string, {
    state: string | null;
    configured: boolean | null;
    loaded: boolean | null;
    freshness: string | null;
    ontology_version: string | null;
    loaded_at: string | null;
    last_attempt_at: string | null;
    last_success_at: string | null;
    degraded_reason: string | null;
    cache_key_stale: boolean | null;
  } | null>;
}

export interface AutonomousAgent {
  id: string;
  name: string;
  role: string;
  tools: string[];
  keywords: string[];
  depends_on: string[];
  /**
   * Manifest-backed deployment status from the API catalog. Absent only on
   * legacy payloads; the UI renders unavailable/available-inactive/active from
   * this field so no local specialist list can drift from the manifest (D-05).
   */
  foundry?: AgentDeploymentStatus;
}

export interface AgentToolCall {
  tool: string;
  arguments: Record<string, unknown>;
  status: "ok" | "empty" | "unavailable" | "denied" | "partial";
  warning: string;
  attempts: number;
  evidence_refs?: string[];
  mutation_authorized?: false;
}

export interface AgentFinding {
  finding_id: string;
  agent_id: string;
  summary: string;
  status: string;
  confidence: Confidence;
  evidence_count: number;
  unsupported?: boolean;
  citation_ids?: string[];
  mutation_authorized?: false;
}

export interface AgentRun {
  agent_id: string;
  agent_name: string;
  status: string;
  started_at: string;
  completed_at: string;
  duration_ms: number;
  tool_calls: AgentToolCall[];
  findings: AgentFinding[];
  evidence: EvidenceItem[];
  confidence: Confidence;
  hidden_reasoning_exposed: boolean;
  activation?: AgentDeploymentStatus;
  execution_mode?: "foundry" | "deterministic_local";
  mutation_authorized?: false;
}

export interface AgentOrchestrationDecision {
  selected_ids: string[];
  strategy: "question_first" | "page_fallback" | "page_anchor_then_question" | string;
  runtime: "deterministic" | "microsoft-agent-framework" | "maf-compatible" | string;
  reason: string;
}

export interface EvidenceReconciliation {
  conflicts: string[];
  stale_evidence: EvidenceItem[];
  missing_providers: AgentToolCall[];
  unsupported_conclusions: AgentFinding[];
  evidence_count: number;
  reconciled_confidence: Confidence;
}

export interface InvestigationSynthesis {
  summary: string;
  recommended_plan: string;
  required_decision: string;
  unresolved_questions: string[];
  confidence: Confidence;
  /** Optional Foundry narration of the evidence; empty when no agent is configured. */
  narration?: string;
  narrated_by?: string;
  narration_warning?: string;
  llm_calls?: number;
}

export interface HumanDecision {
  at: string;
  action: string;
  payload: Record<string, unknown>;
}

export interface InvestigationEvaluation {
  groundedness: number;
  groundedness_status?: "measured" | "unavailable";
  groundedness_reason?: string;
  scope_isolation: string;
  tool_correctness: number;
  convergence: string;
  latency_ms: number;
  cost: Record<string, number>;
}

/** Durable dispatch metadata; neither last stage nor running status proves liveness. */
export interface InvestigationJob {
  revision: number;
  job_id: string;
  scope: Record<string, string[]>;
  objective: string;
  timeout_seconds: number;
  created_at: number;
  updated_at: number;
  status: "accepted_outcome_unconfirmed" | "running" | "completed" | "stopped" | "failed";
  stage: string;
  stop_requested: boolean;
  ledger_id: string;
  durability: "durable";
  liveness: "not_established";
  cancellation: "scheduling_only";
}

export interface MultiAgentLedger {
  ledger_id: string;
  objective: string;
  scope: Record<string, string[]>;
  created_by: string;
  created_at: string;
  updated_at: string;
  status: string;
  activation?: {
    mode: "foundry" | "deterministic_degraded";
    source: string;
    foundry_ready: number;
    selected_specialists: number;
    version_pinning_required: boolean;
    coordinator?: {
      status: "executed" | "unavailable";
      name: string;
      version: string;
    };
  };
  selected_agents: AutonomousAgent[];
  agent_runs: AgentRun[];
  reconciliation: EvidenceReconciliation;
  synthesis: InvestigationSynthesis;
  human_controls: { available_actions: string[] };
  decisions: HumanDecision[];
  approvals: HumanDecision[];
  outcome: string;
  stop_reason: string;
  evaluation: InvestigationEvaluation;
  citations?: CanonicalCopilotCitation[];
  mutation_authorized?: false;
}

export type ErrorCode =
  | "invalid_request"
  | "unauthenticated"
  | "forbidden"
  | "not_found"
  | "conflict"
  | "already_exists"
  | "ambiguous_subject"
  | "not_implemented"
  | "upstream_unavailable"
  | "provider_unavailable"
  | "secret_unavailable"
  | "internal_error";

export interface ApiErrorBody {
  error: {
    code: ErrorCode;
    message: string;
    details?: Record<string, unknown>;
  };
}

export interface VulnerabilityExposure {
  cve_id: string;
  severity: string;
  missing_kb: string;
  affected_server_count: number;
  affected_application_count: number;
  affected_business_service_count: number;
  reachable_server_count: number;
  exploit_signal: string;
  internet_exposed: boolean;
  critical_business_count: number;
  priority_score: number;
  expected_risk_reduction: number;
  recommended_patch: string;
  epss_score: number;
  is_known_exploited: boolean;
  finding_ids: string[];
  defender_finding_count: number;
  defender_observed_server_count: number;
  defender_recommendations: string[];
  affected_asset_count: number;
  defender_observed_asset_count: number;
}

export type ExposureSourceFamily = "aum" | "defender";
export type ExposureTargetKind = "server" | "container_image";
export type ExposureCompletenessState =
  | "complete"
  | "partial"
  | "stale"
  | "unavailable"
  | "unknown";

export interface ExposureFinding {
  exposure_id: string;
  target_id: string;
  target_kind: ExposureTargetKind;
  weakness_id: string;
  subscription_id: string;
  connection_ids: string[];
  source_families: ExposureSourceFamily[];
  read_model_generation_id: string;
  completeness: ExposureCompletenessState;
}

export interface ExposureSourceAttribution {
  source_family: ExposureSourceFamily;
  finding_count: number;
}

export interface ExposureCollection {
  findings: ExposureFinding[];
  read_model_generation_id: string;
  returned_count: number;
  total_count: number;
  completeness: {
    state: ExposureCompletenessState;
    represented_connections: number;
    expected_connections: number;
  };
  source_attribution: ExposureSourceAttribution[];
}

export type ExposureQueryFilterField =
  | "active"
  | "completeness"
  | "current_state"
  | "deployment_state"
  | "search"
  | "severity"
  | "sla_overdue"
  | "sla_state"
  | "source_family"
  | "source_state"
  | "target_kind"
  | "weakness_id";

export type ExposureSortField =
  | "priority_score"
  | "severity"
  | "target_id"
  | "weakness_id";

export interface ExposureSort {
  field: ExposureSortField;
  direction: "asc" | "desc";
}

export interface ExposureAppliedFilter {
  field: ExposureQueryFilterField;
  operator: "eq" | "in" | "contains";
  value: string | boolean | string[];
}

export interface ExposureAppliedQuery {
  scope: Record<string, string[]>;
  filters: ExposureAppliedFilter[];
  sort: ExposureSort;
}

export interface ExposureCompleteness {
  state: ExposureCompletenessState | "healthy-empty";
  represented_connections?: number;
  expected_connections?: number;
  represented_count?: number;
  expected_count?: number;
  total_count?: number;
  excluded_count?: number;
  represented?: number;
  expected?: number;
  total?: number;
  excluded?: number;
  excluded_reasons?: string[];
  [key: string]: unknown;
}

export interface ExposureFreshnessThreshold {
  source_family: string;
  threshold_seconds: number;
}

export interface ExposureRefreshState {
  state: "refreshing" | "succeeded" | "failed" | "unavailable";
  refreshing: boolean;
  last_success_at?: string;
  last_failure_at?: string;
  failure_code?: string;
}

export interface ExposureFreshness {
  state: string;
  as_of?: string;
  source_family?: string;
  source_families?: string[];
  threshold_seconds?: number | null;
  thresholds?: ExposureFreshnessThreshold[];
  refresh?: ExposureRefreshState;
  [key: string]: unknown;
}

export interface ExposureEvidenceReference {
  source_family?: string;
  source_id?: string;
  source_table?: string;
  observed_at?: string;
  resource_id?: string;
  [key: string]: unknown;
}

export interface ExposureSafeError {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface ExposureCommonContract {
  version: string;
  query: {
    scope: Record<string, string[]>;
    generation: string;
    filters: ExposureAppliedFilter[];
    sort: ExposureSort;
    target_kind: ExposureTargetKind | "all";
  };
  counts: {
    unit: string;
    returned: number;
    represented: number;
    total: number;
    excluded: number;
  };
  units: Record<string, string>;
  completeness: ExposureCompleteness;
  freshness: ExposureFreshness;
  evidence_refs: ExposureEvidenceReference[];
  deep_link_action: {
    action_id: string;
    kind: "deep_link";
    path_field: string;
    fallback_path_template: string;
  };
  safe_error: ExposureSafeError | null;
}

export interface ExposureCursorPagination {
  limit: number;
  total: number;
  next_cursor: string | null;
}

export interface ExposurePage<TItem = ExposureFinding> {
  distinct_counts?: { targets?: number; weaknesses?: number; recorded_digests?: number };
  total_count: number;
  items: TItem[];
  next_cursor: string | null;
  generation: string;
  applied: ExposureAppliedQuery;
  completeness: ExposureCompleteness;
  freshness: ExposureFreshness;
  contract: ExposureCommonContract;
}

export interface ExposureOverview {
  distinct_counts?: { targets?: number; weaknesses?: number; recorded_digests?: number };
  total_count: number;
  generation: string;
  applied: ExposureAppliedQuery;
  completeness: ExposureCompleteness;
  freshness: ExposureFreshness;
  contract: ExposureCommonContract;
}

export interface ExposureFacetValue {
  value: string;
  count: number;
}

export interface ExposureFacets extends ExposureOverview {
  items: ExposureFinding[];
  facets: Record<string, ExposureFacetValue[]>;
}

export interface ExposureObservation {
  observation_id: string;
  captured_at: string;
  generation: string;
  total_count: number;
  facets: Record<string, ExposureFacetValue[]>;
  completeness_state: string;
  represented_connections: number | null;
  expected_connections: number | null;
  excluded_count: number | null;
  coverage_total_count: number | null;
  freshness_state: string;
  source_observed_at: string;
  source_table: "gold_exposure_facts" | "silver_patch_snapshot_findings";
}

export interface ExposureHistory {
  schema_version: 1;
  actor: string;
  scope: Record<string, string[]>;
  revision: number;
  observations: ExposureObservation[];
}

export type ExposureRecoveryReason = "source_evidence" | "connection_coverage" | "freshness" | "classification" | "sla_unknown";
export type ExposureRecoveryDisposition = "queued" | "in_review" | "review_closed";
export interface ExposureRecoveryReview {
  expected_revision: number;
  observation_id: string;
  reason: ExposureRecoveryReason;
  disposition: ExposureRecoveryDisposition;
  owner: string;
  target_date: string;
  note: string;
}
export interface ExposureRecoveryEvent extends ExposureRecoveryReview {
  event_id: string;
  recorded_at: string;
  actor: string;
}
export interface ExposureRecoveryCandidate {
  observation_id: string;
  reason: ExposureRecoveryReason;
  explanation: string;
  generation: string;
  captured_at: string;
  review: ExposureRecoveryEvent | null;
}
export interface ExposureRecoveryState {
  schema_version: 1;
  actor: string;
  scope: Record<string, string[]>;
  revision: number;
  events: ExposureRecoveryEvent[];
  candidates: ExposureRecoveryCandidate[];
}

export interface PatchReviewBatch {
  batch_id: string;
  captured_at: string;
  generation: string;
  owner: string;
  note: string;
  source_observed_at: string;
  source_completeness: string;
  findings: Array<{
    exposure_id: string;
    target_id: string;
    weakness_id: string;
    target_kind: "server" | "container_image";
    severity: string;
    completeness: string;
    sla_state: string;
  }>;
}
export interface PatchReviewHistory {
  schema_version: 1;
  actor: string;
  scope: Record<string, string[]>;
  revision: number;
  batches: PatchReviewBatch[];
}

export interface ExposureQueryCatalog {
  version: string;
  filters: Array<{
    field: ExposureQueryFilterField;
    value_type: "boolean" | "string";
    operators: Array<"eq" | "in" | "contains">;
  }>;
  sorts: Array<{
    field: ExposureSortField;
    directions: Array<"asc" | "desc">;
  }>;
  target_kinds: ExposureTargetKind[];
  external_catalog_lookup: {
    label: string;
    path_template: string;
    environment_membership_included: false;
  };
}

export interface CveSourceReceipt {
  source: "nvd" | "epss" | "kev" | "msrc";
  identifier: string;
  status: string;
  stale: boolean;
  has_last_known_good: boolean;
  source_at: string;
  safe_error_code: string;
  severity: string;
  cvss_score: number | null;
  cvss_vector: string;
  epss_score: number | null;
  kev_listed: boolean | null;
  kb_ids: string[];
  product_ids: string[];
}

export interface CveEvidenceReceipt {
  receipt_id: string;
  captured_at: string;
  actor: string;
  scope: Record<string, string[]>;
  cve_id: string;
  generation: string;
  query_fingerprint: string;
  filters: { [K in keyof import("./exposure-query-state").ExposureFilterState]?: import("./exposure-query-state").ExposureFilterState[K] | null };
  sort_by: string;
  sort_direction: string;
  page_size: number;
  cursor_page: boolean;
  total_count: number;
  source_completeness: string;
  source_observed_at: string;
  findings: PatchReviewBatch["findings"];
  sources: CveSourceReceipt[];
  sha256: string;
}
export interface CveEvidenceHistory {
  schema_version: 1;
  actor: string;
  scope: Record<string, string[]>;
  cve_id: string;
  revision: number;
  receipts: CveEvidenceReceipt[];
}
export interface CveEvidenceBundle {
  content: string;
  manifest: { receipt_id: string; cve_id: string; receipt_sha256: string; sha256: string; size_bytes: number };
}

export interface ExposureExternalCatalog<TItem = Record<string, unknown>> {
  contract_version: string;
  catalog_scope: "external_public_metadata";
  environment_membership_included: false;
  generation: string;
  item: TItem;
}

export interface ExposureExternalCatalogSource {
  source: "nvd" | "epss" | "kev" | "msrc" | string;
  identifier: string;
  status: string;
  stale: boolean;
  has_last_known_good: boolean;
  safe_error_code: string;
  attempted_at: string;
  succeeded_at: string;
  source_at: string;
  enriched_at: string;
  payload: Record<string, unknown> | null;
}

export interface ExposureExternalCatalogItem {
  cve_id: string;
  sources: Record<string, ExposureExternalCatalogSource>;
}

export type ExposureEnvelope<T> = Envelope<T, ExposureCursorPagination>;

export interface VulnerabilitySummary {
  cve_count: number;
  finding_count: number;
  affected_server_count: number;
  affected_business_service_count: number;
  reachable_server_count: number;
  internet_exposed_count: number;
  critical_count: number;
  top_priority: VulnerabilityExposure[];
  freshness: string;
  metadata_source: string;
  defender_finding_count: number;
  defender_observed_server_count: number;
  defender_recommendation_count: number;
  affected_asset_count: number;
  defender_observed_asset_count: number;
  defender_posture_count: number;
}

export interface AssetExposure {
  asset_id: string;
  name: string;
  resource_type: string;
  inventory_kind: string;
  subscription_id: string;
  subscription_connection: string;
  environment: string;
  business_service: string;
  application: string;
  owner: string;
  region: string;
  criticality: string;
  network_exposure: string;
  reachable: boolean;
  internet_exposed: boolean;
  cve_count: number;
  finding_count: number;
  critical_count: number;
  overdue_count: number;
  max_days_open: number;
  missing_kbs: string[];
  cve_ids: string[];
  severities: string[];
  priority_score: number;
  expected_risk_reduction: number;
  finding_ids: string[];
  defender_observed: boolean;
  defender_finding_count: number;
  defender_recommendations: string[];
  defender_last_assessed_at: string;
  defender_software: string[];
}

export interface DefenderPostureFinding {
  assessment_id: string;
  asset_id: string;
  asset_name: string;
  resource_type: string;
  inventory_kind: string;
  defender_plan: string;
  status: string;
  severity: string;
  recommendation: string;
  description: string;
  remediation: string;
  last_assessed_at: string;
  subscription_id: string;
  subscription_connection?: string;
  environment?: string;
  business_service?: string;
  application?: string;
  owner?: string;
  region?: string;
  criticality?: string;
}

export interface DefenderAlert {
  id: string;
  title: string;
  description: string;
  status: string;
  severity: string;
  intent: string;
  productName: string;
  timeGenerated: string;
  remediationSteps: string[];
  resourceIds: string[];
  subscription_id: string;
}

export interface DefenderAttackPathNode {
  id: string;
  displayName: string;
  nodeType: string;
  resourceId: string;
  resolved: boolean;
}

export interface DefenderAttackPath {
  id: string;
  title: string;
  description: string;
  potentialImpact: string;
  riskCategories: string[];
  manualRemediationSteps: string[];
  nodeCount: number;
  connectionCount: number;
  nodes: DefenderAttackPathNode[];
  connections: Array<{
    id: string;
    sourceNodeId: string;
    targetNodeId: string;
    connectionType: string;
  }>;
  subscription_id: string;
}

export interface DefenderSecureScore {
  id: string;
  subscription_id: string;
  currentScore: number;
  maxScore: number;
  percentage: number;
  observedAt: string;
}

export interface DefenderSecureScoreControl {
  id: string;
  title: string;
  currentScore: number;
  maxScore: number;
  percentage: number;
  unhealthyResourceCount: number;
  healthyResourceCount: number;
  assessmentDefinitions: string[];
  subscription_id: string;
}

export interface ContainerImageExposure {
  id: string;
  target_resource_id: string;
  registry_resource_id: string;
  registry_host: string;
  repository: string;
  image_digest: string;
  image_tags: string[];
  image_uri: string;
  last_pushed_at: string;
  status: string;
  severity: string;
  critical_count: number;
  high_count: number;
  vulnerable_package_count: number;
  cve_count: number;
  cve_ids: string[];
  vulnerable_packages: string[];
  recommendation: string;
  last_assessed_at: string;
  subscription_id: string;
  subscription_connection?: string;
  environment?: string;
  business_service?: string;
  application?: string;
  owner?: string;
  region?: string;
  criticality?: string;
}

export interface DefenderOverview {
  active_alert_count: number;
  critical_alert_count: number;
  attack_path_count: number;
  unhealthy_recommendation_count: number;
  vulnerable_container_image_count: number;
  container_image_cve_count: number;
  secure_scores: DefenderSecureScore[];
  top_controls: DefenderSecureScoreControl[];
  coverage: Record<
    "alerts" | "attack_paths" | "secure_score" | "recommendations",
    {
      availability: "available" | "unknown" | "unavailable";
      freshness: "fresh" | "stale" | "unknown";
      quality: "complete" | "degraded" | "unknown";
      error: string;
      observed_at: string;
    }
  >;
}

export interface FabricLayerCounts {
  healthy: number;
  total: number;
}

/** Static source contracts; never scope-qualified registration or deployment proof. */
export interface FabricGoldDeclarations {
  source: "fabric.schema_registry";
  version: string;
  tables: string[];
  physical_inventory: "not_collected";
}

/** Scope-exact architecture assessment policy, distinct from provider policy. */
export interface ComplianceDesignPolicy {
  name: string;
  requiredHubRouting: boolean;
  firewallInspectionRequired: boolean;
  environmentIsolationRequired: boolean;
  allowedPorts: string;
  privateEndpointRequiredFor: string;
  requiredDnsZones: string;
  loggingRequired: boolean;
  ownerTag: string;
  allowCrossSubscriptionPeering: boolean;
}

/** Durable server decisions; only active, unexpired records affect assessment. */
export interface CompliancePolicyState {
  revision: number;
  policy_revision: number;
  scope: Record<string, string[]>;
  policy: ComplianceDesignPolicy;
  exceptions: Array<{
    exception_id: string;
    violationId: string;
    owner: string;
    reason: string;
    expiresAt: string;
    approved_by: string;
    approved_at: string;
    revoked_at: string;
    policy_revision: number;
    active: boolean;
  }>;
  audit: Array<{
    revision: number; actor: string; at: string; action: string; reason: string;
    previous_policy_revision?: number;
    policy_diff?: Array<{ field: keyof ComplianceDesignPolicy; before: string | boolean; after: string | boolean }>;
    invalidated_exception_ids?: string[];
  }>;
}

/** Server-evaluated metadata-status age; not a live schema or resource-data probe. */
export interface FabricFreshnessBudget {
  evaluated_at: string;
  clock: "metadata_status_ingested_then_observed_then_timestamp";
  state: "fresh" | "stale" | "unknown";
  threshold_seconds: number;
  cadence_minutes: number;
  slo_multiplier: number;
  policy: "table_override" | "defaults";
  source_count: number;
  known_clock_count: number;
  worst_known_age_seconds: number | null;
  remaining_seconds: number | null;
  sources: Array<{
    scope: Record<string, string[]>;
    partition_key?: string;
    status_at: string;
    state: "fresh" | "stale" | "unknown";
    age_seconds: number | null;
    remaining_seconds: number | null;
  }>;
}

/** Recorded source retention only; these generations do not identify a serving product. */
export interface FabricRecordedEvidence {
  evidence_mode: "recorded_metadata";
  generation_kind: "source_partition";
  sources: Array<{
    scope: Record<string, string[]>;
    partition_key: string | null;
    observed_at: string | null;
    freshness: "fresh" | "stale" | "unknown";
    recorded_status: string;
    provider_status: string | null;
    last_attempt: {
      status: string;
      generation_id: string | null;
      attempted_at: string | null;
      reason_code: string | null;
    };
    last_good: {
      status: "recorded" | "unknown";
      generation_id: string | null;
      observed_at: string | null;
      reason_code: string;
    };
    lineage_ref: string | null;
  }>;
}

export type FabricPublicationStage = "acquired" | "validated" | "persisted" | "registered" | "active" | "consumer_query_verified";

/** Publisher outcomes are not current active-product or consumer-readiness proof. */
export interface FabricPublicationFact {
  attempt_id: string;
  source_generation: string;
  publication_run_id: string;
  observed_at: string;
  scope: Record<string, string[]>;
}

export interface FabricPublicationEvidence {
  contract: "fabric-product-publication/1";
  table_name: string;
  evidence_mode: "recorded_publisher_outcome" | "not_recorded";
  publication_attempt: {
    attempt_id: string;
    source_generation: string;
    publication_run_id: string | null;
    status: "running" | "completed" | "failed";
    attempted_at: string;
    observed_at: string;
    scope: Record<string, string[]>;
  } | null;
  stages: Record<FabricPublicationStage, {
    status: "recorded" | "unknown";
    evidence_mode: "recorded_publisher_outcome" | "not_recorded";
    reason_code: string;
    last_attempt: FabricPublicationFact | null;
    last_good: FabricPublicationFact | null;
  }>;
}

export interface FabricDataset {
  table_name: string;
  availability: string;
  freshness: string;
  quality: string;
  row_count: number;
  stale_after_seconds: number | null;
  observed_at: string;
  ingested_at: string;
  watermark: string;
  error: string;
  lineage_ref: string;
  freshness_budget?: FabricFreshnessBudget;
  recorded_evidence?: FabricRecordedEvidence;
  publication_evidence?: FabricPublicationEvidence;
}

/** Registry declarations and scoped metadata references, not verified deployed schema or dataset edges. */
export interface FabricDatasetContract {
  table_name: string;
  evaluated_at: string;
  declared_schema: {
    source: "fabric.schema_registry";
    version: string;
    status: "available" | "not_registered";
    fields: Array<{ name: string; type: string; nullable: boolean }>;
  };
  deployed_schema_validation: "not_collected";
  producer_ownership: "not_collected";
  dataset_dependency_graph: "not_collected";
  source_diagnostics: Array<{
    scope: Record<string, string[]>;
    partition_key: string;
    status_at: string;
    freshness: "fresh" | "stale" | "unknown";
    recorded_status: string;
    recorded_quality: string;
    lineage_ref: string;
    issues: string[];
  }>;
}

export interface FabricManifestEntry {
  projection_name: string;
  disposition: string;
  compatibility_version: string | null;
  retired_reason: string | null;
  registered_at: string;
  updated_at: string;
  subscription_id?: string;
  subscription_connection?: string;
}

export interface FabricSourceObservation {
  state: "observed_nonempty" | "observed_empty" | "unobserved";
  evidence_mode: "recorded_metadata" | "not_recorded";
  source: { engine: string; table: string; version: number | null };
  scope: Record<string, string[]>;
  observed_at: string | null;
  freshness: Freshness;
  reason_code: string;
}

export interface FabricManifestSummary {
  entries: FabricManifestEntry[];
  observation?: FabricSourceObservation;
}

export interface FabricGovernanceGap {
  table_name: string;
  ownership_gap_count: number;
  tag_gap_count: number;
  referential_integrity_blockers: number;
}

export interface FabricGovernanceSummary {
  ownership_gap_count: number;
  tag_gap_count: number;
  referential_integrity_blockers: number;
  gaps: FabricGovernanceGap[];
  observation?: FabricSourceObservation;
}

export interface FabricIngestionRun {
  projection_name: string;
  status: string;
  attempted_at: string;
  attempts: number;
  retry_eligible: boolean;
  message: string;
  source: string;
}

export interface FabricCapacityStatus {
  status: string;
  state?: string;
  capacity_name?: string;
  name?: string;
  [key: string]: string | number | boolean | null | undefined;
}

export interface FabricRoleSummary {
  status: string;
  total_roles: number;
  roles: Record<string, unknown>[];
}

export interface FabricMaintenanceStatus {
  status: string;
  last_run_at: string;
  activity_name: string;
  [key: string]: string | number | boolean | null | undefined;
}

export interface FabricLineageSummary {
  table_name: string;
  status: string;
  lineage_ref: string;
  lineage: Record<string, unknown>;
}

/** No durable stage recorder exists in this contract; no receipt is implied. */
export interface FabricUnrecordedStage {
  status: "unknown";
  evidence_mode: "not_recorded";
  reason_code: string;
  last_attempt: null;
  last_good: null;
}

export interface FabricCapabilities {
  capacity: FabricCapacityStatus;
  data_access_roles: FabricRoleSummary;
  maintenance: FabricMaintenanceStatus;
  semantic_readiness: { status: string; reason?: string };
  data_agent_readiness: { status: string; configured: boolean };
  readiness_evidence?: {
    projection_publication: FabricUnrecordedStage;
    native_ontology: FabricUnrecordedStage;
    semantic_model: {
      definition_validation: FabricUnrecordedStage;
      publication: FabricUnrecordedStage;
      query_qualification: FabricUnrecordedStage;
    };
  };
  lineage: {
    native_lineage_url: string;
    datasets: FabricLineageSummary[];
  };
}

export interface FabricMedallionHealth {
  layers: {
    bronze: FabricDataset[];
    silver: FabricDataset[];
    gold: FabricDataset[];
  };
  manifest: FabricManifestEntry[];
  governance_gaps: FabricGovernanceGap[];
  ingestion_runs: FabricIngestionRun[];
  semantic_readiness: { status: string; reason?: string };
  coverage: Record<string, "available" | "unknown">;
}


export interface VulnerabilityFinding {
  finding_id: string;
  cve_id: string;
  server_id: string;
  missing_kb: string;
  application: string;
  business_service: string;
  owner: string;
  subscription_id: string;
  subscription_connection: string;
  environment: string;
  region: string;
  criticality: string;
  resource_type: string;
  resource_kind: string;
  resource_name: string;
  severity: string;
  exploit_signal: string;
  network_exposure: string;
  reachable: boolean;
  firewall_path: string[];
  nsg_path: string[];
  recommended_patch: string;
  first_observed_at: string;
  due_at: string;
  days_open: number;
  overdue: boolean;
  risk_accepted: boolean;
  risk_acceptance_reason: string;
  risk_acceptance_expires_at: string;
  source: string;
  defender_assessment_id: string;
  defender_recommendation: string;
  defender_status: string;
  defender_last_assessed_at: string;
  defender_patchable: boolean;
  defender_software_vendor: string;
  defender_software_name: string;
  defender_software_version: string;
  defender_fixed_version: string;
}

export interface AttackPathNode {
  id: string;
  kind: "origin" | "firewall" | "nsg" | "server";
  label: string;
  business_service?: string;
  criticality?: string;
  environment?: string;
  network_exposure?: string;
  reachable?: boolean;
}

export interface AttackPathEdge {
  source: string;
  target: string;
  label: string;
}

export interface AttackPathGraph {
  cve_id: string;
  nodes: AttackPathNode[];
  edges: AttackPathEdge[];
  reachable_server_count: number;
  internet_exposed: boolean;
  source?: "aum_network_correlation" | "defender_attack_paths";
  path_count?: number;
}

export interface RiskException {
  exception_id: string;
  cve_id: string;
  server_id: string;
  reason: string;
  approved_by: string;
  created_at: string;
  expires_at: string;
  /** Present only when the server exposes a governed revoke transition. */
  can_revoke?: boolean;
  evidence_binding?: {
    generation?: string;
    tenant_id?: string;
    connection_ids?: string[];
    evidence_refs?: Array<Record<string, unknown>>;
  };
}

export interface SlaComplianceSeverityRow {
  severity: string;
  open_count: number;
  tracked_count: number;
  compliant_count: number;
  overdue_count: number;
  compliance_rate: number | null;
  max_days_open: number;
  avg_days_open: number;
}

export interface SlaComplianceReport {
  open_count: number;
  tracked_count: number;
  compliant_count: number;
  overdue_count: number;
  overall_compliance_rate: number | null;
  by_severity: SlaComplianceSeverityRow[];
  aging_buckets: Record<string, number>;
  freshness: string;
}

/** A `PolicyDeviation`/`SecurityDeviation` ontology entity, enriched with the
 * resource's business context so the compliance page can render owner,
 * application, and business service without a second lookup. */
export interface ComplianceDeviation {
  deviation_id: string;
  kind: string;
  observed_at: string;
  severity: string;
  control: string;
  status: string;
  resource: string;
  application: string;
  business_service: string;
  environment: string;
  business_criticality: string;
  subscription: string;
}

/** Per-resource compliance posture: configuration drift plus open policy and
 * security baseline deviation counts, backed by `ChangeIntelligence.analyze()`. */
export interface ComplianceResourcePosture {
  resource: { name: string; entity_type: string };
  application: string;
  business_service: string;
  subscription_alias: string;
  configuration_compliant: boolean | null;
  evidence_status: string;
  drift_fields: string[];
  policy_deviation_count: number;
  security_deviation_count: number;
  violations: string[];
  critical_deviation_count: number;
  compliance_score: number | null;
}

export interface ComplianceAggregateRow {
  name: string;
  resource_count: number;
  compliance_score: number | null;
  drift_count: number;
  violations: string[];
  critical_deviation_count: number;
}

export interface ComplianceTrendPoint {
  period: string;
  [key: string]: unknown;
}

export interface ComplianceSummary {
  summary: {
    change_count: number;
    high_risk_change_count: number;
    drifted_resource_count: number;
    incident_contributing_change_count: number;
  };
  trends: unknown;
  application_compliance: ComplianceAggregateRow[];
  business_service_compliance: ComplianceAggregateRow[];
}

export interface CveDetail {
  cve: {
    cve_id: string;
    title: string;
    description: string;
    severity: string;
    cvss: { version: string; base_score: number | null; vector: string; severity: string };
    associated_kbs: string[];
    epss_score: number | null;
    epss_percentile: number | null;
    is_known_exploited: boolean;
    kev_date_added: string;
    kev_due_date: string;
    kev_ransomware_use: string;
    exploit_references: { url: string; source: string }[];
  };
  enrichment?: ExposureEnrichmentState;
  exploitability_signals: { signal: string; source: string; confidence: string }[];
  affected_servers: string[];
  affected_applications: string[];
  affected_business_services: string[];
  findings: VulnerabilityFinding[];
  recommended_patch: string;
}

export interface ExposureEnrichmentSourceState {
  source: string;
  identifier: string;
  status: string;
  stale: boolean;
  safe_error_code?: string;
  attempted_at?: string | null;
  succeeded_at?: string | null;
  source_at?: string | null;
  enriched_at?: string | null;
  refresh_after?: string | null;
  has_last_known_good: boolean;
}

export interface ExposureEnrichmentState {
  status: string;
  complete: boolean;
  stale: boolean;
  expected_count: number;
  available_count: number;
  sources: Record<string, ExposureEnrichmentSourceState>;
}

export interface KbObservation {
  observation_id: string;
  captured_at: string;
  generation: string;
  source_observed_at: string;
  completeness: string;
  freshness: string;
  counts: NonNullable<KbDetail["installation_status_counts"]> | null;
  targets: NonNullable<KbDetail["target_status_observations"]>;
  targets_truncated: boolean | null;
  msrc: { status: string; stale: boolean; has_last_known_good: boolean; source_at: string } | null;
}

export interface KbObservationHistory {
  schema_version: 1;
  actor: string;
  scope: ScopeSelection;
  kb_id: string;
  revision: number;
  observations: KbObservation[];
}

export interface KbReviewDeclaration {
  generation: string;
  owner: string;
  window_start: string;
  window_end: string;
  dependency_kbs: string[];
  disposition: "needs_review" | "deferred" | "reviewed";
  note: string;
}

export interface KbReviewRecord extends KbReviewDeclaration {
  expected_revision: number;
  review_id: string;
  recorded_at: string;
  source_observed_at: string;
  source_completeness: string;
  source_freshness: string;
}

export interface KbReviewHistory {
  schema_version: 1;
  actor: string;
  scope: ScopeSelection;
  kb_id: string;
  revision: number;
  reviews: KbReviewRecord[];
}

export interface KbDetail {
  generation?: string;
  snapshot_freshness_at?: string;
  installation_status_counts?: {
    observed_targets: number;
    missing: number;
    installation_failed: number;
    installed: number;
    other: number;
  } | null;
  target_status_observations?: { target_id: string; status: string; observed_at: string }[];
  target_status_observations_truncated?: boolean | null;
  update_guidance?: {
    source: "msrc";
    product_ids: string[];
    dependency_capability: "not_collected";
  };
  snapshot?: {
    completeness: string;
    freshness: string;
    as_of: string;
  };
  kb_id: string;
  title: string;
  severity: string;
  published_at: string;
  enrichment?: ExposureEnrichmentState;
  cve_ids: string[];
  cves: {
    cve_id: string;
    title: string;
    severity: string;
    cvss: { base_score: number | null; vector: string; severity: string };
    epss_score: number | null;
    epss_percentile: number | null;
    is_known_exploited: boolean | null;
    kev_due_date: string;
  }[];
  affected_servers: string[];
  affected_server_count?: number;
  affected_servers_truncated?: boolean;
  affected_business_services: string[];
  findings: VulnerabilityFinding[];
}

export interface PatchPriority {
  priority_id: string;
  priority_type: string;
  source_label: string;
  source_names: string[];
  kb_id: string;
  cve_ids: string[];
  software_observations: string[];
  defender_recommendations: string[];
  affected_server_count: number;
  affected_application_count: number;
  affected_business_service_count: number;
  reachable_server_count: number;
  expected_risk_reduction: number;
  priority_score: number;
  overdue_count: number;
  max_days_open: number;
  recommended_action: string;
}

/** Thrown by the API client for any non-2xx response. Carries the parsed error contract when available. */
export class ApiError extends Error {
  readonly code: ErrorCode | "unknown";
  readonly status: number;
  readonly details?: Record<string, unknown>;
  readonly correlationId?: string;

  constructor(
    status: number,
    code: ErrorCode | "unknown",
    message: string,
    details?: Record<string, unknown>,
    correlationId?: string
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    this.correlationId = correlationId;
  }

  /** True for the 501 contract-only stubs (network topology, KB/CVE, etc). */
  get isNotImplemented(): boolean {
    return this.code === "not_implemented";
  }
}

// ---------------------------------------------------------------------------
// Subscription connections (src/api/models.py, src/api/routers/connections.py)
// ---------------------------------------------------------------------------

export type ConnectionHealthStatus =
  | "healthy"
  | "unhealthy"
  | "warning"
  | "failed"
  | "stale"
  | "onboarding_blocked"
  | "disabled"
  | "unknown";

export interface CredentialReference {
  credential_id?: string;
  kind?: string;
  client_id: string;
  tenant_id?: string;
  secret_ref?: string;
  client_secret?: string;
}

export interface BusinessMetadata {
  business_service?: string | null;
  application?: string | null;
  environment?: string | null;
  project_owner?: string | null;
  support_team?: string | null;
  criticality?: string | null;
  region?: string | null;
  cost_center?: string | null;
}

export interface SyncState {
  status: string;
  last_synced_at?: string | null;
  last_successful_sync_at?: string | null;
  run_id?: string | null;
  message?: string;
  stage?: string | null;
  stage_message?: string | null;
  progress_pct?: number | null;
  completed_tables?: number | null;
  total_tables?: number | null;
  record_count?: number;
}

export interface SubscriptionConnection {
  connection_id: string;
  name: string;
  subscription_id: string;
  tenant_id: string;
  scope_key: string;
  is_active: boolean;
  business_service: string;
  application?: string | null;
  environment: string;
  owner?: string | null;
  support_team?: string | null;
  criticality: string;
  region?: string | null;
  sync_status: string;
  sync_record_count?: number;
  last_synced_at?: string | null;
  last_successful_sync_at?: string | null;
  health_status: ConnectionHealthStatus;
  credential?: CredentialReference;
  business_metadata?: BusinessMetadata;
  missing_metadata?: string[];
  environment_mappings?: Array<Record<string, unknown>>;
  business_service_linkages?: Array<Record<string, unknown>>;
  freshness?: Record<string, unknown>;
  dataset_root?: string;
}

// ---------------------------------------------------------------------------
// Ontology automation (src/api/routers/ontology_discovery.py)
// ---------------------------------------------------------------------------

export type OntologyRunStatus =
  | "queued"
  | "running"
  | "retrying"
  | "succeeded"
  | "failed"
  | "cancelled";

export type OntologyProposalReviewStatus =
  | "pending"
  | "accepted"
  | "rejected"
  | "superseded"
  | "auto_accepted"
  | "blocked";

export type OntologyGenerationStatus =
  | "unavailable"
  | "staged"
  | "valid"
  | "active"
  | "rejected"
  | "rolled_back"
  | "superseded";

export type OntologyEvaluationStatus = "fresh" | "stale" | "missing" | "invalid";
export type OntologyAgentMode = "shadow" | "allowlisted";

export interface OntologyCheckpointPayload {
  generation_id?: string | null;
  active_generation?: string | null;
  source_generation?: string | null;
  pointer_etag?: string | null;
  fabric_run_id?: string | null;
  fabric_status?: string | null;
  proposal_count?: number | null;
  accepted_count?: number | null;
  published_count?: number | null;
}

export interface OntologyRun {
  run_id: string;
  connection_id: string;
  source_generation_id: string | null;
  trigger: string;
  status: OntologyRunStatus;
  revision: number;
  attempt_count: number;
  max_attempts: number;
  created_at: string;
  updated_at: string;
  deadline_at: string | null;
  next_attempt_at: string | null;
  lease_expires_at: string | null;
  fencing_token: number | null;
  cancel_requested: boolean;
  checkpoint: {
    name: string;
    payload: OntologyCheckpointPayload;
  };
  failure_class: string | null;
  message: string;
  can_cancel: boolean;
  can_retry: boolean;
  disabled_reasons: {
    cancel: string;
    retry: string;
  };
}

export interface OntologyPendingRelationship {
  pending_id: string;
  subject_id: string;
  predicate: string;
  object_id: string;
  missing_endpoint_ids: string[];
  attempts: number;
  freshness: string;
  terminal_state: string;
  revision: number;
  created_at: string;
  updated_at: string;
}

export interface OntologyProposalReviewEvent {
  revision: number;
  action: string;
  status: OntologyProposalReviewStatus;
  reason: string;
  recorded_at: string;
}

export interface OntologyProposalReview {
  proposal_id: string;
  status: OntologyProposalReviewStatus;
  revision: number;
  events: OntologyProposalReviewEvent[];
}

export interface OntologyProposal {
  proposal_id: string;
  proposal: {
    subject_id?: string;
    subject_type?: string;
    predicate?: string;
    object_id?: string;
    object_type?: string;
    rationale?: string;
    confidence?: number;
    freshness?: string;
  };
  source_generation_id: string;
  schema_version: string;
  policy_version: string;
  supersedes_proposal_id: string;
  created_at: string;
  review: OntologyProposalReview;
}

export interface OntologyGeneration {
  status: OntologyGenerationStatus;
  active_generation: string;
  prior_generation: string;
  source_generation: string;
  pointer_etag: string;
  fence: number;
  complete: boolean;
  validation: {
    /** Whether durable validation metadata contains an explicit boolean result. */
    observed?: boolean;
    passed: boolean;
    errors: string[];
    model_derived_relationships: number;
  };
  compatibility: {
    all_consumers_compatible: boolean;
  };
  publication: {
    intent: string;
    result: string;
  };
  can_rollback: boolean;
  rollback_disabled_reason: string;
}

export interface OntologyEvaluationLineage {
  dataset_version: string;
  dataset_hash: string;
  prompt_version: string;
  prompt_hash: string;
  schema_version: string;
  schema_hash: string;
  model_version: string;
  model_hash: string;
  agent_version: string;
  agent_hash: string;
  policy_version: string;
  policy_hash: string;
}

export interface OntologyEvaluationSourceExpiry {
  source: string;
  observed_at: string;
  expires_at: string;
}

export interface OntologyEvaluationSliceMetric {
  metric: string;
  slice_key: string;
  numerator: number;
  denominator: number;
  value: number;
  critical: boolean;
}

export interface OntologyEvaluationThreshold {
  metric: string;
  slice_key: string;
  minimum: number;
  critical: boolean;
}

export interface OntologyEvaluationArtifactReference {
  kind: "dataset" | "report" | "trace" | "manifest";
  reference: string;
  sha256: string;
}

export interface OntologyEvaluationSnapshot {
  contract_version: "1.0.0";
  snapshot_id: string;
  scope_key: string;
  scope_hash: string;
  observed_at: string;
  evaluated_at: string;
  expires_at: string;
  lineage: OntologyEvaluationLineage;
  source_expiries: OntologyEvaluationSourceExpiry[];
  slice_metrics: OntologyEvaluationSliceMetric[];
  thresholds: OntologyEvaluationThreshold[];
  critical_failures: string[];
  release_eligible: boolean;
  artifact_references: OntologyEvaluationArtifactReference[];
}

export interface OntologyEvaluation {
  status: OntologyEvaluationStatus;
  reason: string;
  pointer_revision: number | null;
  snapshot: OntologyEvaluationSnapshot | null;
  release_eligible: boolean;
  release_disabled_reason: string;
  agent_mode?: OntologyAgentMode;
  agent_status?: "available" | "degraded" | "unavailable";
}

export interface OntologySchedulerStatus {
  owner: "external_job";
  api_owned: false;
  state: string;
  can_run_now: boolean;
  run_now_disabled_reason: string;
  enabled?: boolean;
  cadence?: string;
  next_due_at?: string | null;
  last_trigger_at?: string | null;
}

export interface OntologyIncrementalStatus {
  checkpoint: string;
  pending_relationships: OntologyPendingRelationship[];
  pending_count: number;
  added_count?: number;
  changed_count?: number;
  retired_count?: number;
  unresolved_count?: number;
  stale_count?: number;
  last_reconciliation_at?: string | null;
  last_reconciliation_result?: string;
}

/** Documented capabilities and configured navigation, never an execution receipt. */
export interface OntologyAgentCapabilities {
  primary_mode: "native_interactive";
  native_interactive: {
    status: "not_configured" | "invalid_configuration" | "configured_unverified";
    portal_url: string | null;
    authentication: "delegated_user";
    default_mode: "plan";
    plan_operations: Array<"discover" | "draft" | "validate" | "preview" | "query">;
    apply_requires_review: true;
    unattended_authoring: "unavailable";
    execution_verified: false;
  };
  foundry_fallback: { selection_required: true; selected: false };
}

export interface OntologyAutomationStatus {
  scheduler: OntologySchedulerStatus;
  current_run: OntologyRun | null;
  incremental: OntologyIncrementalStatus;
  proposals: {
    pending_count: number;
    total: number;
  };
  generation: OntologyGeneration;
  evaluation: OntologyEvaluation;
}

export interface OntologyRunNowRequest {
  idempotency_key: string;
  reason: string;
}

export interface OntologyRunMutationRequest {
  expected_revision: number;
  reason: string;
  idempotency_key?: string;
}

export interface OntologyProposalReviewRequest {
  action: "accept" | "reject" | "reverse";
  expected_revision: number;
  reason: string;
}

export interface OntologyRollbackRequest {
  expected_etag: string;
  reason: string;
  idempotency_key: string;
}

export interface ConnectionHealthDetail {
  connection_id: string;
  status: ConnectionHealthStatus;
  last_checked_at?: string;
  last_success_at?: string | null;
  last_failure_at?: string | null;
  failure_count?: number;
  details?: string;
  healthy?: boolean;
}

export interface ConnectionHealthSummary {
  connection_id: string;
  name: string;
  subscription_id: string;
  tenant_id: string;
  is_active: boolean;
  overall: ConnectionHealthStatus;
  health: ConnectionHealthDetail | null;
  sync: SyncState;
  freshness: Record<string, unknown>;
  evaluated_at: string;
}

export interface ConnectionHealthReport {
  generated_at: string;
  total: number;
  status_counts: Record<string, number>;
  connections: ConnectionHealthSummary[];
}

export interface ConnectionValidationReport {
  status: string;
  passed: boolean;
  checks: Array<Record<string, unknown>>;
  failed_required?: string[];
  failed_optional?: string[];
  health: ConnectionHealthDetail;
}

/** Advisory read-only access probes, never a credential store or sync receipt. */
export interface ConnectionPreflightReport {
  connection_id: string;
  subscription_id: string;
  checked_at: string;
  status: string;
  passed: boolean;
  advisory_only: true;
  persisted: false;
  sync_started: false;
  checks: Array<{ name: string; passed: boolean; required: boolean; skipped: boolean; detail: string; remediation: string | null }>;
}

export interface ConnectionSyncResult {
  connection_id: string;
  status: string;
  sync_state: SyncState;
  health: ConnectionHealthDetail;
  [key: string]: unknown;
}

export interface ConnectionInitialSync {
  connection_id: string;
  status: string;
  run_id?: string;
  reason?: string;
  sync_state: SyncState;
}

export interface ConnectionCreateResult extends SubscriptionConnection {
  validation: ConnectionValidationReport;
  initial_sync: ConnectionInitialSync;
}

export interface ConnectionCreateRequest {
  connection_id: string;
  name: string;
  subscription_id: string;
  tenant_id: string;
  credential: CredentialReference;
  metadata?: BusinessMetadata;
}

export interface ConnectionUpdateRequest {
  name?: string;
  credential?: CredentialReference;
  expected_revision?: number;
}

// ---------------------------------------------------------------------------
// Context / Semantic Knowledge Layer
// ---------------------------------------------------------------------------

export interface SemanticSubject {
  entity_type: string;
  name: string;
  lifecycle_status?: string;
  business_service?: string | null;
  application?: string | null;
  environment?: string | null;
  subscription_connection?: string | null;
  owner?: string | null;
  support_team?: string | null;
  region?: string | null;
  criticality?: string | null;
  resource_id?: string | null;
}

export interface SemanticContext {
  subject: SemanticSubject;
  sections: Record<string, unknown>;
  /** Durable graph and request-time observation metadata, when hybrid reads are enabled. */
  graph_freshness?: string;
  live_observed_at?: string;
  source_status?: Record<string, string>;
}

export interface SearchResult {
  query?: string;
  intent: string;
  /** Hybrid/live search returns results; graph search historically called these items. */
  results?: Array<Record<string, unknown>>;
  items?: Array<Record<string, unknown>>;
  count?: number;
  freshness?: string;
  graph_freshness?: string;
  live_observed_at?: string;
  source_status?: Record<string, string>;
  truncated?: boolean;
  facets?: { entity_type: Record<string, number>; source: Record<string, number> };
  represented_count?: number;
  aggregate_basis?: "authorized_provider_results";
}

/** Search readiness is reported independently; configuration is not a successful probe. */
export interface SearchCapabilities {
  live: { state: string; can_query: boolean; phrases: string[]; prerequisite: string };
  semantic: { state: string; can_query: boolean; phrases: string[]; prerequisite: string };
  identity: { state: string; prerequisite: string };
}

export interface DependencyGraphNode {
  id: string;
  entity_type: string;
  name: string;
}

export interface DependencyGraphEdge {
  source: string;
  target: string;
  relationship: string;
}

export interface DependencyGraph {
  subject: SemanticSubject;
  direction: "upstream" | "downstream" | "both";
  nodes: DependencyGraphNode[];
  edges: DependencyGraphEdge[];
}

// ---------------------------------------------------------------------------
// Operations (incidents / remediation)
// ---------------------------------------------------------------------------

export interface IncidentIdentity {
  incident_id: string;
  title: string;
  severity: string;
  status: string;
  started_at: string;
}

export interface IncidentCause {
  evidence_id?: string;
  evidence_type?: string;
  classification?: string;
  confidence?: number;
  causal_score?: number;
  summary?: string;
  evidence?: string[];
  [key: string]: unknown;
}

export interface IncidentTimelineEvent {
  event_id: string;
  event_type: string;
  timestamp: string;
  summary: string;
  source: string;
  evidence: string[];
  [key: string]: unknown;
}

export interface IncidentBlastRadius {
  applications: string[];
  services: string[];
  business_services: string[];
  business_functions?: string[];
  owners: string[];
  support_teams: string[];
  dependency_tree?: Record<string, unknown>;
  subscriptions: string[];
  network_paths: string[];
  hub_dependencies: string[];
  firewall_impact: Array<Record<string, unknown>>;
  nsg_impact: Array<Record<string, unknown>>;
  downstream_services: string[];
  notes?: string[];
  application_count: number;
  service_count: number;
  business_service_count: number;
}

export interface IncidentBusinessImpact {
  applications: string[];
  services: string[];
  business_services: string[];
  owners: string[];
  support_teams: string[];
  risk_score?: number | null;
  patch_score?: number | null;
  lifecycle_score?: number | null;
}

export interface RootCauseAnalysis {
  probable_causes: IncidentCause[];
  contributing_factors: IncidentCause[];
  confidence: number;
  evidence: unknown[];
  timeline: IncidentTimelineEvent[];
  impacted_systems: unknown[];
  reasoning_chain: string[];
  contradicting_evidence: Array<Record<string, unknown>>;
  unknowns: string[];
  next_steps: string[];
  confirmed_cause: boolean;
  conclusion: string;
}

export interface IncidentReportEntry {
  incident: IncidentIdentity;
  root_cause_analysis: RootCauseAnalysis;
  blast_radius: IncidentBlastRadius;
  timeline: IncidentTimelineEvent[];
  business_impact: IncidentBusinessImpact;
}

export interface IncidentReport {
  report_type: string;
  audience_summaries: Record<string, unknown>;
  incidents: IncidentReportEntry[];
  operational_patterns: Array<Record<string, unknown>>;
  freshness: string;
  read_only: boolean;
}

export interface IncidentFinding extends IncidentReportEntry {
  probable_causes?: IncidentCause[];
  contributing_factors?: IncidentCause[];
  related_events?: IncidentTimelineEvent[];
  reasoning_chain?: string[];
  recommended_action?: {
    priority?: string;
    impact?: string;
    confidence?: number;
    rationale?: string[];
    suggested_action?: string;
    advisory_only?: boolean;
  };
  impacted_applications?: string[];
  impacted_services?: string[];
  impacted_business_services?: string[];
  owner?: string;
  support_team?: string;
  resource?: unknown;
  [key: string]: unknown;
}

export interface IncidentDetail {
  finding: IncidentFinding;
  read_only: boolean;
  freshness: string;
}

export interface RemediationPlan {
  plan_id: string;
  remediation_context?: {
    target_id: string;
    cve_ids: string[];
    patch_ids: string[];
  };
  action_version?: string;
  title: string;
  status: string;
  resource?: string;
  application?: string;
  business_service?: string;
  simulation_result?: {
    risk_reduction_percent?: number;
    compliance_improvement_percent?: number;
    operational_debt_reduction_percent?: number;
    downtime_risk?: string;
    [key: string]: unknown;
  };
  approval_requirements?: Array<Record<string, unknown>>;
  execution_steps?: Array<Record<string, unknown>>;
  risk_assessment?: Record<string, unknown>;
  dependencies?: Record<string, unknown>;
  confidence?: number;
  confidence_kind?: string;
  objective?: string;
  rollback_plan?: Record<string, unknown>;
  recommended_action?: Record<string, unknown>;
  defender_mapping?: {
    status: "mapped" | "manual_review" | "not_applicable";
    action_id?: string;
    recommendations?: string[];
    missing_kbs?: string[];
    reason?: string;
  };
  defender_recommendations?: string[];
  business_decision?: {
    disposition: "act_now" | "schedule" | "defer" | "not_applicable" | "escalate";
    urgency_rationale?: {
      reason_code: string;
      message: string;
    };
    cost_of_action?: Record<string, unknown>;
    cost_of_inaction?: Record<string, unknown>;
    confidence?: Confidence;
    review_requirements?: Record<string, unknown>;
    pros?: string[];
    cons?: string[];
    options?: Array<Record<string, unknown>>;
    observed_facts?: string[];
    unknowns?: string[];
    [key: string]: unknown;
  };
  priority_factors?: Record<string, number>;
  evidence_citations?: Array<{
    source_type: string;
    source_id: string;
    observed_at?: string;
    qualification?: "fresh" | "aging" | "stale" | "degraded" | "contradictory";
    link?: string;
    [key: string]: unknown;
  }>;
  [key: string]: unknown;
}

export interface RemediationPlanReport {
  plans: RemediationPlan[];
  generated_at?: string;
  summary?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface RemediationOpportunity {
  resource?: { name?: string; entity_type?: string };
  application?: string;
  business_service?: string;
  environment?: string;
  owner?: string;
  subscription_id?: string;
  subscription_connection?: string;
  opportunity_type?: string;
  action_id?: string;
  evidence?: string[];
  patch_risk_score?: number;
  lifecycle_risk_score?: number;
  predictive_risk_score?: number;
  operational_debt_score?: number;
  read_only?: boolean;
  [key: string]: unknown;
}

export interface RemediationOpportunityReport {
  opportunities: RemediationOpportunity[];
  generated_at?: string;
  summary?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface DefenderRemediationCitation {
  source_type: string;
  source_id: string;
  observed_at?: string;
  freshness?: string;
  summary?: string;
  severity?: string;
}

export interface DefenderRemediationCase {
  resource_key: string;
  weakness_key: string;
  resource_name?: string;
  evidence_citations: DefenderRemediationCitation[];
  business_context?: Record<string, unknown>;
  business_mapping_review_required?: boolean;
  cost_of_action?: string;
  cost_of_inaction?: string;
  disposition?: string;
  urgency_rationale?: string;
  confidence?: number;
  max_severity?: string;
  catalog_match?: boolean;
  catalog_action_id?: string;
  direct_execution_supported?: boolean;
  outcome?: string;
  outcome_reason?: string;
  observed_facts?: string[];
  derived_inferences?: string[];
  unknowns?: string[];
  source_family_status?: Record<string, { availability?: string; freshness?: string }>;
  contradictory_evidence?: boolean;
  read_only?: boolean;
  [key: string]: unknown;
}

export interface DefenderRemediationCaseReport {
  cases: DefenderRemediationCase[];
  read_only?: boolean;
  [key: string]: unknown;
}

// ---------------------------------------------------------------------------
// Network intelligence (src/network/, src/api/routers/network.py)
// ---------------------------------------------------------------------------

export type NetworkSeverity = "critical" | "high" | "medium" | "low";

/** `indeterminate` means an endpoint or a higher-priority rule could not be
 * resolved. It is a refusal to guess, and must never be rendered as allowed. */
export type FlowVerdict = "allowed" | "denied" | "indeterminate";

export interface HubClassification {
  vnet_id: string;
  name: string;
  role: "hub" | "spoke" | "isolated";
  score: number;
  signals: string[];
  connection_id: string;
  subscription_id: string;
  peer_count: number;
}

export interface PeeringLink {
  local_vnet_id: string;
  remote_vnet_id: string;
  local_connection_id: string;
  remote_connection_id: string;
  is_bidirectional: boolean;
  is_healthy: boolean;
  is_cross_subscription: boolean;
  local_state: string;
  remote_state: string;
  allow_forwarded_traffic: boolean;
  allow_gateway_transit: boolean;
  use_remote_gateways: boolean;
  /** False when the remote VNet lives in a subscription that is not onboarded. */
  remote_vnet_observed: boolean;
}

export interface SharedServiceSummary {
  resource_id: string;
  name: string;
  service_kind: string;
  hub_vnet_id: string;
  consumer_vnet_ids: string[];
  connection_id: string;
  subscription_id: string;
  environment: string;
}

export interface NetworkTopologyResource {
  id: string;
  name: string;
  entity_type: string;
  role?: "hub" | "spoke" | "isolated" | "unknown" | string;
  subscription_id: string;
  resource_group: string;
  location: string;
  connection_id: string;
  environment: string;
  business_service: string;
  application: string;
  owner: string;
  tags: Record<string, string>;
  details: Record<string, unknown>;
}

export interface NetworkTopologyRelationship {
  id: string;
  source: string;
  target: string;
  relationship_type: string;
  label: string;
  details: Record<string, unknown>;
}

export interface NetworkTopologyResourceDetails {
  resource_id: string;
  detail_type: "rules" | "routes" | "rule_collections" | "";
  items: Record<string, unknown>[];
  coverage: CollectionCoverage;
}

export interface FlowLogProvenance {
  state: "not_ingested" | "ingested_not_analyzed" | "analyzed";
  observed_flow_count: number;
}

export interface TopologyCoverage extends CollectionCoverage {
  byte_ceiling?: number;
  nodes?: CollectionCoverage;
  groups?: CollectionCoverage;
  relationships?: CollectionCoverage;
  collections?: Record<string, CollectionCoverage>;
}

export interface NetworkTopology {
  hubs: HubClassification[];
  spokes: HubClassification[];
  isolated: HubClassification[];
  links: PeeringLink[];
  shared_services: SharedServiceSummary[];
  /** Resource-level graph nodes for every discovered network entity. */
  resources?: NetworkTopologyResource[];
  /** Resource-level relationship edges with click-through details. */
  relationships?: NetworkTopologyRelationship[];
  /** Peers referenced by an observed VNet but never ingested — i.e. a
   * subscription that has not been onboarded. Rendered as a known unknown. */
  unresolved_peer_vnet_ids: string[];
  /** Additive reasoned peer projection. Older payloads omit this collection. */
  unresolved_peers?: Array<{
    vnet_id: string;
    peer_resolution: "not_ingested" | "excluded_by_scope" | "observed";
    subscription_id?: string | null;
  }>;
  connection_ids: string[];
  counts: Record<string, number | Record<string, number>>;
  coverage?: TopologyCoverage;
  /** Server-authored integrity warnings produced while projecting the graph. */
  warnings?: string[];
  /** Whether flow-log evidence exists and whether rule analysis consumed it. */
  flow_log_provenance?: FlowLogProvenance;
}

export interface NetworkSummary {
  hub_count: number;
  spoke_count: number;
  isolated_vnet_count: number;
  peering_count: number;
  cross_subscription_peering_count: number;
  unhealthy_peering_count: number;
  shared_service_count: number;
  connection_count: number;
  gap_count: number;
  gaps_by_severity: Record<string, number>;
  gaps_by_category: Record<string, number>;
  rule_finding_count: number;
  rule_findings_by_severity: Record<string, number>;
  rule_findings_by_category: Record<string, number>;
  /** False when no hub-spoke design policy is declared: only structural gaps
   * can then be found, never conformance gaps. */
  intended_design_declared: boolean;
  resource_counts: Record<string, number>;
  /** Exact de-duplicated node count produced by a full-detail projection. */
  projected_full_node_count: number;
  /** Time spent resolving and projecting the topology response on the server. */
  topology_build_duration_ms?: number;
}

export interface NetworkGap {
  gap_id: string;
  category: string;
  severity: NetworkSeverity;
  title: string;
  detail: string;
  resource_id: string;
  resource_name: string;
  resource_type: string;
  evidence: Record<string, unknown>;
  recommendation: string;
  /** What the conclusion was drawn from. Present because no flow logs are
   * ingested — findings are structural inferences, and say so. */
  basis: string;
  connection_id: string;
  subscription_id: string;
  environment: string;
  vnet_id?: string;
  reviewed_digest?: string;
}

/** One rule in the rule-based, UI-editable network design policy. */
export interface NetworkPolicyRule {
  rule_id: string;
  name: string;
  description: string;
  category: string;
  severity: NetworkSeverity;
  enabled: boolean;
  parameters: Record<string, unknown>;
  /** Whether the analyzer has a gap check for this rule. Absent on older
   * API responses, in which case evaluability is unknown. */
  evaluated?: boolean;
  /** Server classification for rules backed by the declarative engine. */
  declarative?: boolean;
  /** Server-owned semantic validation failure; the browser never recreates
   * this validation contract. */
  invalid_reason?: string;
}

/** The full design policy gap analysis is checked against. */
export interface NetworkDesignPolicy {
  name: string;
  description: string;
  is_declared: boolean;
  source_path: string;
  hub_vnet_names: string[];
  require_firewall_in_hub: boolean;
  require_default_route_to_firewall: boolean;
  require_nsg_on_every_subnet: boolean;
  forbid_spoke_to_spoke_peering: boolean;
  forbid_public_ip_on_spoke_nics: boolean;
  require_private_endpoint_for_services: string[];
  require_private_dns_zone_link: boolean;
  require_bidirectional_peering: boolean;
  approved_peerings: Array<{ source: string; target: string; bidirectional: boolean }>;
  exempt_subnet_names: string[];
  exempt_vnet_names: string[];
  rules: NetworkPolicyRule[];
  /** Additive engine vocabulary used for rule-authoring help and controls. */
  supported_targets?: string[];
  supported_operators?: string[];
  unevaluated_rule_ids?: string[];
  invalid_rule_ids?: string[];
}

export interface RuleFinding {
  finding_id: string;
  category: string;
  severity: NetworkSeverity;
  rule_id: string;
  rule_name: string;
  control: string;
  control_id: string;
  /** Resources whose posture is affected by this control-level finding. */
  affected_resource_ids?: string[];
  title: string;
  detail: string;
  evidence: Record<string, unknown>;
  recommendation: string;
  connection_id: string;
  subscription_id: string;
  environment: string;
  reviewed_digest?: string;
}

/** Server-issued reference to exact evidence, not a change artifact or approval. */
export interface NetworkReviewReference {
  kind: "gap" | "rule";
  finding_id: string;
  reviewed_digest: string;
}

/** Safe reauthorized current finding context; complete source evidence is hash-bound only. */
export interface NetworkFindingReview extends NetworkReviewReference {
  title: string;
  severity: string;
  category: string;
  detail: string;
  recommendation: string;
  resource_ids: string[];
  basis: string;
  flow_log_state: string;
  source_observed_at: string;
  scope: Record<string, string[]>;
  policy_digest: string;
  source_finding_digest: string;
}

export interface FlowEndpoint {
  raw: string;
  ip_address: string;
  subnet_id: string;
  vnet_id: string;
  nsg_id: string;
  resource_id: string;
  environment: string;
  name: string;
  is_internet: boolean;
  resolved: boolean;
}

export interface FlowHop {
  stage: string;
  control: string;
  control_id: string;
  decision: string;
  rule_id: string;
  rule_name: string;
  priority: number | null;
  reason: string;
  rule_analysis?: FirewallRuleAnalysis[];
}

export interface FirewallRuleAnalysis {
  collection_name: string;
  group_priority: number;
  collection_priority: number;
  rule_name: string;
  rule_type: string;
  action: string;
  protocols: string[];
  destination_ports: string[];
  destinations: string[];
  applicability: "covers_internet" | "specific_destination_required";
}

export interface FlowResult {
  query: {
    source: string;
    destination: string;
    port: number | null;
    protocol: string;
    environment_scope: string;
  };
  source: FlowEndpoint;
  destination: FlowEndpoint;
  verdict: FlowVerdict;
  hops: FlowHop[];
  missing_enforcement_points: string[];
  /** Non-empty means the verdict is qualified: something could not be resolved. */
  unknowns: string[];
  path_summary: string;
}

/** A personal declaration, not an infrastructure policy or approval. */
export interface NetworkIntentTest {
  test_id: string;
  name: string;
  source: string;
  destination: string;
  port: number;
  protocol: "Tcp" | "Udp";
  expected_verdict: "allowed" | "denied";
}

/** One immutable server-side configuration analysis, with no packet probing. */
export interface NetworkIntentRun {
  run_id: string;
  reviewed_revision: number;
  started_at: string;
  finished_at: string;
  source_observed_at: string;
  results: {
    test: NetworkIntentTest;
    verdict: FlowVerdict;
    unknown_count: number;
    missing_enforcement_count: number;
    outcome: "match" | "mismatch" | "indeterminate";
  }[];
}

/** Bounded declarations and run receipts for the exact principal/effective scope. */
export interface NetworkIntentSuite {
  schema_version: number;
  actor: string;
  scope: Record<string, string[]>;
  revision: number;
  tests: NetworkIntentTest[];
  runs: NetworkIntentRun[];
}

/** Safe version-one retained node fields, not raw configuration or complete inventory. */
export interface RetainedTopologyNode {
  id: string;
  name: string;
  entity_type: string;
  role: string;
  subscription_id: string;
  resource_group: string;
  location: string;
  connection_id: string;
  environment: string;
  business_service: string;
  application: string;
  owner: string;
}

/** Directed observed relationship with both endpoints in the retained projection. */
export interface RetainedTopologyEdge {
  id: string;
  source: string;
  target: string;
  relationship_type: string;
  label: string;
  peering: {
    is_bidirectional: boolean;
    local_state: string;
    remote_state: string;
    allow_forwarded_traffic: boolean;
    allow_gateway_transit: boolean;
    use_remote_gateways: boolean;
  } | null;
}

/** One explicit server-acquired summary; repeated source timestamps are not independent. */
export interface RetainedTopologyCapture {
  capture_id: string;
  started_at: string;
  finished_at: string;
  source_observed_at: string;
  nodes: RetainedTopologyNode[];
  edges: RetainedTopologyEdge[];
  omitted_boundary_peering_count: number;
  dropped_relationship_count: number;
}

/** Latest five safe projections for one exact principal/effective scope. */
export interface NetworkTopologyHistory {
  schema_version: number;
  actor: string;
  scope: Record<string, string[]>;
  revision: number;
  captures: RetainedTopologyCapture[];
}

/** Paginated differences describe retained observations, never lifecycle or causation. */
export interface NetworkTopologyComparison {
  baseline_id: string;
  target_id: string;
  changes: {
    kind: "node" | "edge";
    id: string;
    change: "added" | "no_longer_observed" | "changed";
    changed_fields: string[];
    before: RetainedTopologyNode | RetainedTopologyEdge | null;
    after: RetainedTopologyNode | RetainedTopologyEdge | null;
  }[];
  total: number;
  counts: Record<"added" | "no_longer_observed" | "changed", number>;
}

export interface HubDependents {
  hub_vnet_id: string;
  hub_name: string;
  dependent_vnets: Array<{
    vnet_id: string;
    name: string;
    connection_id: string;
    subscription_id: string;
    business_service: string;
    environment: string;
    observed: boolean;
  }>;
  dependent_count: number;
  shared_services?: SharedServiceSummary[];
}

// --------------------------------------------------------------------------
// FinOps, identity, SPN governance, access reviews, and audit evidence.
//
// `annual_savings` is deliberately nullable: Azure Advisor does not quantify
// every recommendation, and null means "not quantified" rather than "no
// saving". `unavailable_metrics` names the figures the platform genuinely
// cannot observe so the UI states the gap instead of implying zero spend.
// --------------------------------------------------------------------------

export interface UnavailableMetric {
  metric: string;
  reason: string;
}

export interface FinOpsCurrencyTotal {
  currency: string;
  amount: number | null;
  count: number;
}

export interface FinOpsSummary {
  identified_annual_savings: number | null;
  currency: string;
  identified_annual_savings_currency_totals?: FinOpsCurrencyTotal[];
  savings_opportunity_count: number;
  quantified_opportunity_count: number;
  waste_item_count: number;
  actual_spend?: number | null;
  actual_spend_currency?: string;
  actual_spend_currency_totals?: FinOpsCurrencyTotal[];
  actual_spend_source?: string;
  actual_spend_period_start?: string;
  actual_spend_period_end?: string;
  actual_spend_record_count?: number;
  unavailable_metrics: UnavailableMetric[];
}

export interface FinOpsVerifiedRemediation {
  execution_id: string;
  target_resource_id: string;
  changed_at: string;
  verified_at: string;
}

export interface FinOpsRemediationCostComparison {
  available: boolean;
  reason?: string;
  execution: FinOpsVerifiedRemediation;
  baseline?: {
    start: string;
    end: string;
    total_cost?: number;
    average_daily_cost?: number;
  };
  followup?: {
    start: string;
    end: string;
    total_cost?: number;
    average_daily_cost?: number;
  };
  currency?: string;
  observed_average_daily_cost_change?: number;
  coverage: {
    expected_days_per_window: number;
    baseline_days_observed: number;
    baseline_missing_days?: string[];
    followup_days_observed: number;
    followup_missing_days?: string[];
    cost_record_count?: number;
    snapshot_observed_at?: string;
  };
  limitations: string[];
}

export interface SavingsOpportunity {
  recommendation_id: string;
  resource_id: string;
  problem: string;
  solution: string;
  impact: string;
  annual_savings: number | null;
  currency: string;
  savings_source: string;
  subscription?: string;
  application?: string;
  business_service?: string;
  owner?: string;
  environment?: string;
}

export interface WasteItem {
  resource_id: string;
  resource_type: string;
  reason: string;
  detail: string;
  annual_savings: number | null;
  currency: string;
  savings_source: string;
  subscription?: string;
  application?: string;
  business_service?: string;
  owner?: string;
  environment?: string;
}

export interface FinOpsAttributionGroup {
  identified_annual_savings: number | null;
  currency?: string;
  identified_annual_savings_currency_totals?: FinOpsCurrencyTotal[];
  savings_opportunity_count: number;
  waste_item_count: number;
  [dimension: string]: string | number | null | FinOpsCurrencyTotal[] | undefined;
}

export interface IdentitySummary {
  principal_count: number;
  privileged_principal_count: number;
  subscription_owner_count: number;
  stale_assignment_count: number;
  non_human_principal_count: number;
  assignment_count: number;
  stale_threshold_days: number;
}

export interface PrincipalRisk {
  principal_id: string;
  principal_type: string;
  assignment_count: number;
  privileged: boolean;
  widest_scope: string;
  widest_scope_breadth: string;
  roles: string[];
  stale: boolean;
  last_changed: string;
  blast_radius: Record<string, number>;
  risk_evidence?: {
    classification: "privileged_signal" | "incomplete" | "no_classified_signal";
    unresolved_role_assignments: number;
    unknown_age_assignments: number;
    stale_assignments: number;
    age_evaluated_at: string;
    effective_access: "not_evaluated";
  };
}

export interface IdentityPermissionPatternGroup {
  count: number;
  patterns: string[];
  truncated: boolean;
}

export interface LeastPrivilegeCandidate {
  assignment_id: string;
  principal_id: string;
  principal_type: string;
  role_definition_id: string;
  role: string;
  scope: string;
  scope_breadth: string;
  age_state: "stale" | "within_review_window" | "unknown";
  last_changed: string;
  condition_state: "present" | "not_present" | "not_collected";
  permission_profile: {
    actions: IdentityPermissionPatternGroup;
    not_actions: IdentityPermissionPatternGroup;
    data_actions: IdentityPermissionPatternGroup;
    not_data_actions: IdentityPermissionPatternGroup;
    wildcard_pattern_count: number;
  };
  review_reasons: string[];
  recommendation: string;
}

export interface IdentityLeastPrivilegeReview {
  effective_access: "not_evaluated";
  assignment_count: number;
  candidate_count: number;
  offset: number;
  limit: number;
  candidates: LeastPrivilegeCandidate[];
  coverage: {
    role_definitions_resolved: number;
    assignment_age_unknown: number;
    assignment_scope_unknown: number;
    conditional_assignments_observed: number;
    group_membership: "not_collected";
    deny_assignments: "not_collected";
    pim_eligibility: "not_collected";
    role_conditions: "presence_only_not_evaluated";
    effective_access: "not_evaluated";
  };
}

export interface SubscriptionOwnerRecord {
  principal_id: string;
  principal_type: string;
  scope: string;
  scope_breadth: string;
  subscription_id: string;
  assigned_on: string;
  stale: boolean;
  age_state?: "stale" | "within_review_window" | "unknown";
}

export interface StaleAccessRecord {
  assignment_id: string;
  principal_id: string;
  principal_type: string;
  role: string;
  scope: string;
  privileged: boolean;
  last_changed: string;
  threshold_days: number;
}

export interface NonHumanIdentity {
  principal_id: string;
  principal_type: string;
  name?: string;
  resource_id?: string;
  assignment_count?: number;
  privileged?: boolean;
}

export interface SpnSummary {
  credential_count: number;
  expired_count: number;
  expiring_soon_count: number;
  unknown_expiry_count: number;
  healthy_count: number;
  unused_count: number;
  expiry_warning_days: number;
}

export interface ServicePrincipalGovernance {
  credential_id: string;
  connection_id: string;
  connection_name: string;
  client_id: string;
  tenant_id: string;
  subscription_id: string;
  kind: string;
  active: boolean;
  scopes: string[];
  expires_at: string;
  days_to_expiry: number | null;
  rotation_status: string;
  secret_ref: string;
  in_use: boolean;
  last_used: string;
  /** Null when the SPN object id is unknown: role assignments reference the
   * object id, never the client id, so a count would otherwise be misleading. */
  observed_assignment_count: number | null;
  assignment_lookup_state: string;
  issues: string[];
}

export interface AccessReviewPack {
  audience: string;
  generated_at: string;
  scope: Record<string, string[]>;
  provenance: Record<string, unknown>;
  sections: Record<string, unknown>;
  [key: string]: unknown;
}

export interface AuditExportPack {
  kind: string;
  generated_at: string;
  scope: Record<string, string[]>;
  provenance: Record<string, unknown>;
  sections: Record<string, unknown>;
  warnings?: string[];
  [key: string]: unknown;
}

export interface EnterpriseRole {
  role_id: string;
  name: string;
  description: string;
  permissions: string[];
}

export interface PatchExecutionPolicy {
  enabled: boolean;
  connection_id: string;
  target_id: string;
  expires_at: string;
}

export interface EnterpriseSettings {
  revision?: number;
  persistent?: boolean;
  can_write?: boolean;
  last_change?: { actor: string; reason: string; recorded_at: string } | null;
  roles: EnterpriseRole[];
  taxonomies: Record<string, string[]>;
  onboarding_policy: Record<string, unknown>;
  architecture_policy: Record<string, unknown>;
  vulnerability_policy?: Record<string, unknown>;
  agent_policy?: Record<string, unknown> & {
    patch_execution?: PatchExecutionPolicy;
    patch_execution_change?: {
      revision: number; actor: string; reason: string; recorded_at: string;
      before: PatchExecutionPolicy; after: PatchExecutionPolicy;
    };
  };
  patch_execution_state?: "disabled" | "eligible" | "expired" | "inactive_connection"
    | "connection_unavailable" | "deployment_managed" | "storage_unavailable";
  retention_policy?: Record<string, unknown>;
  report_templates?: unknown[];
  [key: string]: unknown;
}

/** Explicit reviewed revision and reason for an enterprise-wide partial update. */
export interface EnterpriseSettingsChange {
  expected_revision: number;
  reason: string;
  changes: Record<string, Record<string, unknown>>;
}
// --------------------------------------------------------------------------
// Pre-deployment change risk
// --------------------------------------------------------------------------

export interface ChangeAssessmentSources {
  sources: string[];
  simulation_domains: string[];
  verdicts: string[];
  risk_levels: string[];
}

export interface ProposedResourceChange {
  address: string;
  action: string;
  resource_type: string;
  resource_id: string;
  name: string;
  provider: string;
  changed_properties: string[];
  is_destructive: boolean;
  source_ref: string;
}

export interface ProposedChange {
  change_id: string;
  source: string;
  title: string;
  author: string;
  submitted_at: string;
  repository: string;
  target_environment: string;
  target_subscriptions: string[];
  resource_changes: ProposedResourceChange[];
  effective_change_count: number;
  ingestion_warnings: string[];
}

export interface StateComparisonEntry {
  address: string;
  finding: string;
  action: string;
  resource_id: string;
  detail: string;
  drifted_properties: string[];
  discovered_observed_at: string;
}

export interface StateComparison {
  comparisons: StateComparisonEntry[];
  counts: Record<string, number>;
  compared_count: number;
  discovered_count: number;
  consistent: boolean;
  unknowns: string[];
}

export interface ImpactedResource {
  resource_id: string;
  resource_type: string;
  name: string;
  application: string;
  business_service: string;
  environment: string;
  subscription: string;
  owner: string;
  support_team: string;
  region: string;
  criticality: string;
  depth: number;
  relationship: string;
  depends_on: string[];
  observed_at: string;
}

export interface ChangeBlastRadius {
  impacted_resources: ImpactedResource[];
  total_impacted_count: number;
  directly_changed_count: number;
  applications: string[];
  business_services: string[];
  subscriptions: string[];
  environments: string[];
  owners: string[];
  support_teams: string[];
  regions: string[];
  network_controls_in_path: string[];
  vulnerable_resources_in_path: string[];
  max_depth_reached: number;
  truncated: boolean;
  unknowns: string[];
  interpretation: string;
  confirmed_impact: boolean;
}

export interface SimulatedEffect {
  domain: string;
  address: string;
  effect: string;
  severity: string;
  detail: string;
  basis: string;
  requires_validation: boolean;
}

export interface ChangeSimulation {
  effects: SimulatedEffect[];
  simulated_domains: string[];
  by_domain: Record<string, number>;
  by_severity: Record<string, number>;
  highest_severity: string;
  unclassified_addresses: string[];
  unknowns: string[];
  basis: string;
  interpretation: string;
  confirmed_outcome: boolean;
}

export interface RiskEvidenceItem {
  factor: string;
  observation: string;
  source: string;
}

export interface ChangeRisk {
  score: number;
  level: string;
  factors: Record<string, number>;
  contributing_factors: Record<string, number>;
  evidence: RiskEvidenceItem[];
  confidence: string;
  confidence_rationale: string;
  unknowns: string[];
  justification: string;
  interpretation: string;
  confirmed_cause: boolean;
}

export interface CabTrigger {
  trigger: string;
  reason: string;
}

export interface CabRecommendation {
  verdict: string;
  summary: string;
  conditions: string[];
  required_approvals: string[];
  triggers: CabTrigger[];
  risk_score: number;
  risk_level: string;
  confidence: string;
  unknowns: string[];
  interpretation: string;
  confirmed_cause: boolean;
}

export interface ChangeAssessment {
  artifact?: {
    schema_version: number;
    source: string;
    sha256: string;
    canonicalization: string;
    utf8_bytes: number;
    withheld_value_count: number;
    interpretation: string;
  };
  assessment_id: string;
  assessed_at: string;
  source_engine: string;
  change: ProposedChange;
  state_comparison: StateComparison;
  blast_radius: ChangeBlastRadius;
  simulation: ChangeSimulation;
  risk: ChangeRisk;
  cab_recommendation: CabRecommendation;
  scope: Record<string, string[]>;
  scope_excluded_resource_count: number;
  confirmed_cause: boolean;
  network_review?: NetworkFindingReview;
  network_review_subject?: string;
}

export interface ChangeAssessmentSummary {
  assessment_id: string;
  change_id: string;
  source: string;
  title: string;
  author: string;
  assessed_at: string;
  target_environment: string;
  resource_change_count: number;
  risk_score: number;
  risk_level: string;
  confidence: string;
  verdict: string;
  total_impacted_count: number;
  business_services: string[];
}

// --------------------------------------------------------------------------
// Patch remediation
// --------------------------------------------------------------------------

export interface AvailablePatch {
  patch_id: string;
  title: string;
  classification: string;
  severity: string;
  cve_ids: string[];
  reboot_required: boolean | null;
  published_at: string;
  /** Provenance of the availability claim, e.g. "derived:open-findings". */
  source: string;
  node_pool: string;
  current_version: string;
  target_version: string;
}

export type PatchOperation = "install_patches" | "node_image_upgrade";

export interface PatchTarget {
  target_id: string;
  name: string;
  inventory_kind: string;
  resource_type: string;
  subscription_id: string;
  subscription_connection: string;
  resource_group: string;
  environment: string;
  business_service: string;
  application: string;
  owner: string;
  region: string;
  criticality: string;
  os_family: string;
  reachable: boolean;
  internet_exposed: boolean;
  cve_count: number;
  critical_count: number;
  overdue_count: number;
  max_days_open: number;
  available_patches: AvailablePatch[];
  patchable: boolean;
  blocked_reason: string;
  requires_node_pool: boolean;
  operation: PatchOperation;
}

export interface PatchRun {
  run_id: string;
  target_id: string;
  inventory_kind: string;
  operation: PatchOperation;
  patch_ids: string[];
  state: string;
  requested_by: string;
  approved_by: string;
  reason: string;
  reboot_setting: string;
  dry_run: boolean;
  created_at: string;
  updated_at: string;
  provider: string;
  provider_job_id: string;
  message: string;
  subscription_id: string;
  subscription_connection: string;
  business_service: string;
  environment: string;
  details: Record<string, unknown>;
  terminal: boolean;
}

export interface PatchRunCreateRequest {
  target_id: string;
  patch_ids: string[];
  reason: string;
  approved_by?: string;
  reboot_setting?: "IfRequired" | "Never" | "Always";
  node_pool?: string;
  dry_run?: boolean;
}

export interface DurableEvidence {
  evidence_id: string;
  source_family: string;
  source_object_id: string;
  locator: string;
  resource_ids: string[];
  entity_ids: string[];
  observed_at: string;
  ingested_at: string;
  watermark: string;
  ingestion_status: string;
  provenance: Record<string, unknown>;
  freshness: Freshness;
  quality: string;
  availability: string;
  confidence: string;
  assertion: string;
  fingerprint: string;
  situation_id: string;
}

/** Exact-scope operator annotations and server-computed append eligibility. */
export interface SituationNotesState {
  schema_version: 1;
  situation_id: string;
  scope: Record<string, string[]>;
  revision: number;
  can_append: boolean;
  notes: Array<{
    note_id: string;
    revision: number;
    evidence_run_id: string;
    text: string;
    actor: string;
    created_at: string;
  }>;
}

export interface DurableSourceStatus {
  source_family: string;
  run_id: string;
  status: string;
  observed_at: string;
  ingested_at: string;
  watermark: string;
  query_version: string;
  requested_scope: Record<string, string[]>;
  provider_status: string;
  freshness: Freshness;
  availability: string;
  quality: string;
  error: string;
}

export interface DurableSituationLink {
  link_id: string;
  situation_id: string;
  entity_type: string;
  entity_id: string;
  relation: string;
  quality: "resolved" | "unresolved" | "degraded" | string;
  provenance: Record<string, unknown>;
}

export interface SituationAuditEvent {
  event_id: string;
  actor: string;
  action: string;
  scope_snapshot: Record<string, string[]>;
  timestamp: string;
  situation_id: string;
  evidence_ids: string[];
  source_references: string[];
  run_id: string;
}

/** Current-time interpretation of an explicit case/run-bound response-review declaration. */
export interface SituationResponseDeadline {
  state: "due" | "overdue" | "unknown" | "closed";
  reason: string;
  evaluated_at: string;
  policy_revision: number | null;
  declaration: {
    situation_id: string; evidence_run_id: string; due_at: string; reason: string;
    actor: string; declared_at: string; revision: number;
  } | null;
  authority: "none";
  interpretation: string;
  can_write?: boolean;
}

export interface DurableSituation {
  situation_id: string;
  resource_id: string;
  title: string;
  situation_type: string;
  lifecycle_state: string;
  severity: string;
  priority: "P1" | "P2" | "P3" | string;
  scope: Record<string, string[]>;
  owner: string;
  support_team: string;
  affected_resource_ids: string[];
  linked_evidence_ids: string[];
  started_at: string;
  last_observed_at: string;
  evidence_state: string;
  warnings: string[];
  contradiction_ids: string[];
  unknowns: string[];
  run_id: string;
  evidence?: DurableEvidence[];
  links?: DurableSituationLink[];
  source_status?: DurableSourceStatus[];
  response_deadline?: SituationResponseDeadline;
}

export type SoftwareSourceType = InventorySourceType | "unlinked";

export interface SoftwareInventoryGroup {
  key: string;
  software_name: string;
  software_version: string;
  install_count: number;
  source_types: SoftwareSourceType[];
  linked_count: number;
  unlinked_count: number;
  publishers: string[];
}

export interface SoftwareInventoryMachine {
  software_name: string;
  software_version: string;
  canonical_name: string;
  canonical_version: string;
  canonical_identity: string;
  raw_software_name: string;
  raw_software_version: string;
  raw_identity: { name: string; version: string };
  resource_id: string;
  machine_name: string;
  computer: string;
  source_computer_id: string;
  source_type: InventorySourceType | null;
  join_status: "linked" | "unlinked";
  resource_join_status: "linked" | "unlinked";
  subscription_id: string;
  resource_group: string;
  environment: string;
  publisher: string;
  software_type: string;
  observed_at: string;
  time_generated: string;
  evidence: InventoryEvidence[];
  mapping_id?: string;
  mapping_status?: SoftwareMappingStatus | "";
  mapping_revision?: number;
  mapping_method?: "deterministic" | "ai" | "operator" | "";
  mapping_confidence?: number;
  mapping_provenance?: Record<string, unknown> | null;
  mapping_source_timestamp?: string;
}

export interface SoftwareInventoryCollection extends InventoryGroupMetadata {
  groups: SoftwareInventoryGroup[];
  source_status: Record<string, InventorySourceStatus>;
  observed_at: string;
  query_version: string;
  generation_id: string;
  requested_scope: Record<string, string[]>;
}

export interface SoftwareInventoryDetail {
  group: SoftwareInventoryGroup;
  machines: SoftwareInventoryMachine[];
  source_status: Record<string, InventorySourceStatus>;
  observed_at: string;
  query_version: string;
  generation_id: string;
  requested_scope: Record<string, string[]>;
}

export type SoftwareMappingStatus = "suggested" | "approved" | "rejected";

export interface SoftwareMapping {
  mapping_id: string;
  raw_name: string;
  raw_version: string;
  publisher: string;
  raw_identity: { name: string; version: string; publisher: string };
  canonical_name: string;
  canonical_version: string;
  canonical_identity: string;
  method: "deterministic" | "ai" | "operator";
  confidence: number;
  status: SoftwareMappingStatus;
  provenance: Record<string, unknown>;
  source_timestamp: string;
  scope_predicate: Record<string, string[]>;
  revision: number;
  reason: string;
  created_at: string;
  updated_at: string;
}

export interface SoftwareMappingCollection {
  mappings: SoftwareMapping[];
  repository_revision: number;
  requested_scope: Record<string, string[]>;
}

// ---------------------------------------------------------------------------
// Resource health -- live CPU/network/disk utilization via Azure Monitor
// Metrics. Memory % and disk free % are not available from platform metrics
// for an ordinary VM (they require Azure Monitor Agent + Log Analytics guest
// counters), so every response names them in `unavailable_metrics` rather
// than omitting the fields silently.
// ---------------------------------------------------------------------------

export type ResourceHealthStatus = "critical" | "warning" | "healthy" | "unknown";

export interface MetricSeriesPoint {
  timestamp: string;
  value: number;
}

export interface ResourceUtilization {
  resource_id: string;
  resource_name: string;
  resource_type: string;
  subscription_id: string;
  resource_group: string;
  connection_id: string;
  cpu_percent: number | null;
  network_in_bytes: number | null;
  network_out_bytes: number | null;
  disk_read_bytes: number | null;
  disk_write_bytes: number | null;
  os_disk_queue_depth: number | null;
  memory_percent: number | null;
  disk_free_percent: number | null;
  status: ResourceHealthStatus;
  observed_at: string;
  error: string;
  unavailable_metrics: string[];
  cpu_series: MetricSeriesPoint[];
}

export interface ResourceHealthSummary {
  total: number;
  critical: number;
  warning: number;
  healthy: number;
  unknown: number;
}

export interface ResourceHealthSnapshot {
  resources: ResourceUtilization[];
  summary: ResourceHealthSummary;
  observed_at: string;
  warnings: string[];
  unavailable_metrics: string[];
  cached: boolean;
  cache_ttl_seconds: number;
}

/** Eight reported utilization measurements; null is not zero or healthy. */
export type RetainedHealthMetrics = Pick<ResourceUtilization,
  "cpu_percent" | "network_in_bytes" | "network_out_bytes" | "disk_read_bytes" |
  "disk_write_bytes" | "os_disk_queue_depth" | "memory_percent" | "disk_free_percent"
>;

/** Server acquisition receipt, with collection time distinct from retention time. */
export interface RetainedHealthObservation {
  observation_id: string;
  captured_at: string;
  started_at: string;
  finished_at: string;
  resource_observed_at: string;
  snapshot_observed_at: string;
  classification: ResourceHealthStatus;
  cached: boolean;
  cache_ttl_seconds: number;
  warning_count: number;
  unavailable_metric_count: number;
  metrics: RetainedHealthMetrics;
}

/** Latest 30 explicit receipts for an exact principal/scope/resource address. */
export interface ResourceHealthHistory {
  schema_version: 1;
  actor: string;
  scope: Record<string, string[]>;
  resource_id: string;
  revision: number;
  observations: RetainedHealthObservation[];
}

export type CopilotPageKind = "network" | "vulnerability" | "patch" | "incident" | "governance" | "remediation" | "resource" | "investigate";
export type CopilotSnapshotStatus = "ok" | "empty" | "unavailable" | "denied";
export interface CopilotSelectedResource { resource_id: string; resource_type: string; name?: string; attributes?: Record<string, string>; }
export interface CopilotFreshnessRecord { source: string; observed_at: string; status: "fresh" | "stale" | "partial" | "unavailable"; }
export interface CopilotScopeAuthorization { declared: Record<string, string[]>; authorized: boolean; }
export interface CopilotEvidenceRow { evidence_id: string; resource_id?: string; section: string; data: Record<string, unknown>; status: CopilotSnapshotStatus; observed_at?: string; }
export interface CopilotPageSnapshot {
  version: "1"; page_kind: CopilotPageKind; page_id: string;
  selected_resources: CopilotSelectedResource[]; filters: Record<string, string[]>;
  freshness: CopilotFreshnessRecord[]; scope: CopilotScopeAuthorization;
  evidence: CopilotEvidenceRow[]; question: string; rechecks: string[];
}
export type CopilotPageKindV2 =
  | "overview"
  | "network"
  | "vulnerability"
  | "patch"
  | "incident"
  | "compliance"
  | "exposure"
  | "cve_detail"
  | "defender_posture"
  | "kb_detail"
  | "patch_priorities"
  | "situations"
  | "situation_detail"
  | "changes"
  | "changes_predeploy"
  | "inventory"
  | "connections"
  | "connections_fabric"
  | "governance"
  | "identity"
  | "finops"
  | "remediation"
  | "resource_health"
  | "resource"
  | "services"
  | "service_detail"
  | "twin"
  | "copilot"
  | "investigate"
  | "agents";
export type CopilotSnapshotStatusV2 = "ok" | "empty" | "partial" | "unavailable" | "denied";
export type CopilotFreshnessStatusV2 = "fresh" | "stale" | "partial" | "unavailable";
export type CopilotEvidenceSeverity = "unknown" | "low" | "medium" | "high" | "critical";
export type CopilotEvidenceQuality = "unknown" | "low" | "medium" | "high";
export interface CopilotAzureEntityRef {
  type: "azure";
  resource_id: string;
}
export interface CopilotDomainEntityRef {
  type: "domain";
  namespace: string;
  kind: string;
  source_key: string;
}
export type CopilotEntityRef = CopilotAzureEntityRef | CopilotDomainEntityRef;
export interface CopilotObservationRef {
  type: "observation";
  source: string;
  source_key: string;
}
export type CopilotEvidenceIdentity = CopilotEntityRef | CopilotObservationRef;
export interface CopilotSnapshotCoverageV2 {
  visible_count: number;
  total_count: number;
  complete: boolean;
}
export interface CopilotSnapshotFreshnessV2 {
  source: string;
  observed_at: string;
  status: CopilotFreshnessStatusV2;
}
export interface CopilotSnapshotEvidenceV2 {
  evidence_id: string;
  source: string;
  status: CopilotSnapshotStatusV2;
  observed_at: string;
  resource_id: string;
  source_key: string;
  entity: CopilotEvidenceIdentity;
  claim_type: string;
  citations: string[];
  selected: boolean;
  direct: boolean;
  actionable: boolean;
  severity: CopilotEvidenceSeverity;
  quality: CopilotEvidenceQuality;
  data: Record<string, unknown>;
}
export interface CopilotMaterialClaimV2 {
  claim_id: string;
  evidence_refs: string[];
  requires_complete_coverage: boolean;
}
export interface CopilotEvidenceSnapshotV2 {
  version: "2";
  page_kind: CopilotPageKindV2;
  page_id: string;
  /** Normalized page filters that participate in retained-evidence identity. */
  filters?: Record<string, string[]>;
  /** Normalized page-local search/query text, distinct from the Copilot question. */
  query?: string;
  /** Content-derived immutable identity for this bounded evidence generation. */
  generation_id?: string;
  coverage: CopilotSnapshotCoverageV2;
  freshness: CopilotSnapshotFreshnessV2[];
  selected_entities: CopilotEntityRef[];
  evidence: CopilotSnapshotEvidenceV2[];
  material_claims: CopilotMaterialClaimV2[];
}
export interface CopilotPlanHint {
  specialist_id: string;
  tool: string;
  arguments: Record<string, unknown>;
}
export interface CanonicalCopilotRequest {
  contract_version: "1";
  question: string;
  requested_scope: ScopeSelection;
  snapshot: CopilotEvidenceSnapshotV2;
  thread_id?: string;
  expected_thread_revision?: number;
  hint?: CopilotPlanHint;
}
export interface CanonicalCopilotCitation {
  citation_id: string;
  source: string;
  status: string;
  observed_at: string;
  query_version?: string;
  resource_id: string;
}
export interface CanonicalCopilotToolResult {
  call_id: string;
  specialist_id: string;
  tool: string;
  status: CopilotSnapshotStatusV2;
  data: unknown;
  evidence: unknown[];
  warning: string;
}
/** Exact durable admission metadata; accepted is not a work-liveness claim. */
export interface CopilotRequestReceipt {
  request_key: string;
  status: "accepted_outcome_unconfirmed" | "completed";
  durability: "durable";
  thread_id: string;
  thread_revision: number;
}

/** Bounded authorized discovery; storage order is neither chronology nor a snapshot. */
export interface RetainedCopilotThreads {
  threads: Array<{ thread_id: string; thread_revision: number; durability: "durable" | "memory_only"; question: string; title_status: "visible" | "withheld_or_empty" }>;
  page: number;
  has_more: boolean;
  scan_limit_reached: boolean;
  order: "storage_listing";
  durability: "durable" | "memory_only";
}

/** Exact owned history remains historical even if it was the latest retained turn. */
export interface RetainedCopilotHistory {
  thread_id: string;
  thread_revision: number;
  durability: "durable" | "memory_only";
  observation_status: "historical";
  continuation_scope_match?: boolean;
  turns: Array<Record<string, unknown> & {
    question?: string;
    status?: string;
    observation_status: "historical";
    retained_at?: string;
  }>;
}

export interface CanonicalCopilotResult {
  contract_version: "1";
  status: CopilotSnapshotStatusV2;
  policy_status: "accepted" | "fallback";
  fallback_reason: string;
  selected_specialists: string[];
  selected_tools: string[];
  tool_results: CanonicalCopilotToolResult[];
  uncertainty: string[];
  coverage: CopilotSnapshotCoverageV2;
  citations: CanonicalCopilotCitation[];
  synthesis?: CanonicalInvestigationSynthesis | null;
  thread_id: string;
  thread_revision: number;
  mutation_authorized: false;
}

/**
 * One conditional executive-synthesis claim: a cited, evidence-closed
 * conclusion. Every claim's {@link evidence_refs} point only at identifiers a
 * specialist reported, so the narration never introduces uncited authority.
 */
export interface CanonicalSynthesisClaim {
  finding_id: string;
  summary: string;
  evidence_refs: string[];
  confidence: Confidence;
  freshness: string;
  uncertainty: string[];
}

/**
 * The conditional executive synthesis that accompanies a canonical turn.
 * `status` is `"synthesized"` only when a citation-closed narration ran;
 * `"degraded"` (narrator withheld) and `"skipped"` (single-domain) keep the
 * specialists' own deterministic findings visible instead of inventing text.
 */
export interface CanonicalInvestigationSynthesis {
  status: "synthesized" | "deterministic" | "degraded" | "skipped" | string;
  reason: string;
  mode?: string;
  narration?: string;
  compatibility_answer?: {
    text: string;
    agent_name: string;
    model: string;
    grounded: boolean;
    agent_version?: string;
  } | null;
  coordinator?: {
    name: string;
    version: string;
    planned: boolean;
    delegation_mode?: "governed_local_tools";
  };
  domain_count: number;
  claims: CanonicalSynthesisClaim[];
  warning: string;
}

/**
 * Canonical result semantics shared by every dedicated Copilot surface. These
 * fields are present when the server routes through the canonical
 * OrchestrationService; they are optional so a legacy projection still types.
 */
export interface CanonicalInvestigationSemantics {
  contract_version?: "1";
  thread_id?: string;
  thread_revision?: number;
  selected_specialist?: string | null;
  selected_specialists?: string[];
  selected_tools?: string[];
  policy_status?: "accepted" | "fallback";
  fallback_reason?: string;
  coverage?: CopilotSnapshotCoverageV2;
  freshness?: Array<{ source: string; observed_at: string; status: string }>;
  citations?: CanonicalCopilotCitation[];
  uncertainty?: string[];
  synthesis?: CanonicalInvestigationSynthesis | null;
  mutation_authorized?: false;
}

export interface CopilotContextFinding {
  finding_id: string; resource_ids: string[]; check_id: string; policy_id: string; source_status: string;
  status: "verified" | "hypothesis" | "partial" | "unavailable" | "denied"; summary: string;
  evidence_refs: string[]; confidence: Confidence; uncertainty: string[]; stale: boolean;
  next_check: string; actionable: boolean;
}
/** Citation-validated executive finding; recommendations never authorize execution. */
export interface CopilotExecutiveClaim {
  finding_id: string;
  summary: string;
  evidence_refs: string[];
  confidence: string;
  freshness: string;
  uncertainty: string[];
  next_check: string;
  actionable: boolean;
}

/** Executive diagnostics are distinct from the legacy planner's fallback status. */
export interface CopilotExecutiveSynthesis {
  mode?: "foundry" | "deterministic";
  status?: string;
  agent?: string;
  warning?: string;
  degraded_reason?: string;
  provider_error_reason?: string;
  claims?: CopilotExecutiveClaim[];
}

export interface CopilotContextResult {
  page_kind: CopilotPageKind; page_id: string; snapshot_hash: string; stages: string[];
  selected_agents?: AutonomousAgent[]; orchestration?: AgentOrchestrationDecision;
  findings: CopilotContextFinding[]; tool_calls: Array<{ tool: string; arguments: Record<string, unknown>; status: CopilotSnapshotStatus; data: unknown; evidence: EvidenceItem[]; warning: string; }>;
  synthesis_mode?: "foundry" | "deterministic"; synthesis_agent?: string;
  synthesis: { mode?: "foundry" | "deterministic"; narration?: string; warning?: string; text?: string; agent_name?: string; model?: string; grounded?: boolean; executive?: CopilotExecutiveSynthesis } | null;
  warnings: string[]; ledger_id?: string;
}
