# Phase 14: Agent-led Ontology Maintenance — Research

**Researched:** 2026-10-19  
**Domain:** Agent-led ontology evidence/proposals, Fabric native-agent capability boundaries, governed publication and definition migration  
**Confidence:** MEDIUM — current first-party contracts reviewed; unattended native-agent operation is not established.

<user_constraints>
## User Constraints

There is no Phase 14 CONTEXT.md in the phase initialization result. The following is the controlling user scope, not a new set of locked decisions invented by research. [CITED: user request, 2026-10-19; phase initialization this session]

DATA_f7a83d12_START
> User request verbatim: "plan and work towards using ontology agent as the autonomous ontology-maintenance mechanism". Execute research for NEW Phase14 agent-led-ontology-maintenance. Write .planning/phases/14-agent-led-ontology-maintenance/14-RESEARCH.md; include Validation Architecture and implementation-ready concrete capability gates. Read .planning/STATE.md, Phase13 plans/contracts and current src/ontology_discovery curator/coordinator/publisher/runtime and native ontology publication paths, Phase03.8 context/research (do not rewrite existing plans). Use first-party docs to verify native Fabric Ontology Agent capabilities: unattended/scheduled/headless API, supported auth incl SPN/MI/delegation, proposal/schema edit/Act operations, preview limits, new TMDL vs legacy definition publication. Cite URLs and distinguish observed delegated UI/MCP success from official automation support. Never infer browser session reuse enables production unattended access. Compare using native Fabric agent as planner via supported interface versus existing Foundry prompt/hosted curator. Target architecture: agent-led evidence/proposals with deterministic validation, explicit scope, evidence-grounded relationships, existing least-privilege fenced publisher and schema migration approvals; automatic policy-allowlisted updates only after measured acceptance, no raw model write authority. Existing native copy bb479201… uses163TMDLparts; original191c9b47… uses legacyJSON and current publisher must not be retargeted blindly. Tenant262a3a77… subscription890c9bfc…; corrected environment prerequisite repair being done by Unified Deployment; no duplicate deploy/definitions/grants/probes. Phase13 Plan20/21 and03.7/03.8 gates remain unchanged. Planning/offline work permitted before gated deployment. Keep bounded 1 research deliverable; no commits/branches/cloud mutation. Return concise key findings, blockers, exact implementation tracer recommendation. Do not delegate further.
DATA_f7a83d12_END

Inherited Phase 03.8 boundaries remain applicable to its consumers; Phase 14 does not amend that phase's deferred autonomous acceptance or its execution prerequisites. In particular, its existing decisions state: [VERIFIED: .planning/phases/03.8-native-fabric-iq-adoption/03.8-CONTEXT.md:49-100]

DATA_5ac24e91_START
> - `InventoryReadPort` remains the only resource identity authority.
> - The API derives and enforces effective scope before any native Fabric IQ or
>   Data Agent call.
> - No browser-provided token becomes backend authority.
> - No promotion occurs without passing deterministic security/contract tests,
>   an offline reference set, live canary evidence, and human review of
>   disagreements.
DATA_5ac24e91_END
</user_constraints>

## Summary

**Use an agent to lead evidence assessment and proposals, not to own truth, authorization, scheduling, approval, or writes.** Microsoft's current native Ontology Agent documents discovery, draft generation, validation, data querying, and schema-improvement patches in default Plan mode, followed by explicit Act-mode application. It is a delegated, in-item chat experience. Its documentation does not establish an unattended scheduler or public conversation/Plan/Act automation API. The separate ontology MCP is a documented programmatic interface, but Microsoft explicitly says service principals currently cannot access it. Treat native unattended maintenance as **capability-gated**, not as a deployment-ready replacement for the existing curator. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent] [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server]

Definition automation is different: official ontology get/update-definition REST operations support users, service principals, and managed identities, and the new definition specification explicitly supports TMDL publication. That permits a deterministic publisher to manage definitions under appropriate approvals; it does **not** grant the native agent headless planning or Act support. The old JSON publisher cannot safely be pointed at the new TMDL item merely because both are Ontology items. [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/get-ontology-definition] [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/update-ontology-definition] [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-definition]

**Primary recommendation:** Start with an offline, proposal-only tracer at the existing curator protocol: one server-scoped evidence batch → planner response → strict relationship parser → deterministic policy → durable review → unchanged deterministic candidate. Keep the native provider disabled until supported identity/interface and machine-readable proposal gates pass. Reuse the Foundry prompt curator as the executable baseline; do not add a second scheduler or hosted deployment. Schema changes use a separate typed migration/review lane. [ASSUMED: A1, proposed Phase 14 design]

## Architectural Responsibility Map

The following is the recommended responsibility allocation, not a claim that new components already exist. [ASSUMED: A1]

| Capability | Primary tier | Secondary tier | Responsibility boundary |
|---|---|---|---|
| Due runs, cancellation, restart, fairness | Backend coordinator | Durable storage | Retain the existing coordinator and leases; no browser or agent conversation as scheduler. |
| Identity and effective scope | Backend authorization / inventory | Entra | Resolve scope and endpoints before invoking any provider; never take scope from model output. |
| Evidence discovery and proposal reasoning | Agent provider | Backend evidence tools | Agent selects useful evidence within bounded, authorized reads; output remains untrusted. |
| Native ontology query/planning enrichment | External Fabric | Backend adapter | Only a supported interface and supported identity; no private browser conversation endpoint. |
| Exact edge support, freshness, vocabulary, contradiction checks | Backend policy | Authoritative evidence storage | Model confidence is never an authorization input. |
| Review and schema migration authorization | Backend review workflow | Human stewards | Relationship review does not authorize schema edits or item cutover. |
| Generation stage/promote/rollback | Separate publisher | OneLake / Fabric | Preserve exclusive write credentials, fencing, pointer preconditions and audit. |
| Native TMDL definition publication | Publisher-owned format adapter | Fabric item API | Explicit target/format binding and migration approval; not curator-side Act. |

## Project Constraints (from copilot-instructions.md)

The configured instructions file is the repository's GitHub instructions file. Its actionable directives, also present in AGENTS.md, are quoted below. The research recommends no cloud calls or mutations and no delegation. The available tool set has no `ask_user`; the caller receives the next planning step in the final response instead. [VERIFIED: .github/copilot-instructions.md:1-18]

DATA_92cd480e_START
> - Do not apply GSD workflows unless the user explicitly asks for them.
> - Use `/Users/jasonmba/.nvm/versions/node/v22.23.2/bin/azmcp` via the `bash` tool to make Azure MCP tool calls.
> - Prefer Azure MCP for Azure best-practice guidance, documentation lookup, resource inspection, diagnostics, and other supported read-only operations.
> - Discover the CLI's supported commands and arguments with its built-in help before invoking an unfamiliar operation; do not invent command names or flags.
> - Use standard Azure CLI (`az`) via `bash` when Azure MCP does not support the required operation or when deterministic deployment scripting is required.
> - Do not perform mutating Azure operations unless the user explicitly requests the mutation.
DATA_92cd480e_END

Also preserve the GSD-specific directives: invoke matching skills for explicit commands; prefer matching agents if delegation is required; offer the next step after a deliverable. Here the user's explicit no-delegation and single-deliverable boundaries govern. Azure MCP help was inspected; first-party documentation was fetched directly, with no tenant resource calls. [CITED: user request, 2026-10-19] [VERIFIED: AGENTS.md:1-18]

## Official Capability Findings

### Four surfaces that must not be conflated

