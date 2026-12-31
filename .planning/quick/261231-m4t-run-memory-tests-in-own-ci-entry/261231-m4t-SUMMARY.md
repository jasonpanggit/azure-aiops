---
phase: quick-261231-m4t
plan: 01
status: complete
requirements-completed: [QUICK-261231-m4t]
key-files:
  modified:
    - .github/workflows/ci.yml
    - tests/test_ci_backend_shards.py
    - tests/test_exposure_history_slim.py
    - tests/test_exposure_history_streaming.py
    - pyproject.toml
    - docs/pilot/CICD.md
---

# Quick Task 261231-m4t: Run the memory tests in their own CI entry

The two Exposure history memory tests carry a `ci_dedicated` marker and run in an extra backend matrix entry,
`dedicated`, instead of inside shard 2, which was the slowest (13.2 of 14 minutes). The required `backend` check is
unchanged.

## Evidence

- `tests/test_ci_backend_shards.py` and the two memory tests pass locally; ruff passes.
- Independent review (`261231-m4t-REVIEW.md`): clean. The twelve shards plus `dedicated` cover every case exactly once.
- CI time: 9.9 minutes end to end on the pull request (run 52916259331, success), against 14 before.
