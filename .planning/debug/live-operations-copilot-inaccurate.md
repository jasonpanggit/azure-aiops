---
status: awaiting_human_verify
trigger: "Live Operations Copilot is not answering user requests accurately. Diagnose the deployed authenticated/UI path, rollout metadata, current revision logs, routing/rendering code, and determine whether the cause is compatibility fallback, specialist routing, stale evidence, context loss, prompt/tool output, or UI suppression. Use Azure CLI only; never use azure-mcp-* or touch aiops-dev-azure-mcp. Do not alter traffic, deploy, or mutate Azure. Apply a minimal local code fix only if the root cause is code and locally validated."
created: 2026-09-20T21:09:05-07:00
updated: 2026-09-21T00:00:00-07:00
---

## Current Focus

hypothesis: Confirmed: the /network screenshot is expected fail-closed compatibility behavior for the inspected bucket-18 principal, not an inaccurate canonical specialist answer. The banner means no citation-closed synthesis claim was admitted; it is not a provider-health diagnostic.
test: Complete. Exact live metadata, deployed source, current rollout configuration, and focused deployed-lineage tests all agree.
expecting: After the separately confirmed serializer fix is ported and released through the authorized lineage, compatibility narration can be evaluated without oversized-context loss; no additional routing/authorization fix is indicated for canonical-eligible principals.
next_action: Await an authorized port/release of the existing serializer fix, then verify both the original vulnerability question and this /network question with raw rollout/synthesis metadata; do not deploy from this session.
bug_class: bohrbug
candidate_causes:
  - "code: compatibility output deliberately withholds non-citation-closed compatibility_answer from public synthesis claims"
  - "config: canary is authorized at 10%, and the inspected principal's stable bucket is 18"
  - "environment: semantic provider unavailability independently excludes unresolved domain page evidence"
and_gate: "yes for the observed UI state — outside-cohort compatibility plus zero admitted synthesis claims produces the banner; semantic identity degradation is independent and does not affect rollout."
bug_class: bohrbug (deterministic routing/rendering contract; narration service failure may be environment/config dependent)
candidate_causes:
  - "code: /network adapter or UI may map a canonical-eligible response to compatibility/non-narrated state incorrectly"
  - "config/environment: the authenticated principal may be outside the stable 10% canonical cohort or Foundry narration may be unavailable"
  - "data: semantic identity resolution is independently unavailable for some returned topology records"
and_gate: "possibly — compatibility routing and narration unavailability are distinct conditions that can coexist; semantic identity degradation is a third independent condition."

## Symptoms

expected: Live Operations Copilot should route representative user requests to the correct coordinator/specialist, use current deterministic evidence and tool results, preserve query context, disclose fallback/degradation, and render the accurate answer.
actual: A user reports that the live Operations Copilot is not answering user requests accurately.
errors: No concrete error message supplied.
reproduction: Exercise representative requests against the live authenticated/UI path if available, while preserving the current Multiple-mode revision traffic and internal deterministic canary settings.
started: 2026-09-20

## Constraints

- Use Azure CLI only for Azure inspection.
- Never invoke azure-mcp-* and never touch aiops-dev-azure-mcp.
- Do not deploy, alter traffic, or mutate Azure.
- Current live API revision is aiops-dev-api--canary-0d39d575-r3 with 100% app traffic and a 10% internal deterministic canonical canary.
- A zero-traffic aiops-dev-api--stage0-7179f19d-r1 revision may exist and must remain untouched.

## Eliminated

- hypothesis: The active revision's 10% canonical canary is entirely inert because runtime code never consumes the rollout mode/percentage.
  evidence: An authenticated live /copilot/investigate response included contract_version=1, policy_status=fallback, and fallback_reason=compatibility_rollout, proving deployed request-boundary rollout logic exists even though it is absent from the current working-tree file.
  timestamp: 2026-09-20T21:40:00-07:00
- hypothesis: The /network screenshot's exact synthesis diagnostic is `citation_closed_narration_unavailable`.
  evidence: The deployed drawer calls strict v2 `/copilot/investigations`; its retained compatibility bridge sets synthesis.reason=`retained_compatibility`. `citation_closed_narration_unavailable` is only produced by the legacy `Investigation.to_dict()` projection.
  timestamp: 2026-09-20T23:20:00-07:00
- hypothesis: The drawer accidentally drops a valid public compatibility narration, so rendering `synthesis.compatibility_answer` directly is the required fix.
  evidence: The strict v2 public type and all deployed consumers intentionally admit only citation-closed synthesis.claims; compatibility_answer is omitted from the public type, and the presentation contract explicitly withholds narration without cited claims. Rendering the internal field directly would bypass that safety invariant and could expose the already-confirmed oversized-context error.
  timestamp: 2026-09-21T00:00:00-07:00
