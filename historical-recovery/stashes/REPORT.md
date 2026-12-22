# Stash recovery and reconciliation report

Unfinished, inert historical snapshots only. No historical source or tests were executed.

Baseline: local `refs/remotes/origin/main` at `9d37bc8a38901c560e5b7b5c4bb5f6e7d79f927d`; no network refresh was performed.

| Stash at review | Commit | Retained here | Other entries |
|---|---|---:|---:|
| 0 | `d370dd6922d3087d5e9a62f93674f8768773724b` | 0 | 3 |
| 1 | `58db00cca0572413c1deeb4813028524984dcd89` | 0 | 20 |
| 2 | `46fecff7ecd5ad320054d9a2789a4ffb521db8ff` | 1 | 2 |
| 3 | `4758d8e393b6e2b1580c50f14dee7d57d63ebe4b` | 0 | 5 |
| 4 | `4ad41d2e0fe0efcac2ae52f7d77afa806653aee8` | 4 | 40 |
| 5 | `fa66a05f24bc48f071decf7461c44aaba8932039` | 1 | 1 |
| 6 | `03404e4eda01e40f6494231e9daf1009417564ed` | 1 | 0 |
| 7 | `609e760a2e657565e231cd6cdeb271f7e02936ae` | 1 | 1 |
| 8 | `795b15314fd3292cee2c77d2c5e49d9a6eace007` | 2 | 2 |
| 9 | `a9b6c0386838122c37e4803b94c64633120901e9` | 2 | 0 |
| 10 | `38570a9dc7ec7439dfb44363e4d7648a0161d894` | 3 | 9 |
| 11 | `c525e0811309f4989852525c7ccefa8681fab911` | 0 | 7 |

## Dispositions

- omitted: binary, screenshot or generated plan: 6
- omitted: byte-identical to another existing recovery snapshot: 23
- omitted: byte-identical to current origin/main: 3
- omitted: deployment evidence outside requested source/test scope: 1
- omitted: documentation outside requested source/test scope: 1
- omitted: planning, state or phase evidence outside requested source/test scope: 12
- omitted: private or generated live evidence: 6
- omitted: stash edits present on baseline with unique exact surrounding context: 9
- retained: unfinished inert historical snapshot: 15
- withheld: alternate authorization stash is review-only: 20
- withheld: possible credential-like literal, not inspected: 1
- withheld: unclassified potential environment identifiers: 8

The manifest accounts for all 105 inventoried entries, including each omitted or withheld item. Retained entries include original path, stash SHA and full-content SHA-256. Byte-identical files already preserved in other recovery directories are referenced, not copied. All 12 index-parent trees matched their bases, so no additional staged-only variants were found. The alternate authorization stash remains review-only; its contents were not opened during this reconciliation.

## Unresolved sensitive candidates

- Stash 0, `infra/scripts/setup-entra-app.sh`: Untracked identity setup source contains unclassified identifier and address patterns. Withheld; live identity operations are not authorized.
- Stash 2, `tests/test_remediation_execution_service.py`: Public or synthetic endpoint and subscription fixtures; one resource-group identifier remains unclassified.
- Stash 3, `tests/test_api_copilot_unified.py`: Several synthetic subscription fixtures; a named service host and resource-group identifiers remain unclassified.
- Stash 4, `infra/scripts/push_inventory_refresh_pipeline.py`: Source has unclassified endpoint hostnames; two of six baseline-relative changed hunks lack exact baseline context.
- Stash 4, `tests/test_api_network.py`: Synthetic repeated-digit UUID fixtures; private network addresses and resource-group identifiers are not established synthetic.
- Stash 4, `tests/test_api_runtime.py`: Resource and email-shaped identifiers remain unclassified; they may be test syntax or environment-specific.
- Stash 4, `tests/test_inventory_refresh_pipeline_script.py`: Endpoint hostnames remain unclassified; file was untracked and has no captured common base.
- Stash 10, `web/src/app/connections/page.test.tsx`: Possible credential-like literal: content not inspected during reconciliation; private review required.
- Stash 11, `tests/test_incremental_sync.py`: A UUID, resource names and non-example endpoint hosts remain unclassified; live-environment attribution is not established.

The classification distinguishes obvious synthetic fixtures and a shared public service endpoint from unclassified identifiers; an unclassified identifier is not proof of a real environment. The possible credential-like literal was not inspected. Details and scanner output remain private.

## Semantic reconciliation

For each eligible non-credential entry the manifest records either exact baseline equality, unique anchored changed-hunk comparisons, an untracked snapshot with no common stash base, or a blocker. Nine changes have every changed hunk textually represented with unique surrounding baseline context; three snapshots are byte-identical to baseline. Twelve untracked snapshots have no captured common stash base, and 34 tracked candidates retain at least one hunk without exact baseline context. Those candidates remain behaviorally unassessed; the manifest identifies each path and the reason. A textual match does not prove runtime equivalence.

Previous integration evidence verified selected cases in stashes 3, 4, 7 and 11, not their complete files. Exposure variants remain unresolved. Do not execute, activate or deploy these snapshots without separate three-way behavioral reconciliation, independent review and existing approval gates.

Full-content candidate scans used offline Gitleaks with `--ignore-gitleaks-allow --redact 100`; conservative identifier and host checks were followed by context classification. Clean scans do not prove safety. Stashes were not applied, changed or dropped.
