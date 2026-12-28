# Phase 1 draft plan review

**Disposition: INCONCLUSIVE / HOLD.** These are independent technical-agent
reviews, not authenticated human sign-off or approval to implement.

Reviewed plan SHA-256:
`bd6b7418e2bd80b8c3365e8c204e467edfd162665ba052c3140ed3fb40cc28dc`.
Reviewed amendment SHA-256:
`f82666fd654e373cdac41d2885e72debe98477a349674e13a8dbba18cad56daf`.
The other reviewed workstream artifacts retained these SHA-256 values:

| File | SHA-256 |
|---|---|
| `STATE.md` | `476ed1eee878bcd7b4b1e53f6a4831553d7c7e83bb58b6cacf983b4a939201b4` |
| `ROADMAP.md` | `bbdcfc0d8bc83f0abea6859755c084e3433a97b47c0bdbb799c85449ee4a5c10` |
| `REQUIREMENTS.md` | `427f2ed39c3a707a1b8f2442c3aeb27ca7fa6eb5aa6cdb7eeb4aca93b61d36cc` |
| `01-CONTEXT.md` | `4ab674581b1c45c994f17ba8c6b0863adf0b58de0b6b919dcfe7462831624086` |
| `01-RESEARCH.md` | `c211fae547da9aa1b2d5abed65f52001920916afbd58b89ca6f7af3fa77c322d` |
| `01-PATTERNS.md` | `9b8e6fe216abb41beefe2dfe5894aa7aac2f5f303e27dfd8c853e9d93ef8ca5d` |
| `01-VALIDATION.md` | `1d0973ae3462b9fac5d036c5eab4381ce7623f5da4e97ebc870898d07dde4bb4` |

## Independent technical reviews

- `gsd-plan-checker` (`qualification-final-checker`) returned **ISSUES FOUND**:
  four blockers and three warnings. The checker said SCQ-02 legacy
  compatibility, authoritative precedence, schema and six edge decisions
  remain unresolved. It also identified a possible contradiction between
  direct writer rejection and preserving an unchanged writer, because the
  writer can ignore extra top-level fields. Warnings cover validate-only
  records, how to detect skipped tests, and unreviewed regression selection.
- `rubber-duck` (`qualification-final-duck`) returned **not execution-ready**.
  It retained the compatibility and authority holds and identified additional
  questions around stripped-tag output, the CLI argument matrix, duplicate
  keys, caller inventory, test verification and case terminology. Its
  proposed disjoint output keys alone do not prove rejection: the existing
  loader can accept legacy-shaped or incomplete input, so any boundary change
  remains subject to compatibility review and operator decision.
- An earlier independent review found missing machine-readable failure
  directions and ambiguity between the direct writer and its CLI path.
  The revised plan adds failure directions and distinguishes the paths. The
  scoped failure-direction probe reported `ok`; the path probe reported
  `not_applicable`, not proof that future test selectors exist.

The revision loop stopped with unresolved and newly identified issues rather
than treating a conditional plan as passed. Reviewers' technical findings
must be resolved and the exact resulting artifacts independently re-reviewed.
Human or other specifically assigned verification remains pending; neither
agent output is a human approval or acceptance of the amendment.

## Required decisions and evidence

1. Inventory legitimate full-evidence producers and consumers; determine the
   supported legacy contract and treatment of indistinguishable or untagged
   input. Record the direct operator decision; preserve the hard hold if
   rejection and legacy compatibility cannot both be achieved.
2. Authenticate the authoritative 03.7 context and any necessary amendment
   adoption/precedence decision for the exact amendment bytes. A relay or copy
   is not an authenticated adoption record.
3. Decide the offline schema, allowed CLI combinations and six unresolved
   edge cases; determine permissible treatment of the existing writer,
   duplicate keys and full-path diagnostics. The final plan must not assert
   that a stripped shape can be distinguished by schema alone.
4. Resolve the technical verification warnings, independently review a safe
   regression/lint selection and no-egress environment, then obtain direct,
   scoped operator authorization before implementation or testing.

