<!-- GSD Configuration — managed by gsd-core installer -->
# Instructions for GSD

- Use the gsd-core skill when the user asks for GSD or uses a `gsd-*` command.
- Treat `/gsd-...` or `gsd-...` as command invocations and load the matching file from `.github/skills/gsd-*`.
- When a command says to spawn a subagent, prefer a matching custom agent from `.github/agents`.
- Do not apply GSD workflows unless the user explicitly asks for them.
- After completing any `gsd-*` command (or any deliverable it triggers: feature, bug fix, tests, docs, etc.), ALWAYS: (1) offer the user the next step by prompting via `ask_user`; repeat this feedback loop until the user explicitly indicates they are done.
<!-- /GSD Configuration -->

# Azure Tooling Guidelines

## Use Azure MCP through the configured CLI
- Use `/Users/jasonmba/.nvm/versions/node/v22.23.2/bin/azmcp` via the `bash` tool to make Azure MCP tool calls.
- Prefer Azure MCP for Azure best-practice guidance, documentation lookup, resource inspection, diagnostics, and other supported read-only operations.
- Discover the CLI's supported commands and arguments with its built-in help before invoking an unfamiliar operation; do not invent command names or flags.
- Use standard Azure CLI (`az`) via `bash` when Azure MCP does not support the required operation or when deterministic deployment scripting is required.
- Do not perform mutating Azure operations unless the user explicitly requests the mutation.

## Delegated Microsoft API scopes
- Do not use the first-party Azure CLI client (`04b07795-8ddb-461a-bbee-02f9e1bf7b46`) to request new delegated scopes for Microsoft-owned resources such as Power BI (`00000009-0000-0000-c000-000000000000`). Microsoft must preauthorize that client; requesting an unapproved scope can fail with `AADSTS65002` and repeating the consent flow will not fix it.
- Use Azure CLI only for scopes already granted to its client. Before requesting any additional delegated scope, verify that the chosen client is preauthorized for that resource and scope. If it is not, stop and report the consent/preauthorization blocker; do not retry with another Azure CLI token flag or prompt the user to consent through that client.
- For Fabric tenant settings, use an already-authorized Fabric administrator session or a tenant-owned application with the documented Fabric delegated permission and required administrator consent. Do not treat a general Azure CLI token or an Azure subscription role as proof of Fabric tenant authorization.
