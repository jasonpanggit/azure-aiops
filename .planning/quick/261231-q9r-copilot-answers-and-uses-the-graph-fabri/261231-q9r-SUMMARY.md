---
phase: quick-261231-q9r
plan: 01
status: complete
completed: 2026-12-31
commits: 3
plan_head_before: 610b1e75c
plan_head_after: 00eecf30d
key-files:
  modified:
    - src/api/routers/copilot.py
    - src/api/runtime.py
    - src/operations/investigation.py
    - src/ontology/graph_queries.py
    - src/fabric/sync_service.py
    - web/src/app/copilot/page.tsx
    - web/src/app/copilot/page.test.tsx
    - tests/test_api_copilot_requests.py
    - tests/test_api_runtime.py
    - tests/test_fabric_iq_governance.py
    - tests/test_fabric_iq_graph_query.py
  created:
    - tests/test_copilot_named_resource_plan.py
    - tests/test_fabric_iq_projection_fallback.py
---

# Quick task 261231-q9r Summary

Copilot now answers keyed questions on the compatibility path, plans a graph call for a named resource, and the Fabric IQ
projection fallback looks up the subject. Offline evidence only: no Azure or Fabric call and no deploy.

## Commits

- `0c8fa1bd2`: keyed questions are answered on the compatibility path. The key is not echoed and no receipt or thread is
  claimed. The page shows such an answer as not saved to history; any other unconfirmed response still errors.
- `49f393bb5`: a topology, relationship or dependency question about a named resource calls `fabric_iq_topology` first.
  Leading "Show", "List", "Give", "Tell", "Find" (and "me") are not treated as the subject.
- `00eecf30d`: CR-01, WR-01, WR-02 and WR-03 of `03.8-REVIEW.md`.

## Changed assertion

`test_admission_unavailable_never_dispatches` lost its `compatibility` case, which pinned the old 503 refusal. It is
replaced by `test_compatibility_path_answers_a_keyed_request_without_claiming_a_receipt`.

## Verification

- Backend: 570 passed across the new, touched and graph-listed test files; `ruff check src tests` clean.
- Web: `page.test.tsx` 26 passed; `npm run lint` and `tsc --noEmit` clean; impeccable detector returned `[]` for
  `page.tsx`.
- Against the source at `610b1e75c`, 17 of the new Python tests and the new unsaved-answer page test fail.
- `web/node_modules` was missing; installed with `npm ci` through the configured Microsoft feed proxy.

## Limits and observations

- Projected rows carry no subscription id, so under a subscription (or other unmatchable) scope the projection now
  withholds them and reports "unavailable" with that reason, not "empty" and not the rows.
- The dependency graph is called only for a word that exactly matches a resource name in the caller's scoped inventory,
  or for a full resource id (owner decision 2026-12-31, after wording-based guessing kept picking the wrong name). When a
  question names two resources the first candidate is used; at most 5 words are looked up. Ontology entities that are
  not inventory resources are no longer sent to the graph.
- Optional, not changed: `OntologyQueryService._find` matches substrings, so the projection for `vm1` also includes
  `vm10`. Two Info notes remain in `261231-q9r-REVIEW.md`.

## Later changes and final review

After the three commits above, review rounds and the owner's decision changed the planner; `git log` has each commit up
to `334b67779`. `261231-q9r-REVIEW.md` is `clean` for that commit (0 critical, 0 warning).

- Backend: the planner, Copilot request, evaluation and orchestration-policy files passed, and the reviewer ran six
  files (212 passing); `ruff check src tests` clean.
- Web: `page.test.tsx` 26 passed; lint and `tsc --noEmit` clean.
- Through the app with the real in-memory inventory read port (synthetic resources): `vm1` and `VM1` reached
  `fabric_iq_topology`; `vm` did not.

## Delivery and live check

Merged as PR #676 and deployed to dev on 2026-12-31. On the live Copilot page the request-key error is gone and
"what does vm1 depend on?" was answered from the graph. Details are in
`.planning/phases/03.8-native-fabric-iq-adoption/03.8-40-SUMMARY.md`.

## Self-Check: PASSED

The two created test files exist and the three commits are ancestors of `HEAD` (`git log`).