| Surface | Documented operation | Authentication and lifecycle | Phase 14 disposition |
|---|---|---|---|
| Native Ontology Agent UI | Discover sources/sample rows; draft entities, relationships and bindings; validate; explain/query; propose improvement patches; apply after switching to Act. Patches preserve stable IDs. | Uses the user's delegated identity. Viewer supports explanation/query; first-definition creation, improvement and application need Contributor or higher. Browser-session conversation, ends on refresh/tab close, maximum 24 hours. | Useful proposal reference and attended planning experience. Not evidence of unattended service operation. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent] |
| Ontology MCP | Public MCP endpoint for external agents to interact with ontology. | Official known-issue note says Service Principal access currently cannot be used. Foundry integration documents delegated BYO Entra/OBO or managed OAuth. Managed OAuth is not managed identity. | Supported delegated query/planning enrichment is a separate mode; not yet an unattended native-curator backend. MI-only access is not established by the reviewed ontology MCP docs. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server] [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq] |
| Foundry Fabric IQ tool | Server-side delegation of natural-language queries; ontology NL2Ontology processing and synthesized results. Python, C#, JavaScript and REST examples are documented. | Ontology uses delegated authentication; synchronous tool calls. Direct service-principal bearer and long-running/background support in that guide belong to **Data Agent MCP**, not ontology MCP. | Candidate supported enrichment transport, not proof it exposes native UI draft/patch/Act contracts. [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq] |
| Ontology item REST API | Get and replace public definition; LRO handling; TMDL definition supported for new experience. | Get and update explicitly support User, Service Principal and Managed identities. Both document ontology read/write permission; delegated scope is `Item.ReadWrite.All`. | Deterministic publisher-only operation after format, target, RBAC and migration approvals. Never infer agent auth support from this API's identity table. [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/get-ontology-definition] [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/update-ontology-definition] |

### Unattended, scheduled and headless verdict

**Not established, rather than universally impossible.** No supported native-agent scheduling API, headless conversation lifecycle, machine proposal-export schema, or public Plan/Act automation contract was identified in the reviewed agent guide, ontology MCP guide, Foundry integration guide, and definition API references. Public ontology MCP means programmatic interaction exists, but does not prove UI authoring operations are exposed. A future documented interface can reopen this gate; private UI endpoints, copied cookies, refreshed browser sessions, ROPC, or a service account impersonating an operator do not. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent] [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server] [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq]

**Least-privilege consequence:** even get-definition is documented as requiring ontology read/write permission. Do not give the planner that credential simply to inspect schema. Supply a sanitized, publisher-owned captured definition snapshot through an authorized read projection instead; keep item definition credentials confined to the approved publisher/security workflow. [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/get-ontology-definition] [ASSUMED: A1, snapshot projection design]

### Preview limits that affect planning

- One ontology and one workspace per conversation; explicit scope clarification is documented, but conversation scoping is not this application's tenant/subscription authorization. Queries default to at most 1,000 rows for KQL/SQL/GQL and 200 for DAX. Those limits do not establish exhaustive relationship-discovery coverage. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent]
- Native agent preview discovers/binds Lakehouse and Eventhouse data. It can read semantic-model context through XMLA and query DAX, but the agent guide says it does not directly bind ontology entities to semantic models during preview. Do not confuse wider ontology-item source support with agent-authoring support. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent] [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/overview]
- Agent changes apply in place; the agent guide says there is no built-in rollback and earlier definitions must be reapplied. Ontology named-version restore is separately documented in the overview; neither substitutes for the project's fenced publication rollback. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent] [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/overview]
- Current known issues: inherited-child instance querying through a parent is unavailable, including MCP; `ask_ontology` does not consider rules in its answer although listing rules is available. Rules must therefore not be treated as enforced governance policy merely because the agent can list them. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent]
- Conversation data might be retained for up to two days; no customer-managed keys for conversation data. Capacities outside US/EU require the documented cross-region processing tenant setting. This is a platform statement, **not** project retention approval or permission to change tenant settings. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent]
- Fabric IQ integration is preview, without SLA and not recommended by Microsoft for production workloads. Preview-risk acceptance must remain an explicit governance decision. [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq]

## Observed Evidence Versus Automation Support

The STATE records delegated native UI and MCP query success, including an independently checked aggregate. This research read that record; it did not rerun sessions, inspect unretained browser receipts, or perform any cloud probe. Its latest entry supersedes earlier empty-response/403 entries only for the stated observed query behavior. [VERIFIED: .planning/STATE.md:119-146]

DATA_c184bf96_START
> Native ontology MCP data querying also succeeds in two fresh initialized
> sessions at 07:34Z and 07:35Z. Both ask_ontology calls use the live-advertised
> request argument, return nonempty JSON-RPC results with isError=false, and
> report the executed COUNT(*) SQL and application_instance_count = 1.
>
> Read-only diagnostic acceptance is distinct from
> production readiness, unattended identity support, and phase completion.
DATA_c184bf96_END

The recorded UI improvement assessment produced suggestions, not mutations. In particular, do not delete the intentional inverse host/member relationships on model advice. The builder explicitly emits both: [VERIFIED: src/ontology/relationship_builder.py:325-327]

DATA_4b9dc128_START
```python
for application in applications:
    connect(asset, "member_of", application, "resource_tag")
    connect(application, "hosted_on", asset, "resource_tag")
```
DATA_4b9dc128_END

## Current Code Seams and Implementation Gaps

### 1. Use the curator seam, not a second orchestrator

The existing coordinator accepts a proposal-only protocol; its essential signature is: [VERIFIED: src/ontology_discovery/contracts.py:387-393]

DATA_63d290ef_START
```python
class Curator(Protocol):
    """Produce advisory proposals only; no publication operation is exposed."""

    async def propose(
        self, run: Mapping[str, Any], evidence: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...
```
DATA_63d290ef_END

BoundedEvidenceProcessor collects, splits, persists, checks cancellation/source-generation identity, and invokes this seam. Production composition currently binds the concrete Foundry curator and explicitly constructs shadow policy. Generalize injection/type annotations only as needed; do not relocate durable scheduling into an agent. The production constructor's exact boundary is `self.policy = ProposalPolicy(shadow_mode=True)`. [VERIFIED: src/ontology_discovery/coordinator.py:174-257; src/ontology_discovery/runtime.py:528-554]

Preserve the existing per-batch resource bounds and separately bounded attempts below. Apply an outer run deadline as well; a per-attempt timeout does not bound nested retry/repair work by itself. [VERIFIED: src/ontology_discovery/contracts.py:21-23; src/ontology_discovery/curator.py:31-38,486-540]

DATA_43ab6c91_START
```python
MAX_CHANGED_ENTITIES = 50
MAX_CANDIDATE_PAIRS = 200
MAX_EVIDENCE_RECORDS = 40
REQUEST_TIMEOUT_SECONDS = 60.0
MAX_TRANSPORT_RETRIES = 2
MAX_REPAIR_ATTEMPTS = 2
RETRY_BACKOFF_SECONDS = 0.5
MAX_INPUT_TOKENS = 8_000
NORMAL_OUTPUT_TOKENS = 1_200
HARD_MAX_OUTPUT_TOKENS = 2_000
```
DATA_43ab6c91_END

### 2. Existing relationship proposals are not schema patches

Current closed relationship output uses the following exact union values; it has no definition-edit or migration operation. Keep this contract intact rather than squeezing native patch prose into it. [VERIFIED: src/ontology_discovery/contracts.py:26-65]

DATA_092cf8ab_START
```python
model_config = ConfigDict(extra="forbid", strict=True)
disposition: Literal["propose", "needs_review"]
status: Literal["proposals", "insufficient_evidence"]
```
DATA_092cf8ab_END

The parser validates the complete JSON document, batch identity, endpoint membership, known evidence references and mutation tripwires. Preserve it for relationship output. A new schema-proposal envelope needs separate typed operations, base-definition fingerprint, target item/format, preserved IDs, binding diffs, evidence references and steward approvals; it must not be executable TMDL or arbitrary JSON Patch supplied by a model. [VERIFIED: src/ontology_discovery/curator.py:294-346] [ASSUMED: A1, new schema proposal design]

### 3. Evidence must become policy-grade before model-led novelty is useful

Production currently derives candidate pairs from existing deterministic relationships and builds each evidence record with only the fields shown below. It also calls the incremental classifier with an empty prior hash mapping. This can exercise bounded shadow curation; it does not demonstrate novel discovery, multi-source corroboration, or a true persisted incremental baseline. [VERIFIED: src/ontology_discovery/runtime.py:574-630]

