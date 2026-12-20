---
status: diagnosed
trigger: "Investigate the API startup/readiness failure observed for Azure Container Apps revision aiops-dev-api--shadow-7fb08f7e-p235. Facts: exact image/source and specialist env were correct; revision-specific FQDN /health and /ready both timed out at elapsed 0s, 31s, and 63s while revision state remained Activating. Signed contract requires revision-specific /health 200 after 60s, allows bounded /ready 503 during warm-up, and treats post-60 health failure as FAIL. Earlier Stage-0 revisions often needed ~2-3 minutes because readiness depends on runtime provider refresh/Fabric/OneLake. Investigate source code only: API lifespan/startup, /health, /ready, provider refresh/cache-key behavior, and Container App probe definitions. Determine whether revision-specific ingress can expose /health before readiness in this configuration, whether blocking provider initialization or readiness semantics cause the delay, and identify the smallest safe code/config change that can satisfy health-after-60 without masking required provider failures or weakening readiness. Check existing tests and prior patterns. Do not edit files, deploy, or call Azure. Return evidence with file/line references, root cause, recommended change, tests required, and whether the signed matrix itself is internally impossible under ACA readiness-gated ingress."
created: 2026-09-20T10:51:46.956-07:00
updated: 2026-09-20T12:12:00.000-07:00
---

## Current Focus

bug_class: bohrbug
reasoning_checkpoint:
  hypothesis: "The observed timeout requires two conditions: ProviderRuntime's serial initial refresh leaves required providers LOADING behind earlier optional Fabric hydration, so `/ready` remains 503; ACA then withholds revision-specific ingress from that unready replica, so external `/health` times out even though the in-process handler is non-blocking and would return 200."
  confirming_evidence:
    - "Exact `7fb08f7e6` code starts refresh on a daemon thread and `/health` reads only in-memory state, while `/ready` returns 503 for required LOADING/UNAVAILABLE/DEGRADED providers."
    - "Exact runtime insertion order places scheduled optional vulnerability before required exposure_query; a source-isolated experiment reproduced required=LOADING/readiness=degraded while the optional loader blocked, and required-first ordering produced readiness=ready while the optional loader was still loading."
    - "Exact Terraform points ACA readiness at `/ready`, and repository observability documentation says this removes genuinely broken deployments from rotation; the observed revision remained Activating while both revision-FQDN paths timed out."
  falsification_test: "This diagnosis would be false if a direct-to-container request during the same activation showed `/health` itself blocking, or if ACA revision-FQDN ingress demonstrably routed to an unready replica and returned the application's `/ready` 503 rather than withholding the request."
  fix_rationale: "Refresh required scheduled providers before optional scheduled providers. This removes optional head-of-line delay but keeps Exposure SQL and MAF/canonical Copilot failures as required readiness failures. Separately, the signed matrix must observe liveness through an internal probe/control-plane signal, or stop requiring external `/health` while external `/ready` may still be 503; changing ACA readiness to `/health` would satisfy the URLs only by weakening readiness and is rejected."
  blind_spots: "Source-only analysis cannot inspect container logs, prove the live AKV bootstrap value, measure actual Fabric/OneLake/Foundry latencies, or independently validate undocumented ACA revision-host routing beyond repository contract language and the supplied Activating/time-out observations."
  candidate_causes:
    - "code: serial insertion-order refresh executes optional vulnerability/Fabric runtime/cache-key hydration before required Exposure SQL and Copilot publication"
    - "config/platform: ACA readiness probe is `/ready` and revision-specific ingress has no source-defined bypass for unready replicas"
    - "environment: Fabric REST/OneLake/SQL/managed-identity latency amplifies the deterministic ordering; one SQL operation may consume a 30-second timeout"
    - "data: large semantic, patch, Defender, and temporal snapshots increase optional vulnerability hydration time"
  and_gate: "yes — slow readiness alone would permit an internal `/health` 200, and readiness-gated ingress alone would be invisible if readiness completed quickly; together they produce the externally observed health timeout while Activating."
next_action: Return source-only diagnosis; do not edit source, deploy, or call Azure.

## Symptoms