- hypothesis: A routing, authorization, or coordinator-configuration bug sends an eligible principal to compatibility or removes canonical narration.
  evidence: The inspected principal's exact server-selected identity hashes to bucket 18 and is outside the authorized 0-9 cohort. Current config has operations-copilot v6; focused deployed-lineage tests prove a bucket-0 principal receives canonical_enabled=true, executes the canonical tool path, and returns synthesized cited network claims.
  timestamp: 2026-09-21T00:00:00-07:00

## Evidence

- timestamp: 2026-09-20T21:12:00-07:00
  checked: .planning/STATE.md active scope
  found: The repository is in Phase 03.1 Exposure Reliability and Scale planning with no active Phase 4; prior state records live rollout/canary work but does not authorize Azure mutation.
  implication: This investigation is compatible as read-only diagnosis; any fix must remain minimal and local, and Azure deployment/traffic/settings changes remain out of scope.
- timestamp: 2026-09-20T21:14:00-07:00
  checked: Debug knowledge base and configured/project skills
  found: The durable knowledge base has no semantically close prior Operations Copilot accuracy resolution; gsd-debugger has no configured agent skill output, while the repository provides a gsd-debug workflow skill.
  implication: No known-pattern diagnosis can be assumed; proceed with direct observability and load the applicable project debug workflow.
- timestamp: 2026-09-20T21:16:00-07:00
  checked: Working tree and project gsd-debug skill
  found: The working tree contains many unrelated modifications, including pre-existing changes to src/api/routers/operations.py and tests/test_api_semantic.py; the project skill confirms this is a persistent scientific-method debug workflow.
  implication: All local inspection/fixes must preserve unrelated changes, and any candidate change in already-modified files must be isolated against the existing diff.
- timestamp: 2026-09-20T21:18:00-07:00
  checked: Initial source search and operations-router diff
  found: The dedicated request path is implemented in src/api/routers/copilot.py. The pre-existing src/api/routers/operations.py diff only broadens unrestricted live incident/remediation provider selection and does not directly implement Copilot responses.
  implication: Preserve the operations-router changes and trace the dedicated Copilot path first.
- timestamp: 2026-09-20T21:21:00-07:00
  checked: Copilot router, web service contract, and CopilotDrawer
  found: POST /copilot/investigate dynamically chooses canonical or legacy via canonical_orchestration_enabled and returns fallback_reason/coverage in canonical projection. The drawer sends v2 snapshots to the separate /copilot/investigations route, but otherwise uses /copilot/investigate-context for v1 snapshots or /copilot/investigate without a snapshot. The UI renders canonical policy/fallback metadata only as a generic fallback stage/message, while tool results, uncertainty, coverage, and citations remain visible.
  implication: Live reproduction must identify the exact UI caller/snapshot version; compatibility rollout and UI suppression cannot be inferred from app traffic alone.
- timestamp: 2026-09-20T21:21:00-07:00
  checked: SBFL eligibility
  found: There is no concrete failing test or exact reproducible question yet, so the suite lacks the required at-least-one-failing/one-passing spectrum for meaningful Ochiai ranking.
  implication: Skip SBFL for now and use route tracing plus read-only live differential reproduction.
- timestamp: 2026-09-20T21:25:00-07:00
  checked: Rollout references and canonical parity tests
  found: Terraform wires both AIOPS_AGENT_ORCHESTRATION_MODE and AIOPS_COPILOT_CANARY_PERCENTAGE, but repository search found canonical_orchestration_enabled only in maf_orchestrator.py and route consumers. Existing tests prove only literal canonical versus maf mode; no test surfaced in the search for percentage-based request cohort selection.
  implication: A code/config mismatch in canary selection is now a high-priority falsifiable candidate, but exact implementation and deployed values must be checked before confirmation.
- timestamp: 2026-09-20T21:25:00-07:00
  checked: Page adapter routing
  found: Most integrated pages build v1 snapshots and call /copilot/investigate-context; only Inventory builds strict v2 and calls the inventory-specific /copilot/investigations endpoint. The standalone /copilot surface remains to be inspected.
  implication: Inaccuracy may differ by surface; representative reproduction must include standalone and contextual paths rather than treating all Copilot traffic as one endpoint.
- timestamp: 2026-09-20T21:29:00-07:00
  checked: Complete rollout selector, Terraform wiring, validator, and standalone Copilot UI
  found: canonical_orchestration_enabled returns true only when AIOPS_AGENT_ORCHESTRATION_MODE equals canonical. Neither AIOPS_COPILOT_ROLLOUT_MODE nor AIOPS_COPILOT_CANARY_PERCENTAGE is read anywhere in runtime source; the percentage appears only in Terraform/docs/validation. The standalone /copilot page calls /copilot/investigate through askCanonicalInvestigation and therefore depends on this predicate despite its helper name.
  implication: The staged rollout contract is not implemented at the request boundary. Deployed non-secret env values are the next discriminating evidence.
