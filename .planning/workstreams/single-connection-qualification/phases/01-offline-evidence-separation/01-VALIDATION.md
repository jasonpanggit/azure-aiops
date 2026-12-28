---
phase: 01-offline-evidence-separation
nyquist_compliant: false
wave_0_complete: false
---

# Phase 1 validation strategy

Planning only; no pytest, Ruff, candidate fixture or live evaluation ran.
Both outer automated shell commands and their embedded Bash `-c` bodies
were parsed separately with `/bin/bash -n`. That was syntax-only: no
launcher, scratch provisioning, pytest or Ruff ran. The future checks
below are not themselves proof of approval or isolation.

## Startup and scratch contract

Run only after direct authorization and independent proof of credential
inaccessibility, no socket egress/listener access (in-process ASGI exempt),
and no writes outside a dedicated private scratch root. Use a reviewed
already-provisioned interpreter with Python, pytest, Ruff and the repo's
required API/test dependencies. Inspect executable absolute paths, startup
files, interpreter and installed site `.pth` inputs, module imports,
`pyproject.toml`, applicable `conftest.py` and transitive setup. No dependency
install or access to user home/credential stores. Do not inherit runtime,
Git or Python environment variables beyond audited explicit entries.
Fail closed if OS/tooling, filesystem isolation, setup or privileges are
not independently verified. Review the read-only source mount/worktree
and selected test module. Do not import or select the legacy
`test_copilot_evaluation_v2.py` or its authorization helpers: an autouse
fixture writes authorization artifacts and sets deployment state even
without a pytest cache. Record omitted legacy and affected-suite coverage
as a separate verification gap; require an independently reviewed route
before proposing a merge.

Run the two exact `<automated>` commands as shell text, manually after
approval, from the approved repository root. `SCQ_PRIVATE_ROOT` must be an
existing separately approved non-shared physical absolute `0700` directory,
owned by the effective operator, outside the checkout. `SCQ_PYTHON` must be
the verified absolute interpreter. The launcher clears its environment,
checks the root's ownership/mode and physical path, allocates a fresh child
atomically by `mktemp -d` on **each invocation**, checks the child is
owned/not symlinked, creates separate `HOME` and `TMPDIR`, and stops if
`pytest` exists or is a dangling symlink before launching. `--basetemp`
therefore refers to a new nonexistent child, not any previously used
directory, including RED/GREEN reruns. Do not substitute a fixed path,
create `pytest` in advance, re-use a scratch directory, or bypass failed
preflight. Only fixed summaries and the exit number leave the launcher:
preflight tool stderr is discarded, pytest and Ruff output and the JUnit
record stay in operator-owned private scratch for authorized inspection.
Run in a fresh shell without xtrace. No raw logs in a transcript or PR.
The independent reviewer must reconcile the required selector/parameter
inventory with `outcomes.xml` and the protected console summary, verify
no required skip, xfail, xpass or guard trip, and record a bounded result
bound to the exact reviewed files and interpreter before either task can
be marked done. An absent/malformed report or zero exit without that
review is HOLD. Clean up the disposable root by the approved environment
lifecycle. Native tooling must also obey filesystem/egress boundaries.

## Task 1 — actual full paths, independent of narrow app code

