<!-- GSD Configuration — managed by gsd-core installer -->
# Instructions for GSD

- Use the gsd-core skill when the user asks for GSD or uses a `gsd-*` command.
- Treat `/gsd-...` or `gsd-...` as command invocations and load the matching file from `.github/skills/gsd-*`.
- When a command says to spawn a subagent, prefer a matching custom agent from `.github/agents`.
- Do not apply GSD workflows unless the user explicitly asks for them.
- After completing any `gsd-*` command (or any deliverable it triggers: feature, bug fix, tests, docs, etc.), ALWAYS: (1) offer the user the next step by prompting via `ask_user`; repeat this feedback loop until the user explicitly indicates they are done.
<!-- /GSD Configuration -->

## Autonomous development loop

To develop autonomously (roadmap -> design -> implement -> review -> fix -> verify -> loop), use the
`aiops-autoloop` skill in `.github/skills/aiops-autoloop`. It creates GSD phases from a reviewed plan with
`scripts/gsd_autoloop.py seed`, then triggers `gsd-autonomous` for an explicit phase range, and loops on the
verification gaps. Never run `gsd-autonomous` without `--from/--to/--only`.