- timestamp: 2026-09-20T21:31:00-07:00
  checked: Azure Container Apps revision and traffic metadata via az
  found: aiops-dev-api is in Multiple mode; aiops-dev-api--canary-0d39d575-r3 is Healthy and receives 100% app traffic, while aiops-dev-api--stage0-7179f19d-r1 is Healthy with 0% traffic.
  implication: App-level traffic does not provide a 10% canonical split; any such split must exist inside the active canary revision's request code.
- timestamp: 2026-09-20T21:34:00-07:00
  checked: Active revision image and filtered rollout environment via az
  found: aiops-dev-api--canary-0d39d575-r3 runs digest sha256:c9abb0bb... with AIOPS_AGENT_ORCHESTRATION_MODE=maf, AIOPS_COPILOT_ROLLOUT_MODE=canary, AIOPS_COPILOT_CANARY_PERCENTAGE=10, and rollback mode=compatibility.
  implication: The deployed values satisfy the code/config mismatch exactly: the only runtime predicate sees maf and returns false, while the configured canary controls have no consumer. Unless another gateway layer changes behavior, the claimed internal 10% canonical canary cannot occur.
- timestamp: 2026-09-20T21:37:00-07:00
  checked: Standalone web request and display projection plus API auth configuration
  found: The standalone page always POSTs /copilot/investigate using the root session and labels the helper canonical, but the server still chooses runtime via canonical_orchestration_enabled. Its renderer defaults missing policy_status to accepted, so a legacy response is not visibly identified as compatibility. The API accepts direct Entra JWTs for audience api://306c1437-0e7d-43bd-940b-79b878166331.
  implication: The user can receive legacy output on a UI labeled as canonical and see no compatibility disclosure. A live authenticated response can now directly verify the deployed path.
- timestamp: 2026-09-20T21:40:00-07:00
  checked: Authenticated live POST /api/v1/copilot/investigate for "Which servers are vulnerable?"
  found: The response was successful, contract_version=1, fact_status=ok, policy_status=fallback, fallback_reason=compatibility_rollout, with successful cve_exposure and inventory_resources tools, three envelope evidence items, an answer, and synthesis.
  implication: The request definitely landed in compatibility fallback, but fallback did not suppress tools or narration. The deployed image behavior differs from the current working-tree selector and must be inspected from its deployed commit before diagnosing accuracy.
- timestamp: 2026-09-20T21:43:00-07:00
  checked: Git history and Azure Container Registry image metadata
  found: Revision suffix 0d39d575 resolves to commit 0d39d5752 (fix(api): preserve reviewed startup configs), and deployed digest c9abb0bb... carries tag unified-release-0d39d575-20260921T004206Z. Current local HEAD is aa871d11b33d.
  implication: The exact deployed source is available locally as a Git object and should be treated as authoritative for live behavior; current working-tree source is not a faithful representation of that deployed revision.
- timestamp: 2026-09-20T21:46:00-07:00
  checked: Deployed commit rollout symbols
  found: Commit 0d39d575 contains CopilotRolloutDecision, a deterministic SHA-256 canary bucket, canary authorization checks, compatibility execution projection, and route-level rollout selection keyed by principal.subject. Those mechanisms are absent from current HEAD's maf_orchestrator.py.
  implication: Live rollout is implemented and principal-sticky; requests from one authenticated user will not probabilistically sample both cohorts by varying question/session.
- timestamp: 2026-09-20T21:50:00-07:00
  checked: Exact deployed selector and route implementation
  found: In canary mode the deployed code hashes principal.subject into a stable 0-99 bucket and enables canonical only when bucket is below the authorized percentage. The live authenticated principal is outside that cohort because its response is compatibility_rollout. Commit 0d39d575 is not an ancestor of current HEAD; the two histories diverge substantially.
  implication: Repeating requests as the same principal cannot reach canonical, and a local fix against current HEAD cannot be assumed deployable to this live lineage. Diagnosis must distinguish compatibility behavior from answer/evidence/rendering defects before any edit.
- timestamp: 2026-09-20T21:56:00-07:00
  checked: Three authenticated standalone Copilot requests on the live compatibility cohort
  found: "Which servers are vulnerable?" selected vulnerability with successful cve_exposure and inventory_resources calls but narrated that zero findings/healthy-empty/unknown freshness meant no servers were identified. "Can UAT reach PROD through the firewall?" selected network and truthfully reported indeterminate because endpoint resources could not be resolved. "What needs attention right now?" selected no specialist, called deferred semantic search, and returned unavailable.
  implication: Routing is domain-correct for explicit vulnerability/network questions and narration reflects tool payloads; the broad executive question is unsupported in compatibility. The strongest accuracy concern is now whether cve_exposure's empty result contradicts direct live Exposure APIs, not arbitrary model hallucination.