DATA_b214fe39_START
```python
previous_row_hashes={},
```
```python
evidence_records = [
    {
        "scope": scope,
        "evidence_id": "E-" + _hash_json(row)[:20],
        "entity_ids": [
            str(row.get("subject_id") or ""),
            str(row.get("object_id") or ""),
        ],
        "source": "authoritative_inventory",
    }
    for row in relationships
]
```
DATA_b214fe39_END

Policy requires exact endpoints/type/predicate, source generation, freshness, positive support, non-contradiction, and independent corroborating sources. Its relevant exact keys/guard are quoted here. Add genuine source-derived support rather than stamping these fields onto unsupported inventory edges or counting two wrappers around the same record as two sources. [VERIFIED: src/ontology_discovery/policy.py:94-109,169-201,299-313]

DATA_a73e12cd_START
```python
minimum_corroborating_sources: int = 2,
```
```python
evidence.get("source_generation_id")
evidence.get("contradicts")
evidence.get("supports") is not True
str(evidence.get("subject_id") or "").strip().casefold()
str(evidence.get("object_id") or "").strip().casefold()
str(evidence.get("source") or "").strip().casefold()
```
```python
if str(value.get("freshness") or "").strip().casefold() not in _FRESH_STATES:
    return False
```
DATA_a73e12cd_END

### 4. Publication has two separate boundaries

The generation publisher stages and verifies immutable content, records audit, rechecks lease/source/preconditions, performs pointer CAS, checks consumers and attempts rollback on failure. It explicitly rejects model-derived relationships in Phase 13. Preserve these exact checkpoints and consumer families: [VERIFIED: src/ontology_discovery/publisher.py:21-25,105-122,228-285]

DATA_e1b26f45_START
```python
APPROVED_PUBLICATION_CHECKPOINTS = frozenset(
    {"approve-pointer-cutover", "approve-publisher-rbac"}
)
CONSUMER_FAMILIES = ("api", "fabric", "agent", "export", "semantic")
```
```python
if validation.model_derived_relationships:
    raise PublicationSafetyError(
        "model-derived relationships are forbidden in Phase 13 shadow publication"
    )
```
DATA_e1b26f45_END

Fabric materialization is a separate callback into sync. The publisher CLI's current compatibility callback only reads the staged generation and repeats its local manifest/validation result across all consumer families. Do not present that callback as independently measured live convergence; Plan 20/21 still require direct deployed evidence. [VERIFIED: src/ontology_discovery/publisher_cli.py:135-175; src/fabric/sync_service.py:251-281] [CITED: .planning/phases/13-autonomous-ontology-discovery-and-fabric-synchronization/13-20-PLAN.md; .planning/phases/13-autonomous-ontology-discovery-and-fabric-synchronization/13-21-PLAN.md]

The native definition route is runtime construction of the legacy ontology publisher → sync's ontology publish method → manager get/update-definition. Inventory and topology binders both construct old-format parts. Relevant literal paths are emitted by the builders, not guessed filesystem locations: [VERIFIED: src/fabric/runtime.py:489-496; src/fabric/sync_service.py:2327-2349; src/ontology/ontology_publisher.py:156-184,222-225; src/fabric_pipelines/ontology_binding.py:104-129,164-170]

DATA_d6e90a4c_START
```python
_part("definition.json", {}),
```
```python
f"EntityTypes/{entity_id}/definition.json",
```
```python
f"RelationshipTypes/{relationship_id}/definition.json",
```
DATA_d6e90a4c_END

## Native Definition Compatibility and Migration

The recorded new copy is a separate item and retains the old Lakehouse bindings. The source record states: [VERIFIED: .planning/STATE.md:235-245]

DATA_75eac139_START
> created Operational_Context_Ontology_v2_NewExperience, item
> bb479201-8ab1-4fde-ab6c-9f9a16477115, through Fabric's Create copy UI.
> Items API and getDefinition confirm persistence. All 42 entity names,
> 72 relationship names and 114 source tables match the original; every migrated
> table still references the original operational_context_graph_v2 Lakehouse.
> The copy uses 163 TMDL parts rather than the original 230 JSON parts.
> Do not retarget the legacy publisher without explicit format compatibility work.
DATA_75eac139_END

The user's original-item prefix is `191c9b47…`; this research does not invent a full identifier from the prefix or infer active publication bindings from display names. [CITED: user request, 2026-10-19]

New ontology is TMDL with ontology-specific TMSL++ extensions, including entities, entity relationships, namespaces and rules. Native tabular relationships and ontology entity relationships are distinct collections. The service synthesizes some defaults on write and elides default-valued properties on read. A byte-equality assumption across write/read can therefore be wrong even when semantics match. Legacy definitions remain JSON under a separate official specification. [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-definition] [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-old-definition]

**Prescribed migration gate:** No target-ID swap until a publisher-owned adapter can classify the captured definition, preserve unknown/unmodified parts and stable identifiers, validate ontology extensions, compare normalized semantics, retain an exact predecessor, and prove replay/readback plus restore in an approved non-production target. Treat mismatched/unknown/mixed formats as a hard denial. Keep schema migration approval separate from pointer/RBAC checkpoints and relationship review. A snapshot fingerprint recheck is necessary but must not be mislabeled as Fabric-native transactional CAS: the reviewed update-definition operation documents replacement, not an item-level ETag conditional-write guarantee. Establish exclusive-writer behavior and failure recovery explicitly before enabling native schema writes. [ASSUMED: A1, proposed controls] [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/update-ontology-definition]

Do not strip TMDL down to the legacy inventory schema: that could lose rules, namespaces, metrics, descriptions or custom bindings. Do not assume a generic semantic-model TMDL serializer understands ontology-only syntax. Microsoft documents new-experience public API/Git/deployment-pipeline support, but the reviewed operation examples still show legacy JSON; use the dedicated new-definition specification and target-specific fixture evidence, not the example's old body. [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-definition] [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/update-ontology-definition]

The current overview announces legacy-experience retirement on January 31, 2027 and instructs migration by creating a separate copy and reconnecting consumers/recreating rules as needed. This is a planning deadline, not permission to repeat migration or cut over now. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/overview]

## Standard Stack

