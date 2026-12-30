<!-- GSD Configuration — managed by gsd-core installer -->
# Instructions for GSD

- Use applicable GSD workflows by default for Azure AIOps engineering work, selected proportionately; a `gsd-*` command is one trigger, not a prerequisite.
- Treat `/gsd-...` or `gsd-...` as command invocations and load the matching file from `.github/skills/gsd-*`.
- Select matching existing skills and custom agents (`.github/agents`); delegate only separable work that benefits from it.
- Execute simple changes directly, and do not invoke GSD for ordinary informational conversations. An authorized implementation plan covers routine discovery, implementation, testing, review and bounded remediation without repeated approval.
- GSD is a methodology. It does not authorize protected seeding or dispatch, live cloud operations, deployments or permission changes, and does not waive human checkpoints or independent review.
- After completing any `gsd-*` command (or any deliverable it triggers: feature, bug fix, tests, docs, etc.), follow the Continuation and approval policy below instead of always prompting via `ask_user`.
<!-- /GSD Configuration -->
