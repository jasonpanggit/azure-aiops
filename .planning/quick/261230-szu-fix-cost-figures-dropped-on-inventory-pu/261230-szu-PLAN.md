---
phase: quick-261230-szu
plan: 01
type: execute
wave: 1
depends_on: []
files_modified:
  - src/onboarding/azure_clients.py
  - tests/test_azure_clients.py
  - .planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-PUBLICATION-REFRESH-2026-12-30.md
autonomous: true
requirements: [QUICK-261230-szu]

estimate:
  tokens: 45000
  raw_tokens: 45000
  tasks: 2
  confidence: low

must_haves:
  truths:
    - "An ingestion run using the real CostActualsSource and AzureCostManagementClient publishes CostActual rows, with cost status complete and verified_scope equal to the subscription."
    - "A subscription is completed and verified only when every response page was read and valid; otherwise it is failed, its partial rows are discarded and other subscriptions continue."
    - "The status method returns failed subscriptions, including when all fail; query_actual_costs still returns rows on partial failure and raises when every subscription fails."
    - "A nextLink is requested only when it stays on the Cost Management endpoint's host and that subscription's query path."
    - "A subscription that ends on 429 or 503 reports an uncapped retry_not_before, or retry_delay_invalid when a retry header cannot be used."
  artifacts:
    - path: "src/onboarding/azure_clients.py"
      provides: "query_actual_costs_with_status, nextLink paging and validation, retry boundary"
      contains: "def query_actual_costs_with_status"
    - path: "tests/test_azure_clients.py"
      provides: "Ingestion seam, paging, failed-scope, retry-boundary and unsafe-link tests"
      contains: "CostActualsSource"
  key_links:
    - from: "src/onboarding/discovery_source.py"
      to: "src/onboarding/azure_clients.py"
      via: "CostActualsSource.fetch_with_status calls query_actual_costs_with_status and gets a CostQueryResult"
    - from: "src/onboarding/ingestion_service.py"
      to: "src/onboarding/discovery_source.py"
      via: "_fetch_cost_actuals turns the CostQueryResult into the manifest cost proof; no edit expected"
---

<objective>
Fix cost figures being dropped on every inventory publication run.

`CostActualsSource.fetch_with_status` calls `AzureCostManagementClient.query_actual_costs_with_status`, which does not
exist. `_fetch_cost_actuals` swallows the error and records status "unavailable" with no rows.

Output: the missing method, returning a truthful `CostQueryResult` (all pages, failed scopes, retry boundary), focused
tests, and a short update to the open item in the 03.7 refresh record.

Offline only. No Azure or Fabric call, publication run, deployment, push or pull request.
</objective>

<execution_context>
@.github/gsd-core/workflows/execute-plan.md
@.github/gsd-core/templates/summary.md
</execution_context>

<context>
@.github/copilot-instructions.md
@.github/skills/aiops-delegated-policy/SKILL.md

Read: `src/onboarding/azure_clients.py` (`CostQueryResult`, `_CostQueryFailure`, `AzureCostManagementClient`,
`_cost_row`, `_retry_delay`), `src/onboarding/discovery_source.py` (`CostActualsSource`),
`src/onboarding/ingestion_service.py` (`_fetch_cost_actuals`), `src/onboarding/inventory_coverage.py`
(`cost_retry_boundary` and the cost checks in `validate_inventory_coverage`), `tests/test_service.py`
(`FakeSource`, `test_ingestion_publishes_cost_management_actuals`).

Response schema: https://learn.microsoft.com/en-us/rest/api/cost-management/query/usage?view=rest-cost-management-2023-11-01
The body is `properties` with `nextLink`, `columns` (objects with `name`) and `rows` (lists). 204 means the resource is
not available. The documented sample nextLink differs from the request in path casing and `api-version`, and carries
`$skiptoken`.

Environment: there is no `.venv` and no `python` command; `python3` has the dependencies. `tests/conftest.py` puts this
tree's `src` first. Outside pytest, set `PYTHONPATH=src`, because the installed package points at a different checkout.
Do not install anything or change `uv.lock`. Do not read or use branch `jasonpanggit-fix-dropped-cost-figures` or
other worktrees.