No phase, live qualification, release or Phase 03.8 prerequisite is passed
by this record. No live calls, code changes, evaluations, deployment,
promotion, test execution, push or pull request were performed.

## Subsequent independent technical review

The checker (`decision-plan-checker`) returned **ISSUES FOUND** and the
rubber duck (`decision-duck`) returned **HOLD**, both for plan SHA-256
`a37c9d02755190d67ed74bf025a11c9e294c114bff2e2c7025e1ad3ebcffbf88`
and decision brief SHA-256
`ab53fcfc8bbe27e8644b62b30451ad6c4a4b4ee763d177cf3123ccc55b9eb27e`.
Neither is human approval. The checker identified the unresolved SCQ-02
contract, an inaccurate Option A compatibility claim, and a preserved
historical input-flag test. The duck identified the remaining authority,
edge-decision and exact-artifact review holds, plus no-revision, malformed
input, and full-writer origin clarifications.

Subsequent edits clarify those factual findings without making an owner
decision. Because the plan and brief were edited after these reviews, these
verdicts do **not** review their current bytes. Independent checker and
rubber-duck review of the final decision-dependent artifacts remains pending.
SCQ-02, amendment authority and precedence, the six edge decisions, precise
schema and CLI behavior, direct writer/diagnostics treatment, verified
no-egress environment, and direct scoped implementation approval remain HOLD.

## `require_full` frozen-draft review

The coordinator relayed selection `require_full`, “Require complete
full-evidence format (recommended; may break older callers),” as source
call `call_4ce9004639104bdb900804ea3ed3de35`. This supplies a planning basis
only, not independently authenticated identity, acceptance adoption,
implementation authorization or release approval.

Source HEAD: `4f02f622e2829a1028a1dab5959040bccd3055d2`.
Reviewed source blobs at that HEAD:

| Path | Git blob |
|---|---|
| `scripts/evaluate_agents.py` | `30c1e79e5f307e91786fa7696c80db1c3a7e265e` |
| `tests/test_copilot_evaluation_v2.py` | `787a1fa9965faf407b9f06ca74aeece3f31a416f` |
| `tests/conftest.py` | `48936fba0fb18bc29cd3807dfd12e90919f1b64d` |

Both reviewers independently recomputed the same SHA-256 manifest. This
append-only review log is not part of the reviewed specification set.

| File | SHA-256 |
|---|---|
| `ACCEPTANCE-AMENDMENT.md` | `f82666fd654e373cdac41d2885e72debe98477a349674e13a8dbba18cad56daf` |
| `REQUIREMENTS.md` | `3dd6065eaa2021d0ae66790c5192cc9620b0a7e0fc823aa1358c2d17c7536bc9` |
| `ROADMAP.md` | `dfd095a5a25b79437fb5bd35c72180549511e547a6c77f3399cbe94c5dcc0eab` |
| `STATE.md` | `151ccc1ac0ecbb3a52b6af56ce6ea3d1f5d51de1b6d621a8bdd31142c95050d1` |
| `01-01-PLAN.md` | `d2b8808ba276798149966b2405edc9a6fe86828309beb15c663d17b36e26702e` |
| `01-CONTEXT.md` | `78e7458625811e741ef828de9836eb24828e493bd83deea79c4c11ff0a5b52dc` |
| `01-OWNER-DECISION.md` | `2d357fc6e6bba7794606af5e7456723ecb3f4b3284101cbca3430b22310de7d3` |
| `01-PATTERNS.md` | `9d30e9c8addf77ab351d14607f921ba0122bf64418cf6bd4693da2b7ce60157a` |
| `01-RESEARCH.md` | `9ecacff666464b050a77e0a0d9d5d684c3fbb388561b3aefcc7f8b1a9f783797` |
| `01-VALIDATION.md` | `d677d934ac1b4bc0bbd28dc95096b2924e45a118d2478acb320229e641ea7035` |

- GSD checker (`require-full-frozen-checker`): **ISSUES FOUND; conditionally
  sound for planning, execution HOLD.** One execution blocker covering
  unresolved authority, owner decisions and test environment; no additional
  material technical design issue.
