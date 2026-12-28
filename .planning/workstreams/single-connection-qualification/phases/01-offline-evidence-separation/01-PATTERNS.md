# Phase 1 source patterns

| Source | Reuse or constraint |
|---|---|
| `scripts/evaluate_agents.py:2129–2266,2414–2467,2695–2702` | Direct completed-artifact validator calls the real release builder. Put marker guards before consumption/recomputation, including case rows before projection. Do not add new gates or change applicable case logic. |
| `scripts/evaluate_agents.py:2299–2317,2655–2763` | Complete check and gate constants and emitter derivation are authoritative. Hoist its prerequisite map and share; test direction of implication and atomic writer non-replacement. |
| `scripts/evaluate_agents.py:2828–2936,2990–3008` | Actual loader/read ordering, offline artifact and revision branches. Keep runtime writer after cases, share its case-independent validator at the existing pre-token read, and preserve ordinary diagnostics. |
| `tests/test_copilot_evaluation_v2.py:59,4567–4603,4702–4783` | Read-only prior art for gate-level negative, exact full evidence and destination safety. Do not import/select because its autouse fixture sets authorization state. |
| `tests/inventory_scope_routes.py:43–101`, `tests/test_api_network.py:70–105` | Real app, local static auth, `Authorizer` and in-process `TestClient`. Reuse source abstractions, not entire test estates, alternate connections, background providers or test modules in the actual fixture runner. |
| `src/api/dependencies.py:339–396`, `src/api/routers/inventory.py:223–235,971–1027` | Scope dependency runs before inventory port resolution; a local counted delegate around `list_resources` supports the no-reader assertion. Keep the real read route and result envelope. |
| `src/intelligence/inventory/group_projection.py:20–29`, `src/api/routers/network.py:213–243,339–356,405–430` | Inventory reports connection dimension unsupported. Anchor its fixture attribution through one local subscription-to-connection source, and exercise supported topology scope separately through the actual route. Network evidence timestamp comes from the snapshot. |
| `tests/conftest.py`, `pyproject.toml:78–80` | Review startup (`src` is intentionally front-loaded), use exact standalone selections and disable cache/plugin discovery under isolated interpreter. |

There is no existing artifact attesting to an actual isolated single-connection
run for a nominated candidate. Do not reuse a synthetic-document validator,
release builder, or existing artifact label for that purpose. Add no
dependency, no change in public API route behavior, and no live client to
the runner. An independent run binding is still needed beyond shape.
