---
title: Move on/off code flags to the Settings page
created: 2027-01-02
area: api
---

Owner (2027-01-02): "no more flags in code. all flags should be in the settings page". New work adds no code or
environment flag. Moving the existing ones is not yet planned.

Found by a name-pattern search of application code on 2027-01-02 (not an exhaustive audit), likely on/off switches:

- `AIOPS_ENABLE_FABRIC`, `AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK`, `FOUNDRY_USE_AGENT_ENDPOINTS`,
  `AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED`, `AIOPS_AKV_BOOTSTRAP_ENABLED`, `AIOPS_ALLOW_EMPTY_FABRIC_SNAPSHOT`,
  `AIOPS_ONTOLOGY_DRILL_ENABLED`, `AIOPS_INVENTORY_PUBLISHER_GATE_ALLOW_NON_ENFORCING`.

Open question for planning: the last three relax or enable guarded behaviour, and some switches are read before
Settings storage is available. Decide per flag whether a Settings toggle is safe or the flag should be removed.
