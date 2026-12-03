---
status: resolved
trigger: "Troubleshoot why https://aiops-dev-web.greenpond-732382e3.australiaeast.azurecontainerapps.io/remediation takes so long to load"
created: "2026-09-20T23:06:26-07:00"
updated: "2026-09-20T23:42:00-07:00"
---

# Debug Session: Remediation Page Load Latency

## Symptoms

- Expected: The deployed `/remediation` page becomes visibly useful and interactive promptly after navigation.
- Actual: The deployed `/remediation` page takes noticeably too long to load.
- Errors: No explicit error message was reported.
- Timeline: Reported against the live development URL on 2026-09-20; whether it previously loaded faster is unknown.
- Reproduction: Navigate to `https://aiops-dev-web.greenpond-732382e3.australiaeast.azurecontainerapps.io/remediation` and measure document, JavaScript, API, render, and time-to-usable latency.

## Current Focus

- hypothesis: "Confirmed: request-thread cache expiry rebuilt the hybrid remediation planner and its live vulnerability service, delaying the first authenticated plans response."
- test: "Focused lifecycle and cache test suite plus static lint"
- expecting: "Post-deployment, a cold API replica and 30+ second idle period retain sub-second/normal remediation-plans latency because the planner is refreshed before request handling."
- candidate_causes: "code: confirmed synchronous TTL rebuild; environment: activating canary eliminated (0% traffic); network: ingress/TLS bounded below one second after connection; data: upstream provider coldness amplifies the pre-fix rebuild."
- next_action: "source remediation is complete; after the release freeze, deploy the source-only API change and repeat the 35-second-idle authorized browser/API timing trace as deferred production evidence"

reasoning_checkpoint:
  hypothesis: "A 30-second TTL expiry causes hybrid vulnerability/remediation construction to run synchronously on the first remediation-plans request, blocking the page because the route cannot select a plan before that request completes."
  confirming_evidence:
    - "Authorized deployed plans request took 28.209s, followed immediately by 0.556s and 0.552s warm requests."
    - "After a 35-second idle period exceeding the configured TTL, the next request took 2.144s followed by 0.555s and 0.622s."
    - "src/api/runtime.py rebuilds hybrid_vulnerability and hybrid_remediation synchronously on a 30-second expiry; src/api/routers/operations.py calls them on the remediation-plans request path."
  falsification_test: "If the lifecycle worker fails to call the planner before request handling or a post-expiry planner request still invokes its builder, this hypothesis/fix is false."
  fix_rationale: "Warming at application startup before traffic and refreshing at the 30-second expiry moves rebuild work off the request path without changing cache consistency, locking, or request semantics."
  blind_spots: "The fix is local and cannot be deployed during the release freeze; the exact production warm-up timing must be validated after a permitted deployment."
  candidate_causes:
    - "code: synchronous cache miss in hybrid_vulnerability/hybrid_remediation"
    - "environment: activating canary revision (eliminated because it receives 0% traffic)"
    - "network: TLS/ingress latency (measured separately and substantially smaller)"
    - "data: variable upstream provider coldness amplifying cache-miss duration"
  and_gate: "yes — the user-visible 28-second delay requires the code path to rebuild on request after expiry and an upstream provider cold path; the code fix removes the request-path condition even when provider coldness occurs."

## Evidence

- timestamp: "2026-09-20T23:07:36-07:00"
  checked: "Phase 03.1 scope, web Playwright configuration, and working-tree status"
  found: "The active reliability phase explicitly includes deployed remediation hardening; Playwright 1.58.2 is available for a direct Chromium trace. The repository has pre-existing user-owned changes, including remediation route files."
  implication: "Live browser measurement is in scope and source edits must be limited to a confirmed cause while preserving existing route changes."
- timestamp: "2026-09-20T23:08:20-07:00"
  checked: "Initial deployed-browser trace launcher"
  found: "The diagnostic script failed before opening Chromium because it imported an unsupported internal Playwright module."
  implication: "No application or deployed-service timing conclusion can be drawn from that failed instrumentation attempt; retry through the supported @playwright/test entry point."