expected: Revision-specific `/health` returns HTTP 200 after 60 seconds; `/ready` may return bounded HTTP 503 during warm-up; required provider failures must not be masked and readiness must not be weakened.
actual: Revision-specific FQDN `/health` and `/ready` both timed out at elapsed 0s, 31s, and 63s while revision `aiops-dev-api--shadow-7fb08f7e-p235` remained `Activating`.
errors: HTTP request timeouts at elapsed 0s, 31s, and 63s; no application response observed.
reproduction: Deploy the exact known image/source and specialist environment to the named ACA revision, then request revision-specific `/health` and `/ready` at 0s, 31s, and 63s while observing revision state.
started: Observed on shadow revision; earlier Stage-0 revisions commonly required approximately 2–3 minutes because readiness depends on runtime provider refresh and Fabric/OneLake.

## Eliminated

- hypothesis: The Resource Health source change in `7fb08f7e6` introduced the startup failure.
  evidence: The exact commit changes only Resource Health API/service/tests/web/planning files and does not modify `app.py`, `providers.py`, `runtime.py`, Docker startup, or Container App probes.
  timestamp: 2026-09-20T11:52:00.000-07:00

- hypothesis: `/health` itself waits for provider refresh/cache-key/Fabric I/O.
  evidence: Exact `app.py:463-489` calls `provider_runtime.health(refresh=False)`; exact `providers.py:347-417` only copies state under `_state_lock`, which is never held during loader/cache-key I/O.
  timestamp: 2026-09-20T11:52:00.000-07:00

- hypothesis: The initial provider refresh is a synchronous FastAPI lifespan gate that prevents uvicorn from serving.
  evidence: Exact `app.py:175-194` runs refresh in a daemon thread; `create_app()` starts it at lines 277-278 without joining. `build_context()` creates ProviderSpec closures but does not invoke loaders.
  timestamp: 2026-09-20T11:52:00.000-07:00

- hypothesis: ACA liveness restarted the container at the 60-second observation.
  evidence: Exact Terraform delays the first liveness probe 60 seconds, then requires 30 consecutive failures at 30-second intervals with a 10-second timeout; the supplied state was Activating at 63 seconds, not evidence of a liveness restart.
  timestamp: 2026-09-20T11:52:00.000-07:00

## Evidence

- timestamp: 2026-09-20T10:51:46.956-07:00
  checked: `.planning/STATE.md` scope
  found: Active Phase 03.1 is Exposure Reliability and Scale; prior work explicitly includes fail-closed Fabric SQL readiness and a recovered live API whose `/health` and `/ready` returned 200 after Fabric recovery.
  implication: The requested source-only readiness investigation is within the active phase and directly related to prior readiness/provider work.

- timestamp: 2026-09-20T11:02:00.000-07:00
  checked: `.planning/debug/knowledge-base.md`
  found: `network-topology-live-ui` documents that `ProviderRuntime.get()` formerly resolved cache keys and could execute loaders synchronously; it was changed to a last-known-good read owned by startup/background refresh.
  implication: Provider refresh/cache-key I/O is a known timing mechanism and is the first hypothesis candidate, but the current startup and probe paths must be checked rather than assumed.

- timestamp: 2026-09-20T11:02:00.000-07:00
  checked: Git history
  found: Relevant commits include `d09843e87`/`84bd8ac67` (`wire provider rollout readiness`), `80c54239d` (`record provider readiness resolution`), and `701c8446d` (`allow bounded API hydration`).
  implication: The repository has explicit prior readiness design changes whose diffs and tests can establish intended startup and rollout semantics.

- timestamp: 2026-09-20T11:12:00.000-07:00
  checked: `src/api/app.py` complete application factory and meta routes
  found: `create_app()` calls `build_context()` synchronously before constructing FastAPI. Once context exists, `_start_background_refresh()` starts a daemon thread whose first action is `provider_runtime.refresh(force=True, blocking=True)`; it does not await that refresh. `/health` calls `health(refresh=False)` and always returns status `ok`; `/ready` invokes `refresh(blocking=False)` and returns 503 while aggregate required-provider state is loading/degraded.
  implication: Provider loading after app construction cannot directly block `/health`; any pre-serving delay must be in `build_context()`, the process bootstrap, server initialization, or ACA routing. Readiness intentionally remains fail-closed.

- timestamp: 2026-09-20T11:12:00.000-07:00
  checked: `src/api/providers.py`
  found: Provider cache keys and loaders execute only inside `refresh()` under `_refresh_lock`; `get()` and `health(refresh=False)` take only the in-memory `_state_lock`. Required providers in `LOADING`, `UNAVAILABLE`, or `DEGRADED` produce aggregate readiness `degraded`; stale/partial providers are accepted by `/ready`.
  implication: Current provider runtime semantics separate liveness from provider readiness without masking required provider failure, but a complete initial provider refresh can delay readiness for the sum of all provider/cache-key operations.