**No new installation or upgrade is needed for the offline tracer.** Reuse the current Python environment and locked dependencies; latest registry versions below are informational, not upgrade recommendations. Registry versions/dates were queried through PyPI JSON and `pip index versions` this session. Package legitimacy results are preserved, not upgraded to a clean verdict merely because a package exists. [CITED: https://pypi.org/pypi/azure-ai-projects/json] [CITED: https://pypi.org/pypi/azure-identity/json] [CITED: https://pypi.org/pypi/httpx/json] [CITED: https://pypi.org/pypi/pydantic/json] [CITED: https://pypi.org/pypi/pytest/json]

All five package names below carry **[WARNING: flagged as suspicious — verify before using.]** under the automated seam. Continue existing tested usage; any new install, environment rebuild requiring installation, or upgrade must first receive a `checkpoint:human-verify` task. [CITED: package-legitimacy seam result, 2026-10-19]

| Existing dependency | Reuse version | Current PyPI / release UTC | Role and authoritative name source |
|---|---|---|---|
| `azure-ai-projects` | Locked quote `version = "2.4.0"`; not installed in current local venv. [VERIFIED: uv.lock:1284-1286] | 2.9.0 / 2026-10-17 03:57 | Supported Foundry integration option, not needed for fixture-only tracer. [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq] |
| `azure-identity` | Locked quote `version = "1.25.3"`; local metadata agrees. [VERIFIED: uv.lock:1385-1387] | 1.26.0 / 2026-10-01 14:17 | Workload credential provider; does not bypass ontology MCP identity restrictions. [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq] |
| `httpx` | Local metadata 0.28.1. [CITED: local importlib.metadata probe, 2026-10-19] | 0.28.1 / 2024-12-06 15:37 | Reuse async transport and mock transport. [CITED: https://www.python-httpx.org/] |
| `pydantic` | Local venv metadata 2.13.4; do not confuse with global Python's 2.13.5. [CITED: local interpreter metadata probes, 2026-10-19] | 2.14.1 / 2026-10-11 18:37 | Existing strict contracts and whole-document validation. [CITED: https://docs.pydantic.dev/latest/concepts/strict_mode/] |
| `pytest` | Local metadata 9.1.1. [CITED: local importlib.metadata probe, 2026-10-19] | 9.1.1 / 2026-06-19 10:58 | Existing deterministic tests. [CITED: https://docs.pytest.org/en/stable/how-to/plugins.html] |

### Package Legitimacy Audit

Read-only seam checks were run on PyPI for the existing reusable stack even though no installation is recommended. Latest-release age below is not the package's first-publication age. No package receives a registry-verified clean label. [CITED: package-legitimacy seam result, 2026-10-19]

| Package | Registry | Latest release age | Downloads | Source repo from seam | Verdict | Disposition |
|---|---|---|---|---|---|---|
| azure-ai-projects | PyPI | ~2 days | unknown | not returned | SUS: too-new, unknown-downloads, no-repository | Retain existing lock; human verification before any install |
| azure-identity | PyPI | ~18 days | unknown | not returned | SUS: too-new, unknown-downloads, no-repository | Same |
| httpx | PyPI | ~22 months | unknown | github.com/encode/httpx | SUS: unknown-downloads | Same |
| pydantic | PyPI | ~8 days | unknown | github.com/pydantic/pydantic | SUS: too-new, unknown-downloads | Same |
| pytest | PyPI | ~4 months | unknown | github.com/pytest-dev/pytest | SUS: unknown-downloads | Same |

**SLOP removals:** none. **SUS:** all five above. These are tool limitations/signals, not a finding that Microsoft's SDKs or the established libraries are malicious. Official package-name documentation was cross-checked; that does not erase the seam verdict. No Node.js package or postinstall execution is proposed. [CITED: package-legitimacy seam result, 2026-10-19]

### Provider comparison

| Planner option | Strongest case | Limitation | Recommendation |
|---|---|---|---|
| Native Fabric agent through a supported interface | Own ontology/source context, proposal-first schema evolution, previews, stable-ID patches. | UI authoring is documented; native unattended authoring contract is not. MCP SPN restriction and delegated user lifecycle remain. | Desired gated provider; attended/native fixture evidence must be labeled as such. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent] |
| Existing Foundry prompt curator | Already bounded, version-pinned in requests, proposal-only and locally validated. | Current runtime evidence needs enrichment; agent responses remain untrusted. | Baseline implementation now; preserve the existing read-only tool allowlist. [VERIFIED: src/ontology_discovery/curator.py:423-504; src/ontology_discovery/runtime.py:574-650] |
| Foundry hosted curator | Custom code/protocols, dedicated Entra identity, managed execution and observability. | New lifecycle/hosting responsibilities; hosting does not grant ontology delegated access or schema-write authority. | Do not rehost for this tracer. Revisit only for measured orchestration needs, separately approved. [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agents] |

## Architecture Patterns

### System data flow

Recommended conceptual architecture; the native-provider branch remains closed until its gates pass. This is not a file diagram or a claim of deployed topology. [ASSUMED: A1]

```text
Due connection / approved run intent
       |
       v
Existing coordinator: reauthorize scope, lease, source generation
       |
       v
Inventory + authorized source evidence -> bounded durable evidence batch
       |
       v
Provider capability/identity gate
       | supported                         | native unsupported
       v                                   v
Native proposal adapter              Existing Foundry curator
       \                                   /
        +---- untrusted structured proposals ----+
                                                 |
                       +-------------------------+
                       v
             Deterministic validation and policy
                  /                       \
      relationship proposal          schema-change proposal
             |                             |
      durable review/shadow       migration review + format/target checks
             |                             |
      acceptance/release gate      explicit schema approval
             \                             /
              +---- separate fenced publisher ----+
                            |
              stage -> validate -> materialize -> recheck -> CAS
                            |
                  independent consumer checks
                     /                \
                   pass            fail/rollback
```

### Recommended project structure and component ownership

Use the existing ontology-discovery package as the home for provider contracts and composition; keep native definition codecs with ontology publication code. The following new paths are **proposed**, not existing verified files. [ASSUMED: A2]

| Proposed implementation location | Responsibility |
|---|---|
| `src/ontology_discovery/planner_capabilities.py` | Versioned supported-interface/identity matrix; fail closed before any native request |
| `src/ontology_discovery/native_curator.py` | Optional proposal-only adapter; no writer, secrets persistence, scheduler or Act endpoint |
| `src/ontology_discovery/schema_proposals.py` | Closed schema-diff proposal and approval binding, separate from relationship batches |
| `src/ontology/definition_compatibility.py` | Captured-part format detection, preservation and semantic comparison; no generic regex rewrite |
| Existing runtime/coordinator seams | Provider injection, durable evidence/proposals and policy; retain scheduler and dispatch boundaries |

### Concrete capability gates

These gate labels are proposed planning identifiers, **not existing requirement IDs, enum values or release states**. Every gate needs a source/identity/target/version-bound receipt; a missing field means closed, not an assumed pass. No live gate is to be exercised by this research or duplicated alongside Unified Deployment. [ASSUMED: A1] [CITED: user request, 2026-10-19]

| Gate | Exact acceptance evidence | Current disposition / permitted work |
|---|---|---|
| G14-01 Supported native invocation | First-party public interface for the precise requested operation; supported protocol, input/output schema, version, timeout, retry and cancellation semantics. For unattended mode, explicit noninteractive identity support, not UI access. | Native unattended CLOSED: not established; ontology MCP SPN restriction is explicit. Offline fakes/fixtures only. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server] |
| G14-02 Identity, authorization and scope | Operation-specific support for SPN/MI or properly governed delegated lifecycle; no browser session dependency; server-fixed tenant/subscription/workspace/item/source allowlist; scoped denial tests; in-memory tokens and redacted errors. | Delegated observed success is not an unattended pass. No new grants/probes. [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq] |
| G14-03 Machine-readable advisory output | Complete, bounded proposal with actual source citations; exact endpoint/direction/predicate; base/source generation; invalid output rejected. No inferred citations, model-supplied scope, arbitrary queries or schema mutation payloads. | Existing relationship parser reusable; native authoring/export contract unestablished. |
| G14-04 Evidence-grounded novelty | One proposed relationship absent from baseline but supported by two genuinely independent, fresh, same-scope sources; unsupported lookalike pair abstains; direction and endpoint identity independently checked. | Offline implementation permitted. Current production evidence projection must be enriched, not policy weakened. |
| G14-05 Restart-safe advisory lifecycle | Persisted batch, provider/version/response provenance, proposal identity, policy result and review survive independent process reconstruction. Duplicate delivery produces identical identity and no duplicate decision. Stale generation/cancelled work cannot progress. | Exercise real local stores, not only a toy harness. |
| G14-06 Schema/format approval | Captured old/new fixtures; unknown format denial; stable IDs and all untouched parts/bindings preserved; normalized no-op round trip; base fingerprint conflict; explicit migration approvals; exact predecessor/restore evidence. | Offline compatibility work permitted; no definition call or target retargeting. |
| G14-07 Corrected-target deployment prerequisites | Consume accepted prerequisite receipts from Unified Deployment; exact deployed identity/template/root evidence and fresh governed lifecycle. Plan 20 finalization must pass before Plan 21; downstream execution gates remain intact. | CLOSED pending upstream acceptance; do not redeploy, regrant, recreate copy, rerun drills or repair the environment here. |
| G14-08 Measured admission | Existing pair-specific shadow/quality/approval gates, current source/policy/model-bound evaluation, independent adjudication, explicit scope allowlist and reversible enablement. No model-generated edge may enter a candidate while Phase 13 shadow is enforced. | CLOSED. Eligibility evidence does not activate publication, and a test-only release flag is not a production interface. |
| G14-09 Publication and consumer recovery | Exclusive least-privilege publisher; complete validation/audit/fence/predecessor checks; bounded native materialization; stale-writer rejection; independently observed five-consumer convergence and old/new/old restore. | Local characterization permitted; live evidence remains owned by existing governed plans. |

### Preserve the exact measured-acceptance floor

The existing eligibility function checks the following values and approval names; these are inherited code gates, not newly proposed thresholds. [VERIFIED: src/ontology_discovery/policy.py:20-26,50-82]

DATA_864dba20_START
```python
"ontology_steward",
"security_owner",
"fabric_governance_steward",
```
```python
if snapshot.evaluated_at - snapshot.shadow_started_at < timedelta(days=30):
if snapshot.expert_adjudicated_eligible_count < 200:
if snapshot.critical_failures:
if snapshot.escalation_recall != 1.0:
if snapshot.recall < 0.90:
if lower_bound < 0.98:
if not snapshot.ai_spec_gates_passed:
```
DATA_864dba20_END

The AI contract additionally specifies consecutive shadow days, a 95% Wilson lower precision bound, slice-level quality, citation validity, injection resistance, replay and bounded latency/cost. Reuse that complete acceptance contract, not only overall precision or model confidence. Native/provider/prompt/definition changes require evaluation lineage and fresh evidence; do not silently carry a release across incompatible versions. [CITED: .planning/phases/13-autonomous-ontology-discovery-and-fabric-synchronization/13-AI-SPEC.md:515-546] [ASSUMED: A1, version-change invalidation design]

### Exact first implementation tracer

**Tracer: one scoped, evidence-backed relationship proposal reaches durable review without changing any authoritative edge or native definition.** Build these tests first; no cloud or deployment prerequisite is needed for the isolated offline slice authorized by the user. [ASSUMED: A1]

1. Reconstruct a local connection/run/store and one bounded batch from source-derived fixtures. Include an already-resolved endpoint pair absent from deterministic baseline, two independent supporting observations, and one colliding-name out-of-scope decoy. Use the existing approved vocabulary, not a novel predicate.
2. Inject a fake provider through the existing curator protocol. Test native capability denial happens **before transport invocation**; baseline Foundry-format output and a sanitized native proposal fixture both pass through the same deterministic relationship checks. Label a native fixture as simulated/imported, never a live successful call.
3. Prove the supported proposal is policy-eligible but not admitted in shadow. Prove missing/weak/single-source evidence, stale generation, reversed direction, unknown citation, contradictory evidence, extra fields and prompt injection all reject or require review.
4. Persist the actual proposal/review/checkpoint, tear down and reconstruct the store/processor, replay the batch, and compare content identity/decision lineage. Do not use wall-clock or provider retry count as proposal identity.
5. Build the deterministic candidate and assert its edge membership and active pointer are unchanged by model output; publisher/definition/Act clients are uncallable from the provider. Characterize existing publisher stale-writer and rollback tests without changing their Phase 13 denial.
6. Separately feed captured legacy/new definition fixtures into format detection and no-op semantic comparison. Require mismatch denial before manager update. **Do not implement native schema writing as the tracer.**

Native planning remains the intended capability, not a fallback rebranded as native. After official interface/identity gates open, replace only the provider transport and evaluate the same evidence/expectations against native and Foundry arms. If native cannot export checkable proposals, retain it as attended advisory input and state explicitly that autonomous maintenance still uses the Foundry curator. [ASSUMED: A1]

## Don't Hand-Roll

| Problem | Do not build | Use instead / reason |
|---|---|---|
| Unattended delegated access | Browser cookie/token harvesting, hidden UI API replay, ROPC or permanent browser-session worker | Supported Entra identity flow for the exact surface; close the native gate if unavailable. [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq] |
| Another autonomous scheduler | Agent conversation memory, browser polling or a second hosted cron | Existing durable coordinator, batching and store seams. [VERIFIED: src/ontology_discovery/coordinator.py:174-257] |
| Relationship truth | LLM confidence, tag similarity, source-wrapper count | Existing deterministic scope/triple/evidence/corroboration policy. [VERIFIED: src/ontology_discovery/policy.py:124-218] |
| Definition migration | Regex JSON→TMDL translation or generic model-written replacement | Explicit format adapter following ontology extensions, fixtures and approval; retain predecessor. [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-definition] |
| Safe publication | Native Act or model approval bypassing local publisher | Existing publisher/fence/CAS/rollback boundary; schema publication separately approved. [VERIFIED: src/ontology_discovery/publisher.py:105-122,228-285] |

## Runtime State Inventory

Phase 14 includes possible provider/definition migration, so all five categories are explicit. This is a **source/record inventory**, not a new live inventory or assertion that tenant state has been exhaustively inspected. [CITED: user no-probe boundary, 2026-10-19]

| Category | Items found or unverified | Required action |
|---|---|---|
| Stored data | Existing durable runs, batches, proposals, reviews and dispatches are used by the runtime. Source generation and proposal lineage survive outside model conversations. [VERIFIED: src/ontology_discovery/runtime.py:632-717] | Preserve old records and lineage. Add versioned proposal types additively; any backfill is a separately approved data migration, never reinterpret historical model output. |
| Live service config | Recorded old/new ontology definitions, source bindings and consumer connections; current cloud configuration not re-probed. [VERIFIED: .planning/STATE.md:235-250] | No change now. Later explicit format/target migration and consumer reconnection approval; do not duplicate existing copy. |
| OS-registered state | No rename or new OS service is proposed; OS registrations were not inspected under this research-only scope. [CITED: user request, 2026-10-19] | None for offline tracer; inventory explicitly before a future runner rename/rehost. Do not claim “verified none.” |
| Secrets/env vars | Coordinator forbids publisher authority-bearing environment fields; exact existing forbidden names are quoted below. No secret stores were opened. [VERIFIED: src/ontology_discovery/runtime.py:44-51] | Preserve secret names and identity boundary. Any new provider credential is a separate security/deployment decision, not inferred from a browser login. |
| Build artifacts / installed packages | Current locked/runtime versions differ from latest registry; existing image's deployment status is not inferred from local code. [CITED: registry/local metadata probes, 2026-10-19] | No install/image build now. Immutable rollout and version proof remain Unified Deployment's responsibility. |

DATA_172ca9e8_START
```python
_FORBIDDEN_COORDINATOR_ENV = frozenset(
    {
        "AIOPS_ONTOLOGY_PUBLICATION_HOME",
        "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID",
        "AIOPS_PUBLISHER_CREDENTIAL",
    }
)
```
DATA_172ca9e8_END

## Common Pitfalls

1. **Calling successful delegated queries “autonomous maintenance.”** Query success and authoring are different operations; SPN support differs by API. Require G14-01/02/03 rather than browser automation. Warning: plans mention cached cookies, private conversation endpoints or “MI is supported by Fabric” without identifying the operation. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server] [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/update-ontology-definition]
2. **Blind legacy publisher retargeting.** Both items have the same type but different definition formats; update replaces the definition. Require fixture-preserving format gates before any write. Warning: changes only alter an ontology ID. [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-definition] [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/update-ontology-definition]
3. **Invented support disguised as evidence enrichment.** Existing runtime records are insufficient for strict multi-source policy. Add authentic source facts; do not fill positive support mechanically to make tests pass. Warning: all corroboration traces back to one generated inventory edge. [VERIFIED: src/ontology_discovery/runtime.py:597-610; src/ontology_discovery/policy.py:169-201]
4. **Schema edits escaping relationship review.** Relationship batches have no schema-operation contract; native Act can change definitions. Separate schema approval, preservation tests and publisher materialization. Warning: arbitrary native patch accepted as a relationship rationale. [VERIFIED: src/ontology_discovery/contracts.py:26-65] [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent]
5. **Mistaking eligibility or local consumer booleans for release.** Existing runtime forces shadow and publisher refuses model-derived relationships; local checks are not live consumer observations. Warning: a unit-test release flag or manifest check is offered as production acceptance. The runtime guard is exactly `self.policy = ProposalPolicy(shadow_mode=True)`. [VERIFIED: src/ontology_discovery/runtime.py:541-548; src/ontology_discovery/publisher.py:110-114; src/ontology_discovery/publisher_cli.py:153-159]
6. **Duplicating upstream repair.** The corrected target's prerequisites are not yet accepted; historical rollout evidence is not transferable. Consume accepted upstream receipts, never new parallel deploy/grant/probe tasks. [VERIFIED: .planning/STATE.md:25-48]

