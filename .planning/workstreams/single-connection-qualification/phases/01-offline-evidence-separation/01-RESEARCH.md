# Phase 1: Offline evidence separation research

**Source baseline:** `4f02f622e2829a1028a1dab5959040bccd3055d2`.
Confidence is high for the inspected local source, conditional for the
proposed fixture and future environment. No live observations, test
results or candidate facts are available.

<user_constraints>
Planning and independent review only; do not execute the phases, tests,
fixture, cloud/live/provider calls, deployments, spend, mutations,
promotion, pushes or PRs. Workstream context binds the relayed
`require_full` and `correct_and_review` direction; preserve the exact
approved amendment bytes, existing gate mathematics, protected history
and separate approvals. No actual candidate is nominated here.
</user_constraints>

<phase_requirements>

| ID | Planned research application |
|---|---|
| SCQ-01 | Standalone actual in-process fixture and closed unverified candidate receipt; tests are not the actual receipt. |
| SCQ-02 | Exact full emitter shape, one-way prerequisites, actual load/write/validate/builder boundaries and preserved gates. |
| SCQ-03 | Separate errors and typed non-release HOLD, exact source binding and sanitized diagnostics. |
| SCQ-04 | Exact amendment survives; later independent live provenance, same candidate, repeated evaluations, actual spend and approval remain unmet. |

</phase_requirements>

## Full architecture and compatibility facts

- `scripts/evaluate_agents.py:2655–2763` writes exact full `revision`,
  `runtime_checks`, `gates`. Every computed true gate requires true
  `runtime_readiness`. Scope requires true `scoped_topology_isolation`;
  route-disposition requires offline parity; manifest and tool-grant
  parity require offline and live parity. Applicable cases can make other
  gates false even with true checks. The only case-exempt gate,
  `tool_grant_parity`, equals readiness and both parity checks
  (`scripts/evaluate_agents.py:2320–2361,2715–2735`). These are consistency
  conditions, not proof of full-shaped input authenticity.
  In partial evidence, a supplied true manifest projection gate entails
  the same readiness and two parity checks that force tool grant parity.
  Compare supplied false checks and supplied false tool grant parity
  against the union of supplied true checks and all prerequisites of
  supplied true gates. Use this only to detect contradictions before
  evaluating completeness; the emitter's map and missing fields are not
  changed and no implied facts are passed to scoring.
- `scripts/evaluate_agents.py:2828–2936,2990–3008` has separate pre-token
  loader and runtime reads; the runtime writer runs after case execution,
  and its emitted map enters the same builder. The current separate
  loader accepts known partial forms and other previously tolerated
  inputs. Runtime status, revision, mode, checks and promotion are
  currently validated in the post-token writer; move these pure checks
  earlier without changing accepted inputs or downstream proof logic.
  `infra/scripts/validate-runtime-e2e.sh:237–267` supplies the used fields
  plus unmarked supplemental diagnostics.
  `--validate-artifact` is an earlier offline branch that ignores separate
  evidence. `01-OWNER-DECISION.md` traces current callers,
  outcomes and explicit compatibility deltas.
- `scripts/evaluate_agents.py:2129–2266,2414–2467` validates a completed
  release artifact through recomputation, and uses gate evidence in a
  materially different contract than the raw runtime result or the exact
  full evidence file. Preserve existing builder checks and all normal
  gate outcomes. Guards act on reserved narrow markers before
  consumption; reserve markers instead of replacing the full contracts
  with new closed allowlists at historically open boundaries.
- `_provider_availability` accepts general `NAME=STATUS` extension keys
  (`scripts/evaluate_agents.py:2643–2652`). The CLI parses the map before
  `_token` and forwards it to the release builder (`:2899–2936,3001–3008`).
  The builder separately scores the required providers and includes the
  map in its returned artifact (`:2566–2580,2624`). Check that map at each
  actual entry, before token and before scoring respectively. A late
  completed-artifact rejection is not equivalent. The runtime result's
  supplemental `providers` object is not this argument.

## Fixture path and scope limits

- Inventory `GET /api/v1/inventory/resources` obtains authorized `ReadScope`
  before resolving the port and calling `list_resources`; it returns
  `data.resources`, scope and evidence from the port's `observed_at`
  (`src/api/routers/inventory.py:223–235,971–1027`,
  `src/api/dependencies.py:339–396`). A delegating counted local port can
  establish actual invocation/no invocation in the fixture while running
  real route and authorization logic.
- Explicit `subscription_connection` is not supported for this inventory
  projection (`src/intelligence/inventory/group_projection.py:20–29`).
  Prove scoped subscription and separately record the declared local
  mapping, not route-observed connection enforcement. Real network topology
  computes `service.scoped(...)` from the authorized scope and exposes
  actual resources, scope and fixture observation timestamp
  (`src/api/routers/network.py:213–243,339–356,405–430`), including the
  projected resource connection ID (`src/network/topology.py:1166–1187`).
- `tests/inventory_scope_routes.py:43–101` and
  `tests/test_api_network.py:70–105` independently use `create_app(context)`
  with local static auth and `TestClient`. `src/api/app.py:171–300,334–354`
  starts background work only when relevant providers are configured;
  fixture context must omit those providers. `InventorySnapshot` carries
  local `resource_observations` and timestamp
  (`src/intelligence/inventory/service.py:61–70`), and `NetworkResource`
  carries a connection ID (`src/network/models.py:113–145`).
  The plan uses fixture inputs at real read-service boundaries, not
  response stubs or live app initialization.
- Actual receipt validity depends on an externally verified isolated run
  on a clean, read-only dedicated clone whose original commit tree is
  verified with replacement semantics disabled and with materialized
  file bytes checked against original blob IDs before import. The
  tracked index at the source baseline has regular-file modes only
  (`100644`, `100755`); an unsupported future mode is HOLD, not skipped.
  Unverified exact target/image/
  revision does not make a live deployment observation. Credential-less,
  no-egress and no-outside-write guarantees must be established by the
  future execution environment; `TestClient` and stripped env are not OS
  controls.

## Official reference points and limitations

Reference points for the proposed contracts: [Git status porcelain and
untracked options](https://git-scm.com/docs/git-status),
[Git revision peeling](https://git-scm.com/docs/git-rev-parse),
[Python JSON decoding hooks and exceptions](https://docs.python.org/3/library/json.html),
[Python isolated startup](https://docs.python.org/3/using/cmdline.html#cmdoption-I),
[pytest temporary base directory cautions](https://docs.pytest.org/en/stable/how-to/tmp_path.html#the-default-base-temporary-directory),
and [FastAPI in-process testing](https://fastapi.tiangolo.com/tutorial/testing/).
No provider documentation can settle actual deployed provenance, caller
inventory outside the repository, operator nomination, or execution
environment verification. Those are separate gates, not solved by research.

## Resolved design questions and pending evidence

- Malformed/unknown/inconsistent/revisionless input is an input error;
  typed recognizable partial input and incomplete validly initiated local
  runs record non-release HOLD under the exact plan rules. A false gate in
  complete full emitter output is valid input. No reopening of the relayed
  planning decision.
- Actual isolated local observations, not a prewritten expected/observed
  document, supply the offline receipt. Full mixed-marker checks cover
  every mapped actual boundary. Neither shape nor constraints verify
  independent source; a separate later join is required.
- Unknown external callers, unprovisioned or unverified isolation,
  unverified future test selectors, omitted legacy regression coverage,
  actual candidate nomination and live/deployment/join facts are pending.
  Existing release freeze and downstream phase gates remain intact.