- timestamp: 2026-09-20T11:12:00.000-07:00
  checked: `infra/terraform/container_apps.tf` and commit `701c8446d`
  found: The mutable checkout later diverged from the deployed source, so its current 20s/6-failure probe values are not evidence for this revision. Exact commit `7fb08f7e6` contains the bounded-hydration settings from `701c8446d`: liveness `/health`, 60s initial delay, 10s timeout, 30s interval, 30 failures; readiness `/ready`, 10s timeout, 6 failures.
  implication: The observed 63s failure was not a liveness restart caused by the old short probe budget. All further source claims are anchored to `git show 7fb08f7e6:<path>`, not the moving checkout.

- timestamp: 2026-09-20T11:28:00.000-07:00
  checked: Exact source `7fb08f7e6` provider scheduling and readiness construction
  found: `ProviderRuntime.refresh()` executes scheduled providers serially in insertion order and skips only specs marked `scheduled=False`. Production Fabric marks semantic/semantic_graph/network/incidents/remediation/remediation_catalog deferred, but leaves vulnerability scheduled before required `exposure_query`; change is also scheduled before Copilot. `exposure_query` is required when enabled, and Copilot is required in MAF/canonical orchestration mode. Required LOADING/UNAVAILABLE/DEGRADED/DEFERRED states keep aggregate readiness degraded.
  implication: Optional providers do not semantically count against readiness, but slow optional loaders located before required providers can delay when the required providers are first published. This is initialization-order head-of-line blocking, not a deliberate readiness requirement.

- timestamp: 2026-09-20T11:28:00.000-07:00
  checked: Exact source `7fb08f7e6` process entry and context construction
  found: Container command runs optional fail-fast Key Vault bootstrap before uvicorn. `build_context()` constructs local service/config objects and ProviderRuntime but does not call provider loaders; provider I/O begins only in the daemon refresh thread after FastAPI construction. `/health` reads in-memory state only and always returns HTTP 200.
  implication: Unless opt-in Key Vault bootstrap itself blocks, provider hydration is not a pre-serving lifespan blocker. The source-level health handler is available before provider readiness.

- timestamp: 2026-09-20T11:52:00.000-07:00
  checked: Exact source `7fb08f7e6` Fabric and Exposure loaders
  found: The first scheduled Fabric provider, `vulnerability`, resolves its cache key by calling `fabric()`. That builds the full Fabric runtime: managed-identity credential, Fabric workspace REST resolution, Lakehouse REST resolution, storage clients, and `_build_lakehouse_sql_reader()`. Enabled non-rollback Exposure then runs `require_exposure_ready()`, which performs token acquisition, SQL connectivity, per-table existence/column checks, and two bounded query-shape probes, each through a reader with a 30-second timeout. The vulnerability loader then hydrates semantic/network, patch, Defender, and temporal OneLake data before iteration reaches required `exposure_query`.
  implication: Although refresh is off the request thread, required readiness is subject to optional-provider head-of-line I/O and repeated Fabric SQL probing. A 2–3 minute cold start is mechanically consistent with the source.

- timestamp: 2026-09-20T11:52:00.000-07:00
  checked: Exact source `7fb08f7e6` required-provider rules
  found: Enabled production Exposure makes `exposure_query` required. Terraform defaults `agent_orchestration_mode` to `maf`; MAF/canonical makes Copilot required. `_load_foundry_agent()` validates access before publishing: REST mode acquires an Entra token, while MAF mode constructs the SDK agent. Required provider failure therefore remains truthfully readiness-blocking.
  implication: Returning readiness 200 before these providers succeed would weaken an intentional fail-closed contract; the fix must change scheduling/order or the acceptance observation path, not redefine required failure as ready.