- Rubber duck (`require-full-frozen-duck`): **No technical blocking defects;
  implementation HOLD.** Confirmed the fixes and retained non-blocking
  preparation notes: mechanically verify allowlisted startup and fresh
  private pytest scratch (which pytest may recreate); freeze parser/error
  ordering without echoing newly rejected values; keep the legacy module
  excluded; ensure the exact narrow schema remains structurally disjoint
  from writer inputs; use the canonical amendment for the full future gate
  inventory if planning summaries omit detail. None of the future commands
  or environment protections was validated by execution.

The remaining decisions are behavior for a genuinely omitted `--revision`
and confirmation of the proposed separately handled explicitly blank value,
historical and previously uncontrolled diagnostics, external-caller risk
or migration, exact narrow schema/arguments and six edge cases, any demand
for mixed-object rejection at unchanged boundaries, and authenticated 03.7
authority and any necessary amendment adoption/precedence. Complete
conforming input is not authenticated by shape; changing gate consistency
rules is outside this draft. No independent human sign-off or directly
scoped implementation approval has been obtained.

The frozen specification was not edited after these reviews. Changes
resulting from owner decisions or reviewed environment preparation require
re-review of exact changed artifacts. Keep implementation, testing, live
evidence, paid evaluation, deployment, grants and promotion on HOLD.

## Complete-contract recommendation review

The coordinator reports direct owner approval in the parent session of the
exact amendment SHA-256
`f82666fd654e373cdac41d2885e72debe98477a349674e13a8dbba18cad56daf`
(`call_7dff155f12714ddb987b7f485107a27b`). The original approval identity,
wording and time were not independently observed here. The proposed
no-nonblank-revision rejection and narrow contract are not approved.

Both independent reviewers examined plan
`591c2e9c0c54ccb2193b2651d11e6e40121e365ece74ce8652a42eb6707b3494`,
brief `46d38757c43cc7876f6849237e698573ada10bab8d8e6d79fa35c6d78d764275`,
and the same ten-file manifest. The reviews below exclude this ledger.

- GSD checker (`final-recommendation-checker`): **ISSUES FOUND**. The
  future tracer's fixed pytest scratch command does not itself enforce the
  proposed fresh directory on automatic reruns; unsafe reuse is a blocker.
- Rubber duck (`final-recommendation-duck`): **not approvable for
  implementation yet**. Explicit owner decisions remain on the existing
  full-shaped forgery/consistency risk, mixed otherwise-valid objects at
  unchanged writer/validator boundaries versus the amendment's artifact
  separation wording, and the partial-evidence HOLD-to-input-error change.
  It also noted malformed JSON diagnostic wording, scratch enforcement,
  artifact-mode ignored evidence, and synthetic-label interpretation.

These are technical-agent reviews, not human sign-off. The two reviews cover
the current plan and brief bytes, but do not grant approval. The repeated
scratch issue and newly surfaced interpretation decisions remain unresolved;
do not start implementation or represent this recommendation as ready to
approve. The parent must decide the material tradeoffs and the automatic
rerun safety issue must be addressed and independently reviewed on exact
resulting bytes. Root gates, live evidence, 96-case evaluations, measured
spend and separate promotion approvals remain outstanding.

## `correct_and_review` exact-artifact review, current disposition

**HOLD — independent review did not converge within the three-iteration
GSD planning limit.** Do not implement or run anything. The earlier
recommendation above was superseded for planning by the coordinator relay
`call_431cc2c9b74a455883b5a14d665f8538` (forwarded in
`call_q6wF1sUeaDWUSxQ6ZABRwldn`). No previously settled owner choice is
reopened, and the relay is not implementation or actual-run approval.

| Iteration | Ordered ten-file manifest SHA-256 | Independent GSD checker | Independent rubber duck |
|---|---|---|---|
| 1 | `3349d05d6379eb33dd80c067880fdd2aec124c1420ae8897c0d97e8824767d09` | `scq-corrected-plan-check`: ISSUES FOUND (4 blockers, 2 warnings) | `scq-corrected-plan-duck`: approvable for consideration, no blocker |
| 2 | `2161076b7dbcfa162760c6911a14742ddf019346dbe6b8ed3a71dbf01d7c4f15` | `scq-corrected-v2-gsd`: ISSUES FOUND (3 blockers, 1 warning) | `scq-corrected-v2-duck`: approvable for consideration, no blocker |
| 3 | `461cac9256051d566604a95139dd1bdbeef9a51e9a6b980726226c4feb913fe3` | `scq-corrected-v3-gsd`: ISSUES FOUND (1 blocker, 1 warning) | `scq-corrected-v3-duck`: approvable for consideration, no blocker |