- timestamp: 2026-09-20T21:56:00-07:00
  checked: Live web revision metadata
  found: aiops-dev-web--web9425d9d2 is Healthy and runs image tag unified-release-9425d9d2-20260920T210344Z.
  implication: Deployed rendering can be inspected exactly from Git commit 9425d9d2 rather than inferred from current HEAD.
- timestamp: 2026-09-20T22:01:00-07:00
  checked: Deployed standalone rendering and current revision Log Analytics query
  found: The deployed web renders narration, tool data, degradation, uncertainty, citations, and EvidenceBar from the API response; it does not suppress the observed standalone answer. No copilot_investigation audit rows were returned from the workspace for the last six hours, so response-level evidence is currently stronger than Log Analytics for these turns.
  implication: UI suppression is eliminated for the reproduced standalone path. Continue by comparing Copilot tool output with direct provider-backed APIs.
- timestamp: 2026-09-20T22:05:00-07:00
  checked: Same-principal direct vulnerability APIs versus Copilot tool metadata
  found: Direct /vulnerabilities/summary reports 130 CVEs and 2 affected servers with fresh evidence at 2026-09-21T04:15:48Z; /vulnerabilities/exposures reports 130 rows and /asset-exposures reports 2 rows. A repeated Copilot turn passed empty arguments to cve_exposure, which returned total_count=8508, returned_count=25, completeness=complete and reported freshness as_of 2026-09-19T23:05:18Z; inventory_resources returned total=2. This directly contradicts the earlier narration that the governed exposure query returned 0 findings and healthy-empty completeness.
  implication: Live exposure is neither absent nor empty. The initial false answer is downstream of successful tool retrieval—either nondeterministic provider output or, more likely, prompt/context narration mismatch. Repetition in one response must distinguish them.
- timestamp: 2026-09-20T22:09:00-07:00
  checked: Three-run stability sample of identical authenticated vulnerability question
  found: All three responses were compatibility_rollout; every cve_exposure call was status=ok with total_count=8508 and returned_count=25, yet every Foundry narration independently claimed 0 findings/healthy-empty and no vulnerable servers. Freshness remained reported as_of 2026-09-19T23:05:18Z.
  implication: Provider instability is eliminated for this symptom. The bug is deterministic contradiction introduced between successful tool output and narration, either in local prompt-context transformation or the specialist agent prompt/runtime.
- timestamp: 2026-09-20T22:12:00-07:00
  checked: Deployed compatibility planner and UI
  found: The deterministic planner correctly passes no narrowing arguments to cve_exposure and independently adds inventory_resources for the word servers. The deployed UI renders narration plus tool payloads and explicitly exposes planning fallback details, so it is not suppressing the contradictory evidence.
  implication: Specialist routing and standalone UI suppression are eliminated for the reproduced vulnerability question; the fault lies at or after narration context construction.
- timestamp: 2026-09-20T22:16:00-07:00
  checked: Deployed narration and Foundry prompt construction
  found: _narration_context faithfully creates a facts list from local tool results, but _serialize_bounded_context handles an oversized list item atomically: if the first fact exceeds MAX_CONTEXT_CHARS it breaks with the list still empty. The specialist prompt then explicitly tells Foundry to call its governed remote tools when context lacks the answer, and _extract_text returns only prose while discarding any remote tool-call trace.
  implication: Oversized first-fact truncation can explain both halves of the contradiction—displayed local tools remain nonempty, while narration is generated from an empty local context plus an unexposed second lookup.
- timestamp: 2026-09-20T22:20:00-07:00
  checked: Exact deployed bounding algorithm against a fresh live response
  found: The narration context is 73,917 characters against a 24,000-character limit. Its first cve_exposure fact alone is 72,941 characters; the second inventory fact is 961. Applying the deployed serializer produces a 43-character object with retained_fact_count=0 and retained_tools=[], while the same response still carries cve_exposure total_count=8508/returned_count=25 and narrates zero.
  implication: Context loss is directly reproduced and causally explains why the narrator cannot see the local tool result. The fix must preserve bounded summary facts rather than dropping the first oversized fact wholesale.
- timestamp: 2026-09-20T22:26:00-07:00
  checked: Initial regression-test execution
  found: Pytest did not reach the test because an auto-loaded Phoenix plugin crashes under the repository Python 3.11 environment with a dataclass mutable-default error.
  implication: This is an unrelated test-runner environment issue; rerun with PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 to isolate the target test.
- timestamp: 2026-09-20T22:27:00-07:00
  checked: Focused regression before the fix
  found: With third-party plugin autoload disabled, test_oversized_first_fact_retains_summary_and_later_facts failed because transmitted facts was exactly [].
  implication: The regression test directly reproduces the code defect independent of the live Foundry service.