Baseline on the unchanged tree: the three test files in `<verification>` report 111 passed; ruff passes.
</context>

<tasks>

<task type="tracer" tdd="true">
  <name>Task 1: Carry cost rows end to end through a status-returning query</name>
  <files>src/onboarding/azure_clients.py, tests/test_azure_clients.py</files>
  <behavior>
    - Seam: IngestionService with a real CostActualsSource(AzureCostManagementClient(fake requester)) gives manifest["ontologyInventory"]["cost"] status "complete", verified_scope ["sub-1"], failed_scope [], and publishes the row to current/entities/CostActual.jsonl.
    - Existing query_actual_costs tests in tests/test_azure_clients.py and tests/test_arg_transient_retry.py pass unchanged.
  </behavior>
  <action>
Write the seam test first and confirm it fails on the unchanged source (cost status "unavailable"). Put it in
`tests/test_azure_clients.py`, following the harness of `test_ingestion_publishes_cost_management_actuals` in
`tests/test_service.py` (import its `FakeSource` and `FIXTURE`, or repeat the minimum). Config: subscriptions
`("sub-1",)`, `cost_management_lookback_days=7`, fixed clock. The fake credential and requester supply only the token
and the HTTP response; shape the body on the official schema, with a usage date inside the window and a synthetic
resource ID under `sub-1`.

Add `query_actual_costs_with_status(subscription_ids, *, end=None, lookback=timedelta(days=30)) -> CostQueryResult`
to `AzureCostManagementClient`. Move into it the existing scope and lookback validation, token acquisition, date
window and bounded `ThreadPoolExecutor`. Collect rows, completed and failed subscriptions. Set
`verified_subscriptions` equal to the completed ones. Return all three subscription tuples sorted. It returns, and
does not raise, when every subscription fails, so the coverage gate and `cost_retry_boundary` can see the failed scope.

`query_actual_costs` delegates to it and keeps its contract: rows on partial failure; when no subscription completed
and at least one failed, raise RuntimeError with the current "failed for every subscription in scope" message.

Do not edit `CostActualsSource`, `ingestion_service.py` or `inventory_coverage.py`. If a test proves one of them must
change, make the smallest change and record why in the summary.
  </action>
  <verify>
    <automated>python3 -m pytest tests/test_azure_clients.py tests/test_service.py tests/test_arg_transient_retry.py -q && python3 -m ruff check src tests</automated>
  </verify>
  <done>The seam test failed before the change and passes after it; existing tests pass; committed as `fix(261230-szu): ...`.</done>
</task>