Iteration 1 produced the fixes for the case-exempt `tool_grant_parity`
equivalence, runtime revision ordering, original Git tree lookup with
replacement disabled, protected launcher diagnostics/fresh scratch,
static-case selection, and a reviewed no-skip/no-xfail result record.
Iteration 2 produced the pre-token pure runtime schema and consistency
check, no mixed case input before controlled-field projection, mounted
source content proof against original Git blobs before import, and
separate protected actual-run scratch and stderr. Both final reviewers
checked the exact iteration-3 specification, independent of each other.
The final rubber-duck verdict does not overrule the final GSD blocker.

### Remaining scoped blocker and correction recommendation

The plan guards `validation_evidence` and case rows in full scoring, but
does not guard the separate `provider_availability` input. The real
parser admits extra provider names (`scripts/evaluate_agents.py:2643–2652`)
and `main` supplies the map to the builder (`:3001–3008`); the builder
consumes the map for provider gating (`:2566–2580`) and copies it into the
completed artifact (`:2624`). Rejecting it only when later validating an
already emitted artifact is too late. A narrowly scoped correction is to
apply the same reserved-marker predicate to the provider map before
`_token` for full-release CLI invocations and before any direct builder
consumption. Test marked rejection without output, preserve unmarked
provider extensions and all existing provider scoring, and leave ordinary
no-release diagnostics unchanged. This is a technical gap, not another
substantive choice about the agreed evidence policy.

The GSD warning asks for a precise verification-status record: outer
shell syntax and embedded Bash syntax were each checked with `/bin/bash -n`
against the final unchanged launcher texts (as introduced in iteration 2).
Neither launcher, scratch provisioning, pytest, Ruff, nor the fixture was
executed. No test result or live outcome follows. Nonblocking duck
advisories concern conditional Ruff baseline compatibility, broader
legacy-suite isolation/coverage, explicit build-before-nomination order,
typed discrimination for exit 3, and excluding credential-bearing
candidate target forms. Future authorizations and external caller risk
remain pending; no review waived these.

At the cap, request direction for another **planning-only** correction
cycle. Do not override the blocker, edit the reviewed specification before
handoff, or proceed to implementation. Any subsequent changed
specification needs both independent reviews bound to its exact hashes.

### Exact current reviewed bytes

Baseline `4f02f622e2829a1028a1dab5959040bccd3055d2`. Hash each file below in
order from the workstream root with `shasum -a 256` and hash those ten
output lines with `shasum -a 256` to obtain the iteration-3 manifest.
This review receipt itself is excluded.

| Relative path | SHA-256 |
|---|---|
| `ACCEPTANCE-AMENDMENT.md` | `f82666fd654e373cdac41d2885e72debe98477a349674e13a8dbba18cad56daf` |
| `REQUIREMENTS.md` | `c88ccb5333c719577a45be94baea21f82dbdb852de92d5a6a450b8dc25887267` |
| `ROADMAP.md` | `af4bedf8fef1d8b9ecd608df116ba89ed67309b0756de1c1e6381b7650302ba6` |
| `STATE.md` | `052df67b31e40f23674cbac01147c932e1527c6dbd24f28d5d625b7cbac0cfb2` |
| `phases/01-offline-evidence-separation/01-01-PLAN.md` | `c32e289f41488196b4edb651202ec6e9a95068ca68e6a088879e6cfd0da6369a` |
| `phases/01-offline-evidence-separation/01-CONTEXT.md` | `8adefe648e7b08ee539bfa5b4936182c0fc13bb05c42107d8001039455fc1e1a` |
| `phases/01-offline-evidence-separation/01-OWNER-DECISION.md` | `d1ae624ecc421f3d02f96e928093bc47992858936bf8adf3a255b2a77364b54b` |
| `phases/01-offline-evidence-separation/01-PATTERNS.md` | `2e1ea5a92286ed4aa5028cbace7b0245c61b62dfb51b1d2082c817995922e177` |
| `phases/01-offline-evidence-separation/01-RESEARCH.md` | `4f5b57e3e5810fa56dd6fd60d0e115ca7014d21b6bc080614d72941f89dc7961` |
| `phases/01-offline-evidence-separation/01-VALIDATION.md` | `109af6adc30b684b4eddb9be315425fb768360b927bdf4804bd8b5b9f50b1fe1` |