- timestamp: 2026-09-20T22:30:00-07:00
  checked: Focused regression after the minimal serializer change
  found: The new test passes; oversized nested collections are compacted to one representative item plus an omission marker, while both fact identities and scalar counts remain in valid JSON under 24,000 characters.
  implication: The local fix directly addresses the confirmed context-loss mechanism.
- timestamp: 2026-09-20T22:34:00-07:00
  checked: Boundary-neighbor hardening around the 24,000-character limit
  found: Specified-oracle tests pass for N-1, N, and N+1 serialized context sizes; the fact identity/count remains intact, below-boundary inputs remain byte-equivalent as parsed JSON, and N+1 is explicitly marked truncated.
  implication: The fix covers the exact size boundary rather than only the original 73,917-character sample.
- timestamp: 2026-09-20T22:37:00-07:00
  checked: Adjacent Copilot tests, compilation, and Ruff
  found: All 61 tests in test_foundry_agent.py, test_api_copilot_investigation.py, and test_copilot_evaluation.py passed; both changed files compile. Ruff found only an import-order issue introduced in the regression test.
  implication: Runtime behavior is regression-safe in the adjacent suite; fix the isolated style issue before final guardrail checks.
- timestamp: 2026-09-20T22:39:00-07:00
  checked: Ruff after test import correction
  found: Ruff passes for src/operations/foundry_agent.py and tests/test_foundry_agent.py.
  implication: The local fix and regression test satisfy repository style checks.
- timestamp: 2026-09-20T22:42:00-07:00
  checked: Fresh live-shaped payload through the fixed local serializer
  found: The same 73,917-character two-tool context now serializes to 6,012 characters, retains both cve_exposure and inventory_resources facts, preserves total_count=8508 and returned_count=25, and marks truncation explicitly.
  implication: The fix addresses the exact deployed failure shape without removing the prompt-size ceiling.
- timestamp: 2026-09-20T22:42:00-07:00
  checked: Mutation-test tooling availability
  found: No Stryker, mutmut, or Cosmic Ray configuration/tooling is present in the repository.
  implication: The formal mutation signal is skipped with an explicit reason; revert-and-reconfirm remains required.
- timestamp: 2026-09-20T22:46:00-07:00
  checked: Revert-and-reconfirm guardrail
  found: Removing only the serializer compaction restored the exact regression failure (transmitted facts=[]); reapplying the same change made the regression plus N-1/N/N+1 boundary tests pass again. Ruff and git diff --check also pass after reapplication.
  implication: The new implementation—not an unrelated environmental change—is necessary and sufficient for the local root-cause reproduction.
- timestamp: 2026-09-20T22:50:00-07:00
  checked: Final adjacent and held-out regression suites
  found: 61 Foundry/Copilot investigation/evaluation tests, 78 unified Copilot tests, and 32 orchestration parity tests passed with plugin autoload disabled; no targeted regressions remain.
  implication: The minimal local fix is accepted by all available automated behavior, parity, style, compilation, boundary, and revert checks.
- timestamp: 2026-09-20T22:55:00-07:00
  checked: User-supplied /network screenshot after asking "Analyze the current network topology and identify gaps against Azure best practices."
  found: The page explicitly says "Deterministic evidence is shown. Optional narration is unavailable." and "Showing governed results directly because optional narration is unavailable", renders 25 of 28 records, and separately reports semantic identity resolution unavailable.
  implication: This is direct evidence of a compatibility/non-narrated governed-results path, not an inaccurate narrated Foundry specialist answer. Exact rollout, narration-diagnostic, semantic-degradation, and UI predicates must be separated before deciding whether any new bug exists.
- timestamp: 2026-09-20T22:57:00-07:00
  checked: Configured and project debugger skills
  found: No gsd-debugger agent skill is configured; the repository exposes the gsd-debug project workflow among many unrelated skills.
  implication: Load and follow only .github/skills/gsd-debug/SKILL.md for this continuation.
- timestamp: 2026-09-20T23:00:00-07:00
  checked: Exact deployed web commit 9425d9d2 string locations
  found: Both screenshot messages are literal branches in web/src/components/ui/CopilotDrawer.tsx (banner near line 478 and direct-results copy near lines 551-552). Deployed tests explicitly cover fallback_reason=narration_provider_unavailable and separately cover compatibility_rollout.
  implication: The screenshot is an intentional UI state with test coverage. The exact predicate and API diagnostic must be traced; the wording alone does not prove canonical-versus-compatibility eligibility.