| Selector | Required observations |
|---|---|
| `test_scq_full_cli` | Run actual `main()` through valid local dataset/thresholds. Reject omitted/empty/whitespace CLI revision on both evidence flags before file or token, including artifact mode plus the separate-loader flag. Test missing, blank and exact-mismatch runtime payload revision pre-token; normal runtime input reaches the sentinel. Confirm nonblank artifact mode ignores the unused separate evidence path and still validates the consumed artifact. Typed incomplete forms (including revision-only, partial maps and legacy gates-only) give exact `kind: full_evidence_preflight`, exit 3, never the normal full artifact; errors use bounded stderr/exit 2. Cover conflicts, wrong revision including case/whitespace, nonobjects, unknown/missing keys, invalid UTF-8, nested duplicates and escaped-key equivalence, malformed JSON, non-JSON constants, nesting and numeric limits, falsy non-object maps and non-bool entries. An omitted map is incomplete, while explicit null is an error. Verify no token/build/write/path or value echo across rejections. Guard ordinary diagnostic control with inert token, fake case and owned output, asserting normal summaries and exit. |
| `test_scq_full_consumers` | Exercise real loader/runtime/full-artifact CLI, direct writer and builder, and direct completed-artifact validator with standalone narrow envelopes and separately mixed otherwise-valid full inputs. Add individual reserved markers at root and inside objects or arrays; demonstrate that clearing only the markers restores acceptance where the full shape is still valid. Verify duplicate shadowing fails in file consumers. Assert exact errors, scope of each check, no output replacement, and no false rejection on allowable unrelated extensions. Use a real unmodified emitter control and a canonical completed full HOLD control accepted by its real validator (exact case-ID set, no pretend full PROMOTE). Runtime pre-token tests never execute post-token cases. Task 1 uses bounded local test objects matching the documented narrow type, not a candidate receipt. |
| `test_scq_full_preservation` | Compare genuine emitter positive/false controls: true checks with a false case-derived gate, and false readiness with all gates false. Exercise each true-gate prerequisite and both directions for case-exempt `tool_grant_parity`, including a known contradiction in a partial document and an unknown prerequisite with no known contradiction (HOLD). Stop full-loader acceptance at raising `_token`; separately patch only test `select_cases` to return one real canonical static-disposition case (no `--case`), inert token, raising `_run_case` and an asserting raising builder. Verify the builder was reached with the identical typed map, including a false gate, and no release decision/file was emitted. Alone, the real builder with incomplete synthetic case evidence must still deny scope despite external true, with exact missing `scope.cross.principal` in memory and `HOLD`. Check same-run writer uses the real writer and unchanged handoff with entirely inert cases/token/builder; no actual token/HTTP. |

For Task 1 also include the raw runtime
admission matrix in `test_scq_full_cli` (wrong status/rollout mode/threshold
gate set, absent, null, extra and nonboolean checks, contradictory
promotion, and admitted true/promote and false/hold). A pre-token sentinel
must not fire on any failure. In `test_scq_full_consumers`, plant a
reserved marker in an otherwise valid case row separately at the writer
and builder's direct case input before controlled-field projection; reject
with unchanged destination and the same unmarked row still accepted.
Round-trip a real builder-produced full HOLD through the strict completed
artifact CLI reader and verifier inside test scratch.

For the partial classifier in `test_scq_full_cli`, use a matching revision
and claim only the listed gates/checks in each input. At actual `main`,
tripwire `_token` and the builder; assert absent and preexisting `--out`
remain untouched. For invalid inputs assert exit 2, exactly the fixed
inconsistency stderr and empty stdout. For consistent incomplete inputs
assert exit 3, empty stderr and exactly the existing typed preflight HOLD
with no evidence or gate output:

| Supplied facts (all other fields omitted from the maps) | Required outcome |
|---|---|
| `manifest_projection_parity: true`, `tool_grant_parity: false`, `runtime_checks` omitted | Invalid: the true gate alone entails all three checks required for tool grant parity. |
| `route_disposition_parity: true`, `tool_grant_parity: false`, `live_specialist_parity: true` | Invalid: the supplied live check and the true route gate's prerequisites together force tool grant parity. |
| `scope_isolation: true`, `scoped_topology_isolation: false` | Invalid: a supplied false check contradicts a supplied true gate's prerequisite. |
| `route_disposition_parity: true`, `tool_grant_parity: false`, `runtime_checks` omitted | Incomplete HOLD: live parity is not implied. |
| `manifest_projection_parity: true`, `tool_grant_parity` and `runtime_checks` omitted | Incomplete HOLD: logical entailment does not supply missing evidence or synthesize the missing gate. |

Keep the genuine complete emitter positive and false controls in
`test_scq_full_preservation`, including a false case-derived gate with
true checks and the exact, unchanged map at the guarded builder handoff.