## Focused provider-map correction, current disposition

**HOLD — provider-map planning blocker resolved; independent checker found
a separate partial-evidence classification blocker.** The coordinator
relayed direct owner selection `correct_and_review`
(`call_dd75af86d8ee45239a8f13f09f20b802`, forwarding envelope
`call_9e90bc7264904e3cb088458e6d6c2aa9`), authorizing one further focused
planning-and-review cycle after the previous limit, not implementation,
test execution, the actual candidate run or live/release work.

- `scq-provider-correction-gsd`: **ISSUES FOUND** (1 blocker, 0 warnings).
  Confirmed the prior provider-map blocker is addressed at both actual
  inputs, before token and before scoring respectively, with unchanged
  ordinary diagnostics, extensions and provider scoring. Confirmed the
  outer/embedded Bash syntax-only status is recorded in validation.
- `scq-provider-correction-duck`: **approvable for consideration only**;
  no blocking findings. Confirmed the correction checks the final parsed
  provider map without moving the no-release or offline artifact branch.
  Nonblocking follow-up: pin the planned exit-2 stderr mechanism rather
  than relying on `SystemExit(str)`; explicitly exercise whitespace
  normalization and last-value-wins parsing in the provider tests. These
  are not implemented results. This receipt supersedes stale review
  bindings; no STATE edit is needed for that.

The new blocker is at the **partial full-evidence classifier**. A true
`manifest_projection_parity` gate implies all three prerequisites
(readiness, offline parity and live parity), which force the case-exempt
`tool_grant_parity` to true under the current emitter
(`scripts/evaluate_agents.py:2703–2735`). The reviewed plan tests for all
three being explicitly present, so a partial document that contains
both conflicting gate facts but omits its checks can be misclassified
as recognizable incomplete (exit 3 with a preflight HOLD) instead of
contradictory (exit 2, no receipt). Both paths are pre-token and neither
gives release credit. Recommended correction: use the union of explicit
true checks and the necessary prerequisites of supplied true gates
only to detect contradictions. Do not populate missing fields or pass
gate values downstream. Test the conflicting partial gate pair and a
consistent incomplete control; preserve genuine complete emitter outputs
and separate evidence authenticity. No change to this specification was
made after review. The authorized focused review cycle is exhausted.

### Updated exact review binding

Source `HEAD`: `4f02f622e2829a1028a1dab5959040bccd3055d2`.
Ordered ten-file manifest SHA-256:
`9f2e67079be9d3d3e2b32a76d6cfe9cefd09ebe7c74cf1fb3732c2f96b29c0ae`.
Both reviewers matched it and plan SHA. The same order and recipe as
above apply; files not listed here retain the previous SHA-256.

| Changed specification path | SHA-256 |
|---|---|
| `phases/01-offline-evidence-separation/01-01-PLAN.md` | `cf50d576fab38c8717dec5eca661ca52fe83d09cb30013d4a10f9f2f6fb79481` |
| `phases/01-offline-evidence-separation/01-OWNER-DECISION.md` | `4da71d4cc6bf2840581e9e0bb99d17cf26d9f4e23040b32ec2c0e4740f1abfe4` |
| `phases/01-offline-evidence-separation/01-RESEARCH.md` | `6f8582cb231ee5870eba093fb2465ae6afd20f861c2112b65bec245d7b6bc1c9` |
| `phases/01-offline-evidence-separation/01-VALIDATION.md` | `417afe8ad6131cd01c2e276d32458215f935fb2ca535d29aee85f6739cb78cf3` |