- timestamp: 2026-09-20T23:05:00-07:00
  checked: Deployed CopilotDrawer rendering predicates and focused tests
  found: The direct-results message renders only when `turn.narration` is absent and at least one tool call has status=ok. The exact banner renders when the drawer stage is `fallback`. A test with fallback_reason=narration_provider_unavailable reproduces this state, while a separate compatibility_rollout network test contains deterministic synthesis and explicitly does not render the direct-results message.
  implication: Compatibility routing and narration absence are independent. The screenshot cannot be explained by compatibility_rollout alone; it additionally requires the API-to-drawer projection to produce no narration.
- timestamp: 2026-09-20T23:10:00-07:00
  checked: Deployed /network page and CopilotDrawer request construction
  found: /network builds a bounded page snapshot with buildNetworkCopilotContext, passes it to CopilotDrawer, and the drawer normalizes it to v2 before calling investigateCanonical. Narration exists in the drawer only when `result.synthesis.claims.length > 0`; fallback stage is set when synthesis is degraded or policy_status=fallback without synthesized status.
  implication: The screenshot proves successful tool results plus zero synthesis claims and a fallback/degraded policy state. It does not by itself identify narration-provider failure because any degraded synthesis with zero claims produces the same UI.
- timestamp: 2026-09-20T23:10:00-07:00
  checked: Deployed rollout selector and authorization boundary
  found: Canary assignment is SHA-256(principal subject)-stable with bucket 0-99 and requires bucket < authorized percentage. The strict canonical execution boundary revalidates nonempty matching principal/stable key, canary mode, bucket eligibility, identity hash, authorization identifiers, manifest/reviewed-tree digests, expiry, and execution inputs. Missing Foundry narration is separately optional in Context.foundry_agent().
  implication: Cohort eligibility, authorization, and narration availability are distinct gates. A principal outside bucket 0-9 is expected compatibility; an inside-bucket principal can still fail closed at authorization or degrade at narration.
- timestamp: 2026-09-20T23:15:00-07:00
  checked: Deployed compatibility response contract
  found: Every compatibility Investigation projects policy_status=fallback and fallback_reason=compatibility_rollout. Its `_legacy_synthesis` emits status=degraded, reason=citation_closed_narration_unavailable, and claims=[] whenever answer text is blank OR no eligible citation exists; otherwise it projects a claim. This diagnostic is distinct from canonical `narration_provider_unavailable` handling.
  implication: The screenshot's zero-claim UI is consistent with citation-closed compatibility degradation and does not yet prove the Foundry provider itself was unavailable. The exact question's execution and response metadata must distinguish blank answer from absent eligible citations.
- timestamp: 2026-09-20T23:20:00-07:00
  checked: Strict v2 endpoint's retained-compatibility implementation
  found: The /network drawer posts to `/copilot/investigations`, not either legacy endpoint. For a noncanonical principal, `_execute_retained_compatibility` invokes `run_investigation(page_kind="network_page")`, then always labels synthesis reason `retained_compatibility`; status is compatibility when an answer exists and degraded when it does not. If no answer, it may generate deterministic network claims; otherwise claims remain empty. The strict response explicitly includes rollout.mode/canonical_enabled/shadow_enabled.
  implication: The prior `citation_closed_narration_unavailable` hypothesis applies only the legacy Investigation projection and is wrong for this screenshot. The exact strict-v2 diagnostic is retained_compatibility plus claims=[]; the warning/uncertainty is needed to determine why narration was absent.
- timestamp: 2026-09-20T23:25:00-07:00
  checked: Current Azure Container App list via az
  found: aiops-dev-api now reports latest and latest-ready revision `aiops-dev-api--canary-7179f19d-r1`, whereas earlier evidence showed `aiops-dev-api--canary-0d39d575-r3` at 100% and a zero-traffic stage0 revision on the 7179f19d lineage.
  implication: Live state changed externally during this no-mutation investigation. Current traffic, image, config, and exact 7179f19d source must be re-established before concluding which implementation produced the new screenshot.
- timestamp: 2026-09-20T23:30:00-07:00
  checked: Current API/web deployment metadata via az
  found: API revision aiops-dev-api--canary-7179f19d-r1 is Healthy, active, and receives 100% traffic on digest sha256:61a242bd..., with orchestration=maf, rollout=canary, percentage=10, rollback=compatibility. Web remains 9425d9d2 at 100%. Git commit 7179f19d3ed2 exists locally.
  implication: The screenshot used the already-inspected web renderer but may have used the newly promoted API lineage. No traffic split can explain request variability; principal-stable internal selection remains authoritative.
- timestamp: 2026-09-20T23:30:00-07:00
  checked: Deployed authentication subject precedence and preliminary CLI-token bucket
  found: CurrentPrincipal.subject uses preferred_username, then upn, then oid, then sub. A preliminary calculation using oid yielded bucket 18 and is therefore not authoritative when preferred_username/upn exists.
  implication: Recalculate using exact server precedence before deciding cohort eligibility; the preliminary outside-cohort result cannot be used as final evidence.