- timestamp: 2026-09-20T11:52:00.000-07:00
  checked: Existing tests and prior patterns
  found: `test_forced_refresh_skips_deferred_provider_io` proves deferral only; `test_initial_get_during_background_startup_does_not_duplicate_io` proves request reads do not block; runtime tests prove Exposure and MAF Copilot failures block readiness; `TestMeta.test_health_is_open` proves `/health` 200 in process. No test asserts required-first initial refresh, a startup time budget, `/ready` 503 while `/health` 200 under a blocked early optional loader, or revision-FQDN behavior while ACA is unready. Prior Phase 10 explicitly fixed optional provider failures making revisions unroutable, and the knowledge base records prior synchronous provider/cache-key I/O latency.
  implication: The existing gates validate individual semantics but miss their composition and platform routing interaction.

- timestamp: 2026-09-20T11:52:00.000-07:00
  checked: Exact source history
  found: Revision source commit `7fb08f7e6` changed only Resource Health files and did not touch startup, providers, app routes, or probes. Relevant behavior predates it: provider iteration is longstanding; `d184579b94` added deferral, `5de62b430f` made Exposure SQL required, `56aa1c494` made Copilot required for MAF/canonical, and `701c8446d` enlarged only liveness restart tolerance.
  implication: This is a latent integration/acceptance-contract defect exposed by the shadow rollout, not a regression introduced by the Resource Health change.

- timestamp: 2026-09-20T11:52:00.000-07:00
  checked: Spectrum-based fault localization prerequisites
  found: There is no checked-in failing test reproducing the reported ACA startup failure and no per-test coverage evidence for a failing/passing spectrum.
  implication: SBFL is skipped; static working-backwards analysis plus focused deterministic tests is the appropriate route.

- timestamp: 2026-09-20T11:52:00.000-07:00
  checked: Initial focused test execution
  found: `python` is unavailable; `uv run pytest` was attempted but failed during unrelated auto-loaded Phoenix plugin import on Python 3.11 (`ValueError` for a mutable dataclass default) before collecting tests.
  implication: Retry with `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`; the failure is an environment/plugin issue, not evidence about API readiness.

- timestamp: 2026-09-20T12:12:00.000-07:00
  checked: Focused existing tests with `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`
  found: 16 focused provider, open-health, and coordinator-construction tests passed. They confirm non-blocking provider reads, open `/health`, and startup error isolation, but do not exercise ACA ingress or required-first scheduling.
  implication: Existing tests are green yet insufficient for the reported composition failure.

- timestamp: 2026-09-20T12:12:00.000-07:00
  checked: Source-isolated experiment executing `7fb08f7e6:src/api/providers.py`
  found: With an optional loader inserted before a required loader, blocking the optional loader produced `during_readiness=degraded`, required state `loading`, and no required-loader call. Releasing it produced readiness `ready`. Reversing only insertion order produced readiness `ready` while the optional loader remained `loading`.
  implication: Optional-provider head-of-line blocking is directly reproduced, and stable required-first scheduling removes it without changing readiness semantics.

- timestamp: 2026-09-20T12:12:00.000-07:00
  checked: Exact Terraform and repository availability documentation
  found: Terraform uses `/ready` as the ACA readiness probe. `docs/pilot/OBSERVABILITY.md:19-23` says a required-provider failure returns 503 and Container Apps takes the deployment out of rotation. No second ingress, sidecar, or health-only route bypass exists; the rollout script merely verifies the revision-specific hostname.
  implication: Under readiness-gated revision ingress, external `/health` cannot be required to return 200 while external `/ready` is allowed to remain 503. That matrix row is internally contradictory.

## Resolution

root_cause: "AND-gate: exact source `7fb08f7e6` serializes scheduled startup providers in insertion order, allowing optional vulnerability/Fabric runtime/cache-key/OneLake hydration to hold required Exposure SQL and Copilot in LOADING; ACA readiness points to fail-closed `/ready` and withholds revision-specific ingress while those required providers are not ready, making the otherwise immediate in-process `/health` externally unreachable."
fix: "Recommended only: prioritize all scheduled required providers before optional providers in `ProviderRuntime._refresh_locked`, preserving fail-closed required-provider semantics; remove the redundant post-readiness `SELECT 1` if profiling confirms it matters. Correct the signed matrix to obtain pre-readiness liveness from an internal ACA probe/control-plane signal, or treat revision-FQDN `/health` as not observable until readiness. Do not repoint ACA readiness to `/health`."
verification: "Source-only: focused existing tests passed 16/16 with pytest plugin autoload disabled; exact-provider experiment reproduced optional head-of-line blocking and proved required-first ordering changes readiness publication without treating optional LOADING as failure. No deployment/Azure verification performed by request."
files_changed: []
