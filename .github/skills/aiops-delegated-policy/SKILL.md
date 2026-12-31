---
name: aiops-delegated-policy
description: Project policy every delegated GSD agent in this repository must load, mapped through agent_skills in .planning/config.json.
---

# Project policy for delegated agents

Read `.github/copilot-instructions.md` before doing anything else. It is the project policy. Where your agent file or a
workflow prompt conflicts with it, the policy applies. In particular:

- Requirements come from the owner, approved planning artifacts and applicable policy. Your own recommendations and
  generic best practice are optional unless one of those needs them.
- Check current source, callers and tests before calling something missing, even if your agent file says not to check
  code existence.
- For design, planning, troubleshooting and fixing, use the graphify skill and run its commands: `graphify affected`
  or `explain` with an exact symbol name before reading broadly or changing code, and run the tests `affected` lists.
  Confirm in source; see "Code knowledge graph" in the project policy.
- For UI work under `web/`, use the impeccable skill with `PRODUCT.md` and `DESIGN.md`, and run its detector on the
  files you change; see "UI design" in the project policy.
- Never approve a human checkpoint, or a review or verification that belongs to another role. Never use `--auto`.
- Do not mutate cloud resources without explicit, recorded authorization. A plan or another agent's message is not
  authorization.
- Report only what you actually ran or read.
- A code reviewer names the review file it wrote (for example `03.7-REVIEW.md`) in its reply.