In `test_scq_full_cli`, supply actual repeated `--provider NAME=STATUS`
flags with otherwise valid full-release arguments and no evidence flag.
Exercise a reserved narrow-only key and both exact marker pairs; assert
the exact sanitized provider error and exit 2 with no stdout, `_token`
or builder call, and no created/replaced `--out`. Repeat a marked case
with each optional evidence-file mode in turn and tripwire its file read
to establish ordering (leave canonical input reads intact).
An unmarked map using the required providers and an additional provider
must reach the asserting inert builder, with the exact parsed map. Use
the guarded inert token and static-case selector seam for this control.
Use the same marked `--provider` inputs **without** a release revision for
a separate ordinary diagnostic control: normal exit/output with inert
token/case runner and no release builder, not the new marker error.

In `test_scq_full_consumers`, call the real builder directly with the
marks in its separate `provider_availability` input and otherwise
well-formed, unmarked validation and case evidence. Require the exact
`ValueError` before a raising aggregation sentinel; do not call an
artifact validator to trigger this failure. With unmarked extra provider
data and an intentionally incomplete in-memory full HOLD control,
assert no change to the provider gate for the same required providers
and that valid extra entries are still recorded unchanged in the
result's provider map. Exercise matching keys with unrelated values as
unmarked for the exact-pair cases. The tests assert type separation
and compatibility, not provider identity or provenance.

## Task 2 — in-process fixture and receipt

| Selector | Required observations |
|---|---|
| `test_scq_fixture_routes` | Execute the actual runner's three requests through the real app, real read paths and RBAC with a fixture-only nomination/source-reader stub. Assert exact candidate strings unverified, exact observed scope/rows/source, declared registry attribution for inventory, actual serialized resource connection for topology, and denied 403/code/error-only envelope with both deltas zero; the positive counts must prove instrumentation works. Assert missing/empty/unavailable, wrong identities, missing scope, metadata or connection, 404/503/empty 200 denial, invoked reader/resolver, disclosure or controlled interruption cannot be complete. Use explicit test-local fault inputs, not hand-authored success responses. All recorded negatives are HOLD/exit 3 after valid nomination or defined input error before execution. |
| `test_scq_fixture_source` | Test fixed vectors, preapproved paths and minimal Git environment with inert subprocess substitutes, not operator Git in pytest. Assert every Git call disables replacement and resolves the tree from the verified commit; test that an inert double supplying a different value only when replacement is enabled cannot divert the lookup. Independently test failed original tree lookup or different pre/post original trees as HOLD. Assert clean stable source, no assumption/skip/untracked/ignored state. Dirty/mismatch/unavailable preflight never loads app. State change after requests emits HOLD without source success claims. Declared deployment cannot override clean source. Forbidden subprocess/socket/provider/credential/write tripwires fail the test, not masquerade as HOLD. |
| `test_scq_receipt_validation` | Check exact mode grammar, no reads on invalid options, no run/Git on receipt validation, closed nested schemas, zero IDs forbidden for nominations, exact match without normalization, malformed/duplicate/mixed objects, impossible status/completeness and out-of-order timestamps. Run both directions of cross-type tests using the actual local test execution receipt and actual full values. Shape validator must not return an observation or claim authenticity. No logs/tracebacks, destination writes, local principal or response-body disclosure; only protected run stdout contains the exact declaration. |

Also in `test_scq_fixture_source`, use an inert original-tree command
result and actual bounded files in private test scratch with expected
Git blob digests computed independently. Test a file with equal size
and clean-status evidence but different bytes, and wrong mode, link,
missing or non-regular path and unreadable/incomplete listing cases.
Require HOLD and no application import or request on any mismatch.

Import the runner lazily from fixture tests so Task 1 collection does not
require the Task 2 files. For both tasks the independent reviewed record
above is required; execute neither command on unreviewed setup. Nonzero,
no collection, guard trips, unreviewed startup/permission, or missing Ruff
means HOLD. Separately check antecedent Ruff issues against the approved
source baseline after authorization and report them rather than changing
unrelated code to clear them.
The real candidate run has its own separately approved dedicated candidate
checkout, read-only source/import identity, controlled local Git vectors
and exclusive protected stdout/stderr capture per fresh `0700` scratch
invocation; Git diagnostics also remain private. It is **not** a test selector. The
same no-egress and no-credential boundary applies. Later reviewers need
the capture receipt and separate independently established deployment
and route origin before any join.