- timestamp: 2026-09-20T23:35:00-07:00
  checked: Exact authenticated Azure CLI principal bucket
  found: The token has neither preferred_username nor upn, so deployed auth selects oid. Without exposing the subject, its SHA-256 is 4e003b13... and its stable rollout bucket is 18; at the authorized 10% threshold it is not canonical-eligible.
  implication: For this inspected principal, compatibility_rollout is expected and not an authorization or cohort-selection bug. Repeating questions or changing page context cannot move it into canonical.
- timestamp: 2026-09-20T23:35:00-07:00
  checked: Copilot source delta from 0d39d575 to current 7179f19d
  found: Among auth, Copilot router, investigation, orchestration service, Foundry serializer, and focused tests, only maf_orchestrator.py changed (default-rollout authorization support); retained compatibility, network synthesis, auth subject selection, and prompt serialization are byte-identical.
  implication: The exact /network UI and retained-compatibility behavior traced from 0d39d575 remains authoritative on current 7179f19d. The separately applied local serializer fix is not in the live digest.
- timestamp: 2026-09-20T23:35:00-07:00
  checked: Current revision console logs via az
  found: The bounded console tail showed the current replica and one successful POST /api/v1/copilot/investigate at 04:22Z, but no narration-failure or strict /copilot/investigations diagnostic.
  implication: Replica-tail logs are insufficient to identify the screenshot's narration branch; query the configured Log Analytics workspace across replicas/revisions.
- timestamp: 2026-09-20T23:40:00-07:00
  checked: Cross-replica Log Analytics query via az
  found: Three successful POST /api/v1/copilot/investigations requests occurred on revision 0d39d575 at 04:06:41Z, 04:07:19Z, and 04:10:45Z, consistent with the new drawer interaction occurring before 7179f19d promotion. No `copilot_narration_failed` line was present. The later 7179f19d logs only show legacy /copilot/investigate.
  implication: The screenshot used the 0d39d575 strict endpoint and succeeded at HTTP level. Logs do not prove a provider failure; absence of a failure log makes response projection a stronger candidate.
- timestamp: 2026-09-20T23:40:00-07:00
  checked: Exact free-form network planning and deterministic synthesis coverage
  found: The question matches network intent through "network"/"topology". With no hint, safe_call iterates the network manifest's page tools in order and selects network_topology; only bypass/inspection/firewall-gap/NSG-gap wording reprioritizes firewall_nsg_gaps. `deterministic_network_claims` handles only successful firewall_nsg_gaps payloads with evidence, never network_topology.
  implication: If optional narration is absent, this exact question necessarily yields successful raw network_topology data with no deterministic fallback claim—the screenshot's direct-results shape.
- timestamp: 2026-09-20T23:40:00-07:00
  checked: Retained compatibility answer projection versus deployed drawer consumption
  found: A successful compatibility specialist answer is stored at `synthesis.compatibility_answer`; `synthesis.claims` remains empty unless a deterministic CVE/network claim builder runs. CopilotDrawer constructs narration exclusively from `synthesis.claims` and never reads `compatibility_answer`.
  implication: The UI can declare optional narration unavailable even when Foundry narration succeeded and is present in the API response. This is a concrete code-contract bug independent of cohort selection and provider health.
- timestamp: 2026-09-20T23:45:00-07:00
  checked: Current local branch applicability
  found: The only pre-existing relevant local modifications are the serializer fix in src/operations/foundry_agent.py and its test. Current local Copilot router/drawer are clean but materially older than deployed 7179f19d/9425d9d2: the local strict route is inventory-specific and the local drawer does not yet project deployed synthesis claims.
  implication: A direct local patch to the screenshot's deployed contract would target a divergent code lineage and could conflict with substantial absent release work. Prove the live response first; do not edit the local router/UI merely because they share filenames.
- timestamp: 2026-09-20T23:50:00-07:00
  checked: Live strict /copilot/investigations response for the exact question via az rest, with answer text redacted
  found: Current 7179f19d returned HTTP success with status=ok, network specialist, network_topology status=ok, policy_status=fallback, fallback_reason=compatibility_rollout, rollout.mode=canary and canonical_enabled=false. Synthesis status=compatibility/reason=retained_compatibility had claim_count=0, but compatibility_answer was present from aiops-network-agent/gpt-5.4-mini with 2,078 characters and no uncertainty.
  implication: Foundry narration was available and succeeded. The UI's "optional narration is unavailable" diagnosis is false: the API/web contract drops a valid compatibility answer from the only field the drawer renders. This directly confirms the separate code bug.