- timestamp: "2026-09-20T23:10:15-07:00"
  checked: "Cold and warm Chromium navigation to the exact deployed /remediation URL"
  found: "The unauthenticated route returned HTTP 200 and visibly showed the sign-in prompt in 899ms cold (document complete 1425ms) and 184ms warm (document complete 217ms). No console errors or failed requests occurred."
  implication: "The public web shell and unauthenticated useful-content path do not reproduce the reported latency. The trace cannot measure post-authentication remediation APIs because no authenticated session is available."
- timestamp: "2026-09-20T23:11:20-07:00"
  checked: "Initial remediation route dependency graph and live web Container App"
  found: "The route loads `operationsApi.remediationPlans` first, selects the first/contextual plan after it resolves, then loads `remediationApi.workflow`. The web app revision `aiops-dev-web--web9425d9d2` is the latest ready revision with successful provisioning."
  implication: "A workflow request cannot explain the delay until after the plans endpoint; the next discriminating test is authorized API timing and API revision health."
- timestamp: "2026-09-20T23:12:20-07:00"
  checked: "API Container App revision inventory"
  found: "The API app is provisioned. Its newest active revision (`aiops-dev-api--canary-05065b82-r1`) is Activating with health `None`; a separate active default revision is Healthy and the app reports a shadow revision as latest ready."
  implication: "Traffic distribution must be checked before treating the activating revision as a cause of latency."
- timestamp: "2026-09-20T23:13:30-07:00"
  checked: "API traffic allocation, deployed runtime API configuration, and repeated anonymous health/readiness timings"
  found: "Only healthy `aiops-dev-api--default-58a54501-r2` receives traffic (100%); the activating canary receives none. The web runtime config resolved to the API FQDN in 541ms. Five health/readiness requests returned HTTP 200 in 719–1299ms total."
  implication: "The activating canary is eliminated. At least 541ms of every fresh client page's first API call is caused by the serial runtime-config lookup, but its total user impact depends on the plans endpoint and token acquisition timing."
- timestamp: "2026-09-20T23:14:30-07:00"
  checked: "Web/API authentication environment configuration"
  found: "The deployed web app has no `NEXT_PUBLIC_ENTRA_API_SCOPE`; the API declares gateway authentication and audience `api://306c1437-0e7d-43bd-940b-79b878166331`."
  implication: "The first token probe used no web-configured scope and did not measure the API. The API audience can be used for one read-only CLI-token timing attempt."
- timestamp: "2026-09-20T23:15:20-07:00"
  checked: "Three direct, authorized GET requests to /api/v1/remediation-plans?offset=0&limit=100"
  found: "All requests returned HTTP 200. The first request had 28.209s time-to-first-byte/total time; the immediately following requests were 0.556s and 0.552s."
  implication: "The first authenticated data request reproducibly dominates page load by roughly 28 seconds and then becomes fast. This confirms a cold-path/cache-fill class of fault rather than a persistent frontend-rendering or canary issue."
- timestamp: "2026-09-20T23:16:25-07:00"
  checked: "Default-revision logs and router/source symbol search"
  found: "The three probe GETs completed successfully on the default revision. The `/remediation-plans` route resolves an unrestricted scope through `_require`, which calls the `hybrid_remediation` provider in `src/api/runtime.py`; that provider constructs `LiveRemediationPlanner` behind a TTL cache."
  implication: "The cache construction boundary is the leading code-level candidate for the measured cold-path delay."
- timestamp: "2026-09-20T23:18:10-07:00"
  checked: "Router, hybrid remediation construction, and planner implementation"
  found: "`/remediation-plans` generates plans synchronously from a `LiveRemediationPlanner`. `hybrid_remediation` constructs that planner by calling `hybrid_vulnerability`; both caches use `_HYBRID_VULNERABILITY_CACHE_TTL_SECONDS = 30` and rebuild on the request thread after expiry."
  implication: "The code predicts a slow first request after every 30-second idle period, directly matching the cold-then-warm timing pattern."
