---
title: A throttled Cost Management query retires all cost data
created: 2027-01-02
source: .planning/phases/03.8-native-fabric-iq-adoption/03.8-45-SUMMARY.md
---

Publication `94153daf` (2027-01-02) retired 2,161 `CostActual` entities and 2,003 `incurs_cost` relationships in dev.
Azure Cost Management returned HTTP 429 on all retries. `_fetch_cost_actuals` in
`src/onboarding/ingestion_service.py` continues with no rows, and publication then treats the empty result as observed:
`silver_cost_actuals` is reported `succeeded` with 0 rows. Its docstring says publication must distinguish the two.

Predates plan 45. A second run the same day (`a94686d4`, owner-authorized) read cost and restored 2,179 entities and
2,013 links, so dev data is whole. The next throttled query will retire them again until this is fixed.