- timestamp: 2026-09-20T23:55:00-07:00
  checked: Canonical v2 presentation contract and compatibility_answer consumers
  found: The public CanonicalInvestigationSynthesis type intentionally exposes only citation-closed claims and omits compatibility_answer; no deployed web consumer reads compatibility_answer. The shared presentation converter explicitly renders canonical narration only when claims exist and says withheld narration must not replace governed tool evidence. The legacy answer is retained only as an internal compatibility field.
  implication: Rendering compatibility_answer directly would bypass the canonical citation-closure invariant and could re-expose the previously confirmed oversized-context inaccuracy. The suspected UI omission is therefore not a safe bug fix; the user-visible wording means governed/citation-closed narration is unavailable, not that no model call succeeded.
- timestamp: 2026-09-20T23:55:00-07:00
  checked: Live coordinator configuration and deployed lineage
  found: Revision 7179f19d configures FOUNDRY_AGENT_NAME=operations-copilot and FOUNDRY_AGENT_VERSION=6, plus aiops-network-agent version 16. The exact deployed branch is already available in a separate worktree with only an unrelated untracked .local-rollout-inputs directory.
  implication: An eligible principal has a coordinator version accepted by the route's `coordinator_enabled` gate. Focused tests can verify the full authorization-to-synthesis path without touching the main worktree or its serializer fix.
- timestamp: 2026-09-21T00:00:00-07:00
  checked: Focused exact-lineage canary and network synthesis tests
  found: Five cases passed: validated canary authority attachment, canonical network coordinator planning/final cited synthesis, and the compatibility/shadow/canary rollout matrix. The canary case used bucket 0, executed only the canonical tool path, invoked the configured coordinator, and returned coordinator metadata; noncanonical cases never invoked it.
  implication: No separate code/config/runtime defect was found for principals that are actually in the authorized canonical cohort.
- timestamp: 2026-09-21T00:00:00-07:00
  checked: Final interpretation of the screenshot diagnostics
  found: `policy_status=fallback` plus `fallback_reason=compatibility_rollout` identifies routing. `synthesis.reason=retained_compatibility` with claims=[] means no citation-closed narration was admitted. CopilotDrawer then sets fallback stage and, because an ok tool exists but narration is null, emits both screenshot messages. The 25-of-28 value is snapshot coverage. The semantic-identity warning is separately appended when unresolved domain page evidence is excluded because semantic resolution is unavailable.
  implication: Compatibility selection, governed narration admission, coverage, and semantic identity degradation are independent signals. The screenshot does not evidence a bad canonical answer or an in-cohort narration outage.

## Resolution

root_cause: A valid high-detail cve_exposure payload (72,941 characters for the first fact) exceeds the 24,000-character prompt budget, and _serialize_bounded_context handles that by dropping the entire first facts[] element; the resulting facts=[] prompt lets compatibility Foundry narration answer from a different/ungrounded view and contradict the returned local tool result (0 narrated versus total_count=8508).
fix: Compact an oversized nested context value to one representative list item plus an explicit omission marker and truncate exceptionally long strings, then continue packing later top-level facts instead of discarding the oversized first fact and stopping.
network_follow_up: The new /network screenshot is an expected strict-v2 retained-compatibility projection for the inspected bucket-18 principal. Its generic "optional narration unavailable" copy is triggered by zero citation-closed synthesis claims despite successful deterministic tools; semantic identity degradation is separate. No in-cohort routing/authorization/narration bug was found, so no additional code change was applied.
verification:
  oracle_type: specified
  target_test:
    result: pass
  mutation_check:
    result: skipped
    reason_if_skipped: No Stryker, mutmut, or Cosmic Ray configuration/tooling is present.
    mutant_killed: null
  no_op_deletion:
    result: pass
    deletion_justified_by_rca: false
  adjacent_tests:
    result: pass
    suites_run:
      - tests/test_foundry_agent.py
      - tests/test_api_copilot_investigation.py
      - tests/test_copilot_evaluation.py
      - tests/test_api_copilot_unified.py
      - tests/test_orchestration_parity.py
      - ruff on changed files
      - py_compile on changed files
  revert_and_reconfirm:
    result: pass
    bug_returned_on_revert: true
    fixed_on_reapply: true
  live_pre_fix:
    result: reproduced
    runs: 3
    observation: Every response returned cve_exposure total_count=8508 and narrated zero findings.
  live_post_fix:
    result: pending
    reason: Deployment and Azure mutation are explicitly prohibited; deployed revision remains unchanged.
  guardrail_verdict: accepted
  network_follow_up:
    live_response: "network_topology ok; compatibility_rollout; canary canonical_enabled=false; internal compatibility answer present; public claims empty"
    principal_bucket: 18
    canonical_threshold: "0-9"
    focused_deployed_lineage_tests: "5 passed"
    additional_fix_required: false
files_changed:
  - src/operations/foundry_agent.py
  - tests/test_foundry_agent.py
