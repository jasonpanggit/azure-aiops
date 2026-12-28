# Owner decision record: full and narrow evidence compatibility

**Planning only.** The coordinator relayed `require_full`, “Require complete
full-evidence format (recommended; may break older callers),”
`call_4ce9004639104bdb900804ea3ed3de35`. The coordinator subsequently relayed
that the owner selected `correct_and_review`
(`call_431cc2c9b74a455883b5a14d665f8538`, forwarding envelope
`call_q6wF1sUeaDWUSxQ6ZABRwldn`): correct inconsistent/mixed evidence,
produce an actual candidate-linked offline fixture receipt, record
incomplete evidence as HOLD, and reject evidence without a nonblank
revision before live calls. These settle the prior planning questions;
they do not identify the approver independently in this worktree or
authorize implementation, the actual candidate run, or live/release work.
The separate approval of the exact amendment bytes was also reported by
the coordinator (`call_7dff155f12714ddb987b7f485107a27b`).
After the three-round review hold, the coordinator relayed one further
focused planning-only `correct_and_review`
(`call_dd75af86d8ee45239a8f13f09f20b802`, forwarding envelope
`call_9e90bc7264904e3cb088458e6d6c2aa9`), to address the provider map
finding and re-review the exact changed specification. The relay does not
authorize implementation, testing, candidate or release activity.
The coordinator separately relayed one focused planning-only correction
for contradictory partial evidence (`call_faab60dc1c06467098cd8109406e3c6a`,
forwarding envelope `call_cI6mXkD4PQsvBCZ4vLVZMQAi`): use necessary
prerequisites of supplied true gates and supplied true checks solely to
detect contradictions before token acquisition. Keep the settled provider
map and other gates unchanged. This relay grants no execution authority.

## Local caller evidence

| Observed source | Role |
|---|---|
| `scripts/evaluate_agents.py:2655–2763,2990–3008` | Runtime result → full emitter → exact `revision`, `runtime_checks`, `gates` output; same-run consumer passes `gates` to the builder. |
| `scripts/evaluate_agents.py:2910–2936` | Separate input loader historically ignores runtime checks, accepts partial/extension fields and defaults falsy `gates` to an empty map. No-truthy-revision invocations ignore parsed gates in a diagnostic run. JSON duplicates are not rejected. |
| `docs/runbooks/copilot-orchestration-rollout.md:517–544` | Runbook uses the runtime result/output flags and validates the resulting release artifact; it does not show separate-input `--validation-evidence` use. |
| `tests/test_copilot_evaluation_v2.py:4702–4732,4801–4820` | Emitter and same-run builder prior art, not a deployed consumer. |
| `tests/phase_03_8/test_four_arm_evaluation.py:36,223–230` | Calls the full release artifact validator; not a separate-input evidence caller. |
| `historical-recovery/preserved-review/tests/tests/test_copilot_evaluation_v2.py.txt:1801–1865` | Preserved historical revision-plus-gates test, not an active producer or caller. |

Tracked search found no active invocation of `--validation-evidence`
outside the evaluator. This does not cover saved external files, operator
practices, or automation in other repositories.
A tracked JSON search for the exact `thresholds_sha256` property found
only the Phase 03.8 validator schema (`evals/phase_03_8/live-validator-schemas.v1.json`),
not a checked-in completed baseline using that field. This is limited to
tracked JSON and not evidence of compatibility with saved external files.

## Compatibility deltas under the relayed direction

| Input or outcome | Current → planned |
|---|---|
| Genuine complete emitter output | Remains accepted, even with false checks/gates. Preserve exact map, gate calculation and normal builder outcomes. |
| Matching revision, consistent typed known-field subset | Legacy input could reach live evaluation; some produced full `HOLD` (exit 3). Now exit 3 pre-token with a **non-release** stdout HOLD of `kind: full_evidence_preflight`; no full artifact or gate credit. Exit 3 alone does not distinguish full evaluation and preflight. Callers must check the receipt kind and existence of their expected output. Supply an unmodified complete emitter file for the normal full path. |
| Unknown/extension names, invalid maps, invalid/reused keys, or conflicting check/gate values | Some were ignored or accepted; now exit 2 pre-token and no receipt. Explicit and logically implied contradictions are invalid even in a partial document. Implied facts do not satisfy completeness, substitute for observations, or authenticate a consistent full-shaped input. |
| Evidence paired with omitted, empty, or whitespace-only revision | Previously a diagnostic could start, an artifact-mode invocation could ignore the separate evidence file, or the paired runtime path could start evaluation for whitespace-only revision. Now both evidence flags require nonblank CLI revision before any file open or token. Consumed evidence payloads also require exact revision pre-token; missing/mismatched runtime revisions used to be caught after cases in the writer. Remove unused evidence for ordinary diagnostics. |
| Raw runtime-E2E result missing required passed-result facts, wrong mode/status, invalid checks or inconsistent promotion | Formerly failed after case execution in the writer; the same case-independent requirements now reject pre-token, exit 2 without receipt. Genuine admitted raw runtime results and unrelated producer diagnostics remain unchanged. |
| `--validate-artifact` plus evidence and a nonblank revision | Still validates only the consumed full release artifact, not the ignored evidence file. This is not a cross-type exemption for the consumed artifact. |
| Narrow or mixed content at a full boundary | Reject reserved narrow markers in full CLI and direct inputs, including case rows before field projection; preserve unrelated unmarked extensions where allowed. Strict parsing of the three evidence files rejects duplicates, non-object JSON and malformed/unsupported encodings with sanitized diagnostics. Artifact-file read failures return 2 without disclosing the path; mixed objects return 1 with only the fixed problem. The separate dataset/thresholds missing branch and ordinary invalid unmarked artifact diagnostics remain unchanged. |
| Marked `provider_availability` map | Previously accepted by the release CLI and builder and could appear in the artifact. Now rejected before token on the full-release CLI and before scoring on direct builder calls. Only the shared reserved marker predicate changes admission; preserve the existing parser, unmarked extensions, provider gate logic, and ordinary no-release diagnostics. |
| No evidence flag in ordinary diagnostics | Preserve normal parser/token/case/output/exit behavior. Test only inert in-process substitutes. |
| Actual offline receipt | Values are exact and unverified declarations, not a deployment locator in use. The original restrictive placeholder-only proposal is superseded. Full and narrow validators reject each other's artifacts. An actual receipt is not produced by planning or from a test result. |

**Remaining owner risk disposition:** before implementation, document any
identified external partial/extension/duplicate-input or output consumer's
migration, or obtain direct acceptance of residual external compatibility
risk. Do not infer acceptance from the direction to prepare this plan.
Shape and consistency cannot authenticate a deliberately rewritten,
unmarked complete object. This is an intrinsic evidence limitation, not a
reopened decision to waive independent full or narrow provenance checks.
Still pending independently reviewed exact artifacts, direct implementation
authority, isolation verification, a later nomination/actual receipt run
approval, and all existing live and release decisions.