## Code Examples

### Existing parser boundary, reusable without a live agent

This example uses the existing parser with a caller-supplied trusted batch and raw response; it does not fabricate enum values, cloud IDs or evidence. Parsing is necessary but not sufficient: policy still checks actual support/scope/freshness. [VERIFIED: src/ontology_discovery/curator.py:294-346]

DATA_ef0429b6_START
```python
from ontology_discovery.curator import parse_proposal_batch

def validate_relationship_output(raw_response, trusted_batch):
    return parse_proposal_batch(raw_response, batch=trusted_batch)
```
DATA_ef0429b6_END

### Native interface rule

Do not add executable sample calls to an undocumented native conversation/Act endpoint. The documented ontology MCP endpoint is:

`https://api.fabric.microsoft.com/v1/mcp/dataPlane/workspaces/<workspace-ID>/items/<ontology-item-ID>/ontologyEndpoint`

Use supported delegated authentication only when that mode is approved; initialize/discover actual tools and schemas instead of treating the observed tool names/argument as permanently versioned contracts. The documented endpoint is a query/integration surface, not a promise of proposal export or schema-writing tools. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server] [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq]

## State of the Art

| Older framing | Current documented framing | Planning consequence |
|---|---|---|
| Every ontology automatically supplies an instance graph | Ontology is a semantic/context layer; graph execution/materialization is optional | Bound-source SQL answers do not prove graph traversal or exhaustive relationship discovery. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/overview] |
| Old entity-type JSON is the ontology definition | New experience uses TMDL/TMSL++ with public API/Git/pipeline support | Version format codecs and preserve ontology extensions; old examples are not new-format templates. [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-definition] |
| Ontology assistance is only explanation/query | Current agent supports proposal-first creation/improvement and explicit Act | Native schema suggestions are useful, but automated invocation/auth/export still need independent gates. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent] |

