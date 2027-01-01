---
created: 2027-01-01
title: Run only the CI tests a change can affect
area: ci
files:
  - scripts/ci_scope.py
  - .github/workflows/ci.yml
---

## Problem

The owner asked why CI runs everything when little has changed. Pull requests that change source run the full suite
(about 10 minutes); pushes to `main` run it again, even when the code is identical to what just passed; a narrowed
documentation run still starts 13 test jobs that each install all dependencies.

## Solution

Owner chose to record this for a later, separately planned session. Selection should be a fixed rule, not an agent's
judgement, because a missed test lets a regression through.

- Select tests by which of them import the changed source, directly or indirectly; run everything when the rule cannot
  tell (dependencies, shared test setup, files tests read by path).
- Keep a full run as a backstop, nightly or on `main`.
- Skip the repeat run on `main` when the tree already passed.
- Run narrowed selections in one or two jobs.