Amendment unchanged:
`f82666fd654e373cdac41d2885e72debe98477a349674e13a8dbba18cad56daf`.
Only static shell parsing and read-only review occurred; no code, tests,
fixture, cloud, release or protected-history work. External caller
risk, independent isolation, direct implementation authorization,
actual candidate run and all downstream gates remain separate.

## Focused partial-evidence correction, current disposition

**Technical plan review passed on the exact bytes below. Implementation is
still on HOLD.** The coordinator relayed direct owner selection
`correct_and_review` (`call_faab60dc1c06467098cd8109406e3c6a`, forwarding
envelope `call_cI6mXkD4PQsvBCZ4vLVZMQAi`) for this one further focused
planning-and-review cycle. It did not grant execution or release authority.

- `scq-partial-contradiction-gsd`: **VERIFICATION PASSED**, zero blockers,
  zero warnings. Confirmed the prior classifier blocker is resolved and
  the settled provider-map guard and downstream gates remain in scope.
- `scq-partial-contradiction-duck`: **no blocking findings; approvable
  for consideration only**. Independently checked the map-only
  prerequisite/contradiction rule and each of the five acceptance cases.

The plan derives required-true runtime checks only to detect contradictions.
A supplied false check in that set, or supplied false `tool_grant_parity`
with all its prerequisites in that set, is invalid before `_token`: exit 2,
fixed stderr, no receipt or output. This includes true
`manifest_projection_parity` and false `tool_grant_parity` when checks are
absent. Consistent incomplete input still records a non-release preflight
HOLD. Inference never fills either map, supplies evidence, changes scoring,
authenticates origin or confers credit. Only complete consistent original
maps are handed through unchanged.

Nonblocking duck advisories for implementation and re-review if any
specification changes: preserve exact `return 2` and fixed stderr without
using existing `SystemExit(str)` or parser usage; make the historical exit
code compatibility delta explicit to consumers; consider extra empty-map,
unrelated false-check, case-exempt and complete-conflict controls; update
relay bookkeeping only in a separately reviewed spec change. These are not
recorded as executed or as blockers. The plan already specifies the exact
return and stderr for the contradiction path. The scoped owner decision
brief and this receipt carry the latest relay provenance. Nothing in the
frozen specification was changed after the two independent reviews.

### Updated exact review binding

Source `HEAD`: `4f02f622e2829a1028a1dab5959040bccd3055d2`.
Ordered ten-file manifest SHA-256:
`e10fa8c6abaeb624eb9db38302c9d671230cd9d6cffe3149cd8951ef0949f14d`.
Both reviewers matched it and the plan SHA. The same order and recipe as
above apply; files not listed here retain the previous SHA-256.

| Changed specification path | SHA-256 |
|---|---|
| `phases/01-offline-evidence-separation/01-01-PLAN.md` | `4db846db2c8ce95306d2eeaf7273ea06d01aabfde48fe317ae85d4cfbfc1da10` |
| `phases/01-offline-evidence-separation/01-OWNER-DECISION.md` | `b49a85c012407186249d89d7287f5615b170dc43f9f70c6c0def6f9e13f12471` |
| `phases/01-offline-evidence-separation/01-RESEARCH.md` | `0da9111fa1bc344f7277cb01fbb722e3e897a14faa53ed18fafc47598adad3b8` |
| `phases/01-offline-evidence-separation/01-VALIDATION.md` | `4a0865a8a171eb5b2c9fbe0f2e6ae1a22f5e01a94ea35ba0debbf8d97c332255` |

Amendment unchanged:
`f82666fd654e373cdac41d2885e72debe98477a349674e13a8dbba18cad56daf`.
Neither review ran a launcher, pytest, Ruff, the fixture, any cloud/live
operation or release work. Pending gates: external caller migration or
direct risk acceptance, independently verified isolation and guarded
test route, direct implementation/test authorization, separate candidate
nomination and actual receipt-run approval, and all live, spend,
promotion and downstream approvals. No implementation has occurred.