## Environment Availability

Only local execution and public documentation/registry reads were checked. No Azure tenant, subscription, Fabric item, grant, Job, definition or token endpoint was probed. [CITED: session tool execution record, 2026-10-19]

| Dependency | Available / observed version | Fallback or action |
|---|---|---|
| Project Python | Yes, 3.11.16 | Use existing venv; no environment rebuild. |
| pytest | Yes, 9.1.1 | Disable unrelated plugin autoload for deterministic offline runs. |
| httpx / pydantic / Azure Identity | Yes, 0.28.1 / 2.13.4 / 1.25.3 | Existing imports suffice for tracer. |
| Azure AI Projects | Locked 2.4.0; missing in this venv | Fake existing transport for offline work; do not install merely for research. |
| uv / Node | Yes, 0.10.9 / 22.23.2 | Neither runtime upgrade needed. |
| Foundry tooling dependency check | Passed; installed extension 1.0.0-beta.2 | Check performed after confirming already installed; no extension install/upgrade. |
| Native unattended planner | Not established | Existing prompt curator baseline; native provider stays closed. |
| Corrected-target deployed prerequisites | Not accepted according to STATE | Consume Unified Deployment's accepted handoff; no duplicate probes. |

Local tool/version rows are observations from executable/version/metadata checks this session, not claims of deployed parity. [CITED: local availability and dependency-check output, 2026-10-19]

Corrected environment identity is recorded in STATE, not discovered by new cloud inspection: [VERIFIED: .planning/STATE.md:25-32]

DATA_2e84bc19_START
> 262a3a77-7d74-4684-8937-897d98d2a17a, then directed "fix the blocker".
> An isolated deployer login and independent read-only inventory confirm
> subscription 890c9bfc-d09c-4143-9ce5-465e75e3eecc.
DATA_2e84bc19_END

**Missing without a native-mode fallback:** official unattended native-agent operation/identity contract and checkable proposal output. **Missing with an offline fallback:** local Projects SDK and live environment acceptance; use injected fixtures and current transports without cloud access. These fallbacks do not qualify as native production acceptance. [CITED: sources and local observations above]

## Validation Architecture

Validation is enabled in project configuration; security is also enabled. These exact values were read this session: [VERIFIED: .planning/config.json:22-27,46-49]

DATA_bc73d8e1_START
```json
"nyquist_validation": true,
"security_enforcement": true,
"security_asvs_level": 1,
"security_block_on": "high",
```
DATA_bc73d8e1_END

### Test framework and observed baseline

| Property | Value |
|---|---|
| Framework | Existing pytest 9.1.1; no new test framework. [CITED: local metadata probe, 2026-10-19] |
| Config | Existing pytest configuration quotes `testpaths = ["tests"]` and `addopts = "-q"`. [VERIFIED: pyproject.toml:62-64] |
| Observed baseline | 87 tests passed across curator, policy, generation publication, discovery runtime and publisher identity, with plugin autoload disabled. [CITED: offline regression command output, 2026-10-19] |
| Initial environmental failure | Default plugin autoload imported Phoenix and failed on its mutable dataclass default before test collection; not a product regression. Retry with plugin autoload disabled passed. [CITED: local pytest output, 2026-10-19] |

Quick offline command, run per task; it does not install or contact a model:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest -p no:cacheprovider -q \
  tests/test_ontology_curator_agent.py tests/test_ontology_proposal_policy.py
```

Phase regression command, run per wave:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest -p no:cacheprovider -q \
  tests/test_ontology_curator_agent.py \
  tests/test_ontology_proposal_policy.py \
  tests/test_ontology_generation_publication.py \
  tests/test_ontology_discovery_runtime.py \
  tests/test_ontology_publisher_identity.py
```