<task type="auto" tdd="true">
  <name>Task 2: Report complete only for fully read scopes, with paging and retry boundary</name>
  <files>src/onboarding/azure_clients.py, tests/test_azure_clients.py, .planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-PUBLICATION-REFRESH-2026-12-30.md</files>
  <behavior>
    - Two pages joined by a docs-style nextLink (different path casing and api-version, with $skiptoken): both pages' rows returned; the second request is a POST to the exact link with the same JSON body and no params.
    - One subscription ok, one ending on 429 with max_retries=0 and a header of 600: the failed one is in failed_subscriptions, retry_not_before is aware UTC about 600s ahead (assert between before+600 and after+600), retry_delay_invalid is False.
    - An unparseable retry header on a final 429 sets retry_delay_invalid True; an HTTP-date Retry-After yields that instant.
    - Unsafe nextLink (other host, or another subscription's path): only that scope fails, its first-page rows are dropped, and the link is never requested.
    - A repeated nextLink, a 204, and a non-list row each fail the scope.
  </behavior>
  <action>
Keep these cases compact (parametrize the failure variants).

Paging: read `properties.nextLink` (absent, null or empty ends). For a next page, POST the same JSON body to the link
without a `params` argument, so the link's own query survives. Every page goes through the existing 429/503 retry loop.
Before requesting a link, require: string; scheme https; hostname equal to the `endpoint_template` host; port None or
443; no username, password or fragment; no path params; path equal under casefold to that subscription's query path.
Do not require the same `api-version`. Reject a repeated link, and bound pages with a class attribute `max_pages`
(1000). That Cost Management expects a POST with the original body for nextLink is an assumption that cannot be checked
offline: say so in a one-line code comment and in the summary.

Scope failure: a subscription completes only if every page is valid. Fail it, discarding its partial rows, on: a final
status other than 200 (this includes 204 and other non-error statuses), invalid JSON, a non-object payload, missing or
non-object `properties`, missing or non-list `properties.rows` (no more defaulting to empty), any non-list row (no more
silent skipping), a rejected, repeated or over-limit nextLink, or a transport error. Catch RuntimeError, TypeError,
ValueError, `httpx.HTTPError` and `httpx.InvalidURL` per subscription so others continue. No log line or exception
message may contain the nextLink or its skiptoken: for transport, URL and decoding errors log the exception class name
only, and never interpolate the link.

Retry boundary: when a subscription's final response is 429 or 503, inspect all four headers listed in `_retry_delay`
and take the largest delay, with no 120s cap. Values are seconds; `Retry-After` may also be an HTTP-date (RFC 9110,
`email.utils.parsedate_to_datetime`; a past date means zero delay). `retry_not_before` is aware UTC now plus the delay.
A header that is present but unparseable (including empty or a timezone-less date), negative, non-finite, or overflows
the timedelta or datetime sets `retry_delay_invalid`. Carry both on the existing `_CostQueryFailure`, and aggregate
across subscriptions: max boundary, any invalid flag. With no retry header, leave None and False. Do not change
`_retry_delay` or the in-loop sleep behaviour; ARG shares it.

Record: in the 03.7 refresh record, rewrite only item 2 under "## Open" in two or three sentences: fixed offline under
quick task 261230-szu, not run live, and the published job image does not contain it. No tenant or subscription IDs.
  </action>
  <verify>
    <automated>python3 -m pytest tests/test_azure_clients.py tests/test_service.py tests/test_arg_transient_retry.py tests/test_identifying_values_guard.py -q && python3 -m ruff check src tests</automated>
  </verify>
  <done>All behaviors pass, open item 2 says fixed offline and not run live, and the work is committed as `fix(261230-szu): ...`.</done>
</task>

</tasks>

<threat_model>
## Trust Boundaries

| Boundary | Description |
|----------|-------------|
| client to Cost Management | A response-supplied nextLink receives the connection bearer token |
| Cost Management to published evidence | Provider data is recorded as complete and verified |

## STRIDE Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation Plan |
|-----------|----------|-----------|----------|-------------|-----------------|
| T-261230-szu-01 | Information Disclosure | nextLink request | high | mitigate | Host, scheme, port, userinfo and per-subscription path checks before any request; unsafe-link test |
| T-261230-szu-02 | Tampering | completion evidence | high | mitigate | Completed and verified only after every page is valid; partial rows discarded |
| T-261230-szu-03 | Denial of Service | paging loop | medium | mitigate | Repeated-link rejection and max_pages |
| T-261230-szu-04 | Information Disclosure | client logs | low | mitigate | No nextLink or skiptoken in client log or exception text |
| T-261230-szu-SC | Tampering | package installs | high | accept | No package is installed or changed |
</threat_model>

<verification>
- `python3 -m pytest tests/test_azure_clients.py tests/test_service.py tests/test_arg_transient_retry.py -q`
- `python3 -m ruff check src tests`
- `git status` shows no `uv.lock` change and nothing outside `files_modified` plus this quick directory.
</verification>

<success_criteria>
- The must_haves truths hold in offline tests.
- Commits use `fix(261230-szu): ...` with the trailer `Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>`. No push, no pull request, no live call.
- The summary records what was not proven: no live run; the POST-to-nextLink assumption; CostActual rows have not reached Fabric through this path live, so their effect on publication size and time is unobserved.
- Independent review is a separate `gsd-code-reviewer` run writing `261230-szu-REVIEW.md`; the executor does not write or approve it.
</success_criteria>

<output>
Create `.planning/quick/261230-szu-fix-cost-figures-dropped-on-inventory-pu/261230-szu-SUMMARY.md` when done.
</output>