- timestamp: "2026-09-20T23:19:05-07:00"
  checked: "Identical authorized plans requests after 35 seconds of cache idleness"
  found: "The first post-TTL request took 2.144s; the next two took 0.555s and 0.622s. A prior cold first request took 28.209s."
  implication: "TTL expiry reliably shifts work to the first request. Provider coldness determines the magnitude, explaining the variable but visibly slow page load."
- timestamp: "2026-09-20T23:24:30-07:00"
  checked: "Startup warm-up lifecycle regression test, cache/runtime regression tests, Ruff lint, and diff whitespace"
  found: "The API now calls the all-subscription remediation provider during FastAPI startup and refreshes it every 25 seconds. The targeted suite passed 58 tests; Ruff and git diff --check passed."
  implication: "The source change keeps the existing 30-second data-freshness policy while taking the expensive rebuild off the user request path. Deployed verification is pending the release-freeze lift."
- timestamp: "2026-09-20T23:31:00-07:00"
  checked: "Final continuation verification of local fix state, targeted tests, Ruff lint, and diff whitespace"
  found: "The source patch remains limited to src/api/app.py and tests/test_api_providers.py. The final pytest run passed 59 tests; ruff check src/api/app.py tests/test_api_providers.py passed; git diff --check on the touched source/test/debug files passed."
  implication: "The debug session can close as source-fixed with deployment verification explicitly deferred by the active release freeze."
- timestamp: "2026-09-20T23:42:00-07:00"
  checked: "Independent review of the refresh schedule and regression test"
  found: "The initial 25-second schedule would hit a still-fresh 30-second cache, no-op, and defer the real rebuild until 50 seconds. The schedule was corrected to the cache-expiry boundary, and tests now separately prove startup lifecycle and repeated refresh scope resolution."
  implication: "The background worker now invokes the cached provider when it is eligible to rebuild rather than leaving a 20-second request-owned rebuild window."

## Eliminated

- hypothesis: "Traffic to the activating API canary causes remediation latency."
  evidence: "The active ingress traffic configuration directs 100% to the healthy default revision and 0% to the canary."
  timestamp: "2026-09-20T23:13:30-07:00"

## Resolution

- root_cause: "The first authenticated /remediation load blocks on /api/v1/remediation-plans. That route synchronously rebuilds hybrid vulnerability/remediation caches after their 30-second TTL; the live provider cold path took 28.209 seconds in production and 2.144 seconds after a later TTL expiry, versus 0.55–0.62 seconds warm."
- fix: "Added API lifecycle warm-up for the all-onboarded-subscription remediation planner before startup accepts traffic, then a failure-isolated daemon refresh at the 30-second cache-expiry boundary. The existing runtime cache freshness/locking contract is unchanged."
- verification: "Production investigation: unauthenticated browser shell was 899ms cold/184ms warm with no errors; authorized plans was 28.209s cold then 0.556s/0.552s warm; after 35s idle it was 2.144s then 0.555s/0.622s. Local final verification: pytest -q tests/test_api_providers.py tests/test_api_runtime.py passed (59); ruff check src/api/app.py tests/test_api_providers.py passed; git diff --check -- src/api/app.py tests/test_api_providers.py .planning/debug/remediation-page-load-latency.md passed. Deployed post-fix timing remains deferred by the Unified Release Freeze."
- files_changed:
  - "src/api/app.py"
  - "tests/test_api_providers.py"

## Prevention

- why_not_caught: "No existing gate asserted that remediation-plans cache rebuild work stayed off the first user request after the 30-second hybrid planner TTL."
- recurrence_guard: "tests/test_api_providers.py::test_remediation_planner_is_warmed_before_requests asserts startup warm-up, exact cache-expiry scheduling, and clean shutdown; test_remediation_planner_refresh_reuses_the_warmed_subscription_scope locks deterministic all-enabled-subscription refresh input."
- deferred_evidence: "After the release freeze, deploy the source-only API change and repeat the authorized /api/v1/remediation-plans cold, warm, and 35-second-idle timing trace against the live environment."