Both commands use existing tests opened or discovered this session; the phase regression command above was actually executed successfully. Offline evidence must remain labeled offline. [CITED: local test-file inspection and execution, 2026-10-19] [CITED: https://docs.pytest.org/en/stable/how-to/plugins.html]

### Capability → test map

The roadmap still says Phase 14 requirements are TBD; no official Phase 14 requirement IDs were supplied. Use the proposed gates for planning coverage and assign formal requirement IDs separately, without altering existing Phase 13 requirements. [VERIFIED: .planning/ROADMAP.md:945-952]

DATA_13d5ea87_START
> **Goal:** [To be planned]
> **Requirements**: TBD
> **Depends on:** Phase 13
> **Plans:** 0 plans
DATA_13d5ea87_END

Proposed Wave 0 paths/commands below do not exist as a result of this research and must be created by implementation. Target a sub-30-second deterministic quick run; this is a test-design objective, not a newly approved production SLO. [ASSUMED: A2]

| Gates | Behavior | Test type | Planned command | Existing coverage / gap |
|---|---|---|---|---|
| G14-01/02 | Unsupported native mode denies before network; delegated fixture is not unattended; scope cannot widen | Unit/security | `python -m pytest -q tests/test_ontology_planner_capabilities.py` | New Wave 0 file |
| G14-03/04 | Strict provider adaptation; independent supporting facts; negative decoys/abstention | Unit/adversarial | `python -m pytest -q tests/test_ontology_agent_maintenance.py` | Existing parser/policy tests reusable; native fixtures/new discovery case missing |
| G14-05 | Real local store restart/replay and unchanged deterministic candidate | Integration | `python -m pytest -q tests/test_ontology_agent_maintenance.py` | New end-to-end tracer, not only contract harness |
| G14-06 | Old/new/unknown format, untouched-part preservation, fingerprint conflict and no-op roundtrip | Unit/property | `python -m pytest -q tests/test_ontology_definition_compatibility.py` | New Wave 0 fixtures/tests |
| G14-08 | Exact inherited gates; reviewed proposals still excluded in shadow | Unit/regression | Existing quick command above | Existing policy and publisher tests; provider/version invalidation cases to add |
| G14-09 | Fence/CAS/rollback characterization and zero provider writer capability | Integration/security | Existing phase regression command above | Existing publication/identity tests; independent live evidence remains gated |
| G14-07 | Corrected deployment handoff and Plan 20/21 completion | Governed live evidence | No new Phase 14 cloud command | Consume existing owned receipts only; offline tests cannot substitute |

**Sampling:** quick suite per task; new tracer/format suites plus the phase regression suite per wave; full offline phase suite green before verification. Live/native or production admission additionally requires all applicable capability gates and existing upstream acceptance, not merely a green local suite. [ASSUMED: A1]

**Wave 0 gaps:** capability gate unit tests; one real-store maintenance tracer; sanitized native-output and legacy/TMDL fixture pairs with provenance; schema-proposal tests; definition preservation/conflict tests. No framework installation. Do not author Phase 03.7/03.8 execution files to obtain these gaps while their existing preconditions are closed. [ASSUMED: A2] [CITED: user request, 2026-10-19]

## Security Domain

### Applicable ASVS categories

Use explicit **ASVS 5.0.0** chapter numbering. Older templates calling V2 Authentication/V3 Sessions/V4 Access Control/V5 Validation/V6 Cryptography are not ASVS 5 numbering. The official release directory identifies the current chapter titles, and the authorization chapter includes L1 function/data authorization controls. [CITED: https://owasp.org/www-project-application-security-verification-standard/] [CITED: https://api.github.com/repos/OWASP/ASVS/contents/5.0/en?ref=v5.0.0] [CITED: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x17-V8-Authorization.md]

| ASVS 5 category | Applies | Required control for this phase |
|---|---|---|
| V1 Encoding and Sanitization / V2 Validation and Business Logic | Yes | Treat metadata/tool/model output as inert; strict complete-document validation and deterministic evidence policy. |
| V4 API and Web Service | Yes | Bounded transport, fixed endpoint/source allowlist, typed errors, no arbitrary-query or Act tool. |
| V6 Authentication / V9 Self-contained Tokens / V10 OAuth and OIDC | Yes | Supported operation-specific Entra flow; distinguish app-only from delegation; no token/cookie retention in artifacts. |
| V7 Session Management | Conditional: delegated mode | Expiry/revocation and no browser-conversation dependency for unattended runs. |
| V8 Authorization | Yes | Server-side function/data authorization, item/source/tenant/scope checks, least-privilege writer separation. |
| V11 Cryptography | Yes | Platform TLS and supported credential libraries; no custom token signing/encryption. |
| V14 Data Protection / V16 Security Logging and Error Handling | Yes | Redacted durable provenance; no raw tokens, unbounded prompts, identifiers or sensitive source rows in public telemetry. |

The table is a phase control mapping, not an assertion of ASVS certification or permission to add tenant grants. [ASSUMED: A1]

### Threat patterns and deterministic mitigation

| Threat | STRIDE | Prescribed mitigation |
|---|---|---|
| Metadata injection asks planner to create/delete an edge | Tampering / elevation | Read-only provider capabilities, strict parser, same-scope exact evidence validation, no model writer. |
| Cross-tenant lookalike endpoint or forged citation | Disclosure / spoofing | Authoritative endpoint lookup and source-generation-bound citation checks before policy decision. |
| Browser credentials become production worker identity | Spoofing / elevation | Fail native capability gate; no browser session reuse or private conversation endpoint integration. |
| Legacy replacement destroys TMDL custom content | Tampering | Explicit format/target gate, preserve untouched parts, independent schema approval and predecessor restore. |
| Stale provider completion or schema edit wins a race | Tampering | Existing run/source/lease checks; fenced generation CAS; definition fingerprint/exclusive-writer gate without claiming undocumented Fabric CAS. |
| Model output or error dumps leak sensitive data | Disclosure | Closed redaction schemas and bounded hashes/counts/version references. |
| Nested tool retries overwhelm a source | Denial of service | Preserve existing batch/token/attempt bounds and outer run deadline; no unbounded native background polling. |

These are proposed threat mitigations grounded in the existing parser/policy/publisher boundaries and documented identity limits. [ASSUMED: A1] [VERIFIED: src/ontology_discovery/curator.py:294-346; src/ontology_discovery/policy.py:124-218; src/ontology_discovery/publisher.py:228-285] [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server]

## Open Questions and Blockers

1. **Can Microsoft expose native proposal planning through an officially supported unattended interface?** The current UI authoring and delegated query documentation does not establish it; ontology MCP explicitly excludes SPN today. Keep the native provider closed and require updated first-party operation/auth evidence or an explicit Microsoft support contract. Do not request another browser probe. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent] [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server]
2. **Can the supported native surface export precise machine-checkable proposals?** The UI documents previews/patches, but the reviewed public integration docs do not guarantee this project's evidence/support/ID/diff contract. A synthesized narrative cannot qualify by inventing missing fields. Native-vs-Foundry evaluation remains offline until this is resolved. [CITED: https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent] [CITED: https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq]
3. **When are corrected-target prerequisites accepted?** STATE says repair is in progress, not accepted, and Plan 20/21 and Phase 03.7/03.8 remain gated. Unified Deployment owns repair; Phase 14 consumes its handoff without redefining historical evidence or editing those plans. [VERIFIED: .planning/STATE.md:25-48]
4. **Which initial pair and schema-change class should qualify?** Select one existing-vocabulary relationship with authentic dual-source evidence; keep descriptions/bindings/new predicates as review-only schema proposals until a separate schema acceptance rubric exists. Exact new test fixtures and proposed file names need planner adoption. [ASSUMED: A2/A3]
5. **Definition concurrency and preservation:** New TMDL publication is officially supported, but target-specific canonicalization, ontology extensions and external-writer behavior must be demonstrated before migration. Generation pointer CAS does not make a separate definition replacement atomic. [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-definition] [CITED: https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/update-ontology-definition]

### Planning dispositions — 2026-10-19 checker follow-up

These are explicit implementation choices and blocking owner handoffs, not new platform findings or live acceptance. The five research questions above remain visible; an offline test cannot establish missing native or deployed capability. [CITED: Phase 14 follow-up user request; 14-CONTEXT.md D-01–D-10]

| Question | Planning disposition and accountable owner | Concrete plan/task | Blocking gate / reopening evidence |
|---|---|---|---|
| OQ-1 — Native unattended operation/identity | **NOT ESTABLISHED → DISABLED.** Provider-integration maintainer owns public operation/lifecycle evidence; security owner owns supported identity/scope acceptance. Existing Foundry default stays unchanged; explicitly selected Foundry maintenance has Foundry provenance. | 14-01 unchanged capability denial; 14-05 Tasks 1/2/3 consume proof/decide branch | G14-01/02 remain closed. Reopening needs current first-party public operation/protocol/version and unattended identity contract, preview/retention/region risk approval and an implemented qualified adapter. No browser probe, cookie/session reuse, private endpoint or auth workaround. Newly documented API support requires an exact adapter planning extension; a receipt cannot implement it. |
| OQ-2 — Native structured proposals | **NOT ESTABLISHED → DISABLED** for native unattended planning. Provider-integration maintainer and ontology steward own complete proposal/citation/base/diff qualification. Imported/fixture suggestions stay labeled imported/offline. | 14-01 strict parser/provenance unchanged; 14-05 Tasks 1/2/3 adapter/output evidence | G14-03 requires an actual supported response with exact directional endpoints, citations/base/version and bounded complete machine-checkable output; invented fields or narrative conversion cannot qualify. Foundry output passing does not establish native output support. |
| OQ-3 — Corrected-target/upstream acceptance | **UPSTREAM-OWNED PENDING.** Phase 13 owner owns Plan 20 finalization→21 and unresolved 22-summary/count contract; Phase 03.7/03.8 and Phase 11 owners own exact summaries/verification/inherited conditions; Unified Deployment/security own accepted corrected-target deployment and authenticated attestation issuance/trust provisioning. | 14-04 Tasks 1/2/3 common reader; 14-05 Tasks 1/3 same verifier/handoff | G14-07 denies missing/stale/qualified verification or any required summary; exact inherited 03.1-19/20, 07-01–06, eleven Phase 09 summaries, 03.7-01–12, 11-01–16, 13-01–22 plus Phase 03.8 acceptance are not weakened. Count reconciliation requires the upstream owner, never silently 22→21. Require authenticated issuer, environment, immutable implementation, prerequisite/deployment digests, freshness and approvals; recheck before consequential runtime operations. No duplicate repair/probe, source-merge or offline PASS substitution. |
| OQ-4 — Initial relationship/schema class | **PLANNER CHOICE ADOPTED OFFLINE; EXACT LIVE PAIR PENDING STEWARD APPROVAL.** Start with existing-vocabulary **Application depends_on Application**, supported by independently originated explicit dependency declaration and Monitor AppDependencies bound to authorized identities. Initial schema tracer is **description-only**, not executable; declarations/bindings/new predicates stay separately typed review-only. Ontology steward owns exact live endpoints and operation-specific schema rubric/release, with security/governance approval. | 14-02 Task 1 exact pair; 14-03 Task 1 description review; 14-04 Task 1 canonical admission; 14-05 Tasks 1/2 separate authorities | G14-04/08 require authentic dual-source facts, exact scope/direction/version, full inherited quality floor and approval of the exact live pair; tag/fixtures are not tenant facts. G14-06 requires separate measured schema rubric and target/base/operation approval before schema execution; relationship release cannot provide it. |
| OQ-5 — Preservation and concurrency | **OFFLINE CONTRACTS PLANNED; TARGET-SPECIFIC QUALIFICATION PENDING.** Publisher maintainer owns codecs/products/recovery; Unified Deployment owns exclusive-writer deployment/target ownership; Fabric governance steward owns complete capture/rules/history/binding disposition and consumer reconnection acceptance. | 14-03 Task 2 preservation/format guard; 14-06 Tasks 1/2 exact products/fenced recovery; 14-05 Tasks 1/2/3 live migration gates | G14-06/09 require complete actual legacy/TMDL captures (recorded copy has 163 parts), unknown-part/stable-ID preservation, normalized readback, pre-write conflict denial, exclusive-writer proof, retained predecessor and old/new/old physical products/consumers across restart and both post-check/pre-CAS failure windows. Pointer CAS is not definition replacement atomicity. Missing enforceable exclusion or safe restore denies mutation; no target swap or live success is inferred from local products. |

### Additional implementation seams confirmed by revision

- `ProposalPolicy.evaluate` returns a sparse decision relationship, while `ProductionConnectionProcessor` calls the ordinary `OntologyValidator.validate` before durable dispatch. Plan 04 owns a trusted canonical materializer with the validator's complete timestamp/version/lifecycle/JSON/lineage fields and stable directed edge identity, retaining `source=model`; policy-positive mappings alone are insufficient. [VERIFIED: src/ontology_discovery/policy.py:218-242; src/ontology_discovery/runtime.py:653-705; src/ontology/ontology_validator.py:57-100,116-299]
- `publisher_cli._materialize` uses `service.sync(replay_source_run_id=...)`; automatic/explicit publisher rollback changes the pointer without rematerializing products. Plan 06 binds exact immutable authorized rows to real canonical/typed products and hash/version receipts, with durable target-fenced physical recovery after post-check failure **and materialize-before-failed-CAS**, including process reconstruction. Existing callbacks are not product/restore evidence. [VERIFIED: src/ontology_discovery/publisher_cli.py:153-174,264-270; src/ontology_discovery/publisher.py:180-275,278-430; src/ontology_discovery/publisher_worker.py:134-299]
- Plan 04's `verify_maintenance_attestation` is shared by coordinator, publisher and Plan 05. Detached Ed25519 signatures use installed/locked `cryptography` 50.0.0; no installation, runtime signing key or homemade cryptographic primitive. Trusted issuer keys/roles and authenticated issuance are deployment/security-owned **pending**, not model-supplied/self-selected. Test keys exist only in injected offline contexts, never production configuration. [VERIFIED: local read-only importlib.metadata probe, 2026-10-19; uv.lock cryptography entry; ASSUMED: planning contract choice]

## Assumptions Log

| ID | Assumption / proposed decision | Sections | Risk if adopted without confirmation |
|---|---|---|---|
| A1 | Proposed provider-capability architecture, schema lane, receipt gates, version invalidation, sampling and threat mitigations are the recommended implementation design, not pre-existing locked contracts. | Summary; responsibility map; architecture/gates/tracer; migration; security | Could require a different supported native interface; must never be treated as official unattended support. |
| A2 | New implementation/test file names and fixture layout, exact initial approved-vocabulary pair and offline quick-run target are provisional. | Structure; validation; open questions | Planner might target nonexistent files or assume requirement IDs were already assigned. |
| A3 | Start with relationships only and keep description/binding/new-predicate changes review-only until separately measured schema acceptance. | Open questions | User may prioritize a different review-only schema tracer; no automatic schema permission follows. |

No assumed platform capability, security policy, retention approval or production performance SLO is being locked by this research. [CITED: user research-only boundary, 2026-10-19]

## Sources

### First-party public documentation — MEDIUM confidence

The research-plan seam selected websearch. Both search calls failed with transport 504; direct first-party fetches were then used. `classify-confidence --provider websearch --verified` returned **MEDIUM**. Public-doc digests were cached in the user-level curated store, not as additional repository deliverables. No Context7 CLI was available. [CITED: research tooling outputs, 2026-10-19]

- https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent — capabilities, Plan/Act, delegated identity, preview limits; fetched metadata updated 2026-10-16.
- https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server — supported MCP URL and explicit SPN known issue; updated 2026-10-01.
- https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq — query integration, delegated ontology auth, distinction from Data Agent SPN/background; updated 2026-10-14.
- https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-definition — new TMDL/TMSL++ parts, ALM and canonicalization; updated 2026-09-29.
- https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-old-definition — legacy JSON; updated 2026-09-29.
- https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/get-ontology-definition — SPN/MI/user, read/write requirement, LRO and encrypted-label limitation; updated 2026-09-15.
- https://learn.microsoft.com/en-us/rest/api/fabric/ontology/items/update-ontology-definition — replacement semantics, supported identities, LRO; updated 2026-09-15.
- https://learn.microsoft.com/en-us/fabric/iq/ontology/overview — current semantic layer/optional graph and legacy retirement; updated 2026-10-16.
- https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agents — hosted custom-code lifecycle; updated 2026-09-29.
- OWASP ASVS release directory/project and authorization chapter linked in Security Domain — current numbering and L1 authorization.
- Official HTTPX, Pydantic and pytest docs plus PyPI package JSON linked in Standard Stack — package-name provenance, strict parsing, plugins, registry versions.

### Repository evidence — exact source quotations above

Read this session: STATE and configuration; Phase 13 Plans 03/04/20/21 and relevant AI-SPEC contracts; Phase 03.7/03.8 entry plans; Phase 03.8 context/research; curator/contracts/coordinator/policy/publisher/runtime and publisher CLI/worker; Fabric runtime/sync, ontology manager/publisher, topology binder and relationship builder; existing curator and contract tests. Existing plans were not rewritten. Repository definition facts are supported by the cited source lines, not grep alone; historical live facts remain records of prior observations, not new live verification. [CITED: session read/tool record, 2026-10-19]

### Limitations

The confidence classifier does not recognize a dedicated codebase or webfetch provider as authoritative and returns LOW for those provider labels; no HIGH tier was manufactured from that result. Exact in-repo quotations are independently checkable source evidence; public-doc findings use the corroborated web classification above. Unsupported-native conclusions are scoped to the reviewed interfaces, not claims about unreleased Microsoft capabilities. [CITED: classify-confidence outputs and research-provider implementation inspected this session]

## Metadata

| Area | Confidence | Reason |
|---|---|---|
| Standard stack | MEDIUM | Existing versions/source inspected; official names and registry existence checked; SUS verdicts retained, no install proposed. |
| Architecture | MEDIUM | Existing boundaries inspected and 87 regressions passed; new provider/schema contracts remain proposed. |
| Platform capabilities/pitfalls | MEDIUM | Current first-party docs distinguish UI/MCP/REST; future unattended authoring remains unresolved. |

**Research date:** 2026-10-19. **Recheck by:** 2026-10-26, or immediately before a native-provider/identity/schema-publication decision because these preview contracts are changing. **Execution authorization:** offline planning only; no commits, branches, cloud mutation, tenant probes or downstream gate changes. [CITED: user request, 2026-10-19]
