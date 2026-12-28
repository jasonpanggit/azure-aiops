# Terraform local state (infra/terraform)

`infra/terraform` keeps its state in **one local file at a fixed absolute path outside
every checkout** (for example `~/.aiops/terraform/dev/terraform.tfstate`). Every
worktree and session on the machine points at that same file, so a new worktree no
longer starts with empty state and proposes to recreate resources that already
exist. Everything else (code, scripts, this runbook) lives in git.

> **State and tfvars are never committed.** State holds resource attribute values,
> including secrets, in plain text; tfvars can hold overrides and credentials. The
> repository's policy is never to commit secrets. `.gitignore` excludes
> `infra/terraform/*.tfstate*`, `*.tfstate`, `*.tfstate.*`, `infra/terraform/*.tfvars`,
> `infra/terraform/*.tfvars.json`, `infra/terraform/backend.local.hcl` and
> `infra/terraform/*.local.hcl`, and `tests/test_terraform_local_state.py` asserts that.
> Do not force-add them, do not paste their contents into issues, chat or logs, and
> keep backups out of the repository too.

This runbook replaces the Azure Blob remote backend proposed in #645, which the
operator decided against ("stick to local and git"). Nothing here touches Azure, and
nothing in this runbook has been executed against real state.

## What the repository provides

| File | Purpose |
|---|---|
| `infra/terraform/backend.tf` | `backend "local" {}`: partial configuration, no path committed. |
| `infra/terraform/backend.local.hcl.example` | Optional template: a single `path = "..."` setting. Copy to `backend.local.hcl` (git-ignored). |
| `infra/scripts/deploy.sh` | Resolves the state path, runs the guards below, backs up before writes. |

## Setup (per machine, once)

```bash
install -d -m 700 "$HOME/.aiops/terraform/dev"            # owner-only state directory
export AIOPS_TF_STATE_PATH="$HOME/.aiops/terraform/dev/terraform.tfstate"
```

Put the export in your shell profile, or instead copy
`infra/terraform/backend.local.hcl.example` to `infra/terraform/backend.local.hcl` in
each checkout (or keep one file outside the checkouts and point
`AIOPS_TF_BACKEND_CONFIG` at its absolute path). Set only one of the two. Use one
directory per independent environment; do not use Terraform workspaces (see guards).

Then `infra/scripts/deploy.sh init` (or any `plan`) initializes the checkout with
`terraform init -backend-config=path=<state path>`.

## One-time copy of the existing state — OPERATOR STEP

Until this is done, `deploy.sh plan`/`apply`/`destroy` stop with "Terraform state ...
is empty". The state that exists today is a git-ignored `terraform.tfstate` in the
checkout that last ran Terraform (about 12 days old when this was written). **This
step is performed by the operator; the repository change does not do it.** Do not read
the file with tools that print values; compare hashes, serial and lineage only.

Nobody may run `apply`, `destroy` or `import` against this root from any checkout
between step 1 and the verification in step 3. Run it as one script (`bash -euo pipefail`
semantics, as the subshell below) so any failed check aborts before the old state is archived.

```bash
(
set -euo pipefail
umask 077
src=/absolute/path/to/old-checkout/infra/terraform/terraform.tfstate
dest_dir="$HOME/.aiops/terraform/dev"
dest="$dest_dir/terraform.tfstate"

# 1. Record the source hash, serial and lineage.
src_hash="$(shasum -a 256 "$src" | cut -d' ' -f1)"
echo "source sha256: $src_hash"
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("serial",d["serial"],"lineage",d["lineage"],"resources",len(d.get("resources",[])))' "$src"

# 2. Copy (not move) without ever overwriting an existing fixed state.
test ! -e "$dest"
cp -p -n "$src" "$dest" && chmod 600 "$dest"

# 3. Verify programmatically; any mismatch aborts here, before anything is archived.
[ "$(shasum -a 256 "$dest" | cut -d' ' -f1)" = "$src_hash" ] || { echo "MISMATCH: destination differs from source" >&2; exit 1; }
[ "$(shasum -a 256 "$src"  | cut -d' ' -f1)" = "$src_hash" ] || { echo "MISMATCH: source changed during the copy" >&2; exit 1; }
echo "verified: destination hash equals source hash"

# 4. Archive the old checkout's state files (no overwrite) so no stale second copy remains.
install -d -m 700 "$dest_dir/archive"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
install -d -m 700 "$dest_dir/archive/$stamp"
for f in "$(dirname "$src")"/terraform.tfstate*; do mv -n "$f" "$dest_dir/archive/$stamp/"; done
)
```

Step 4 matters: `deploy.sh` refuses to run while `infra/terraform/terraform.tfstate*`
exists in a checkout, because the implicit local backend would otherwise prefer that
stale file. Keep the archive until the next apply through the fixed path has succeeded.

An old checkout that still has a `.terraform/` from before this change is re-initialized
with `infra/scripts/deploy.sh init -reconfigure`.

### First plan: reconcile the ~12-day-old state

The copied state is old, and anything changed out of band since then (portal edits,
other automation, deployments from other checkouts) is not in it. Before any apply:

1. `AIOPS_TF_EXPECTED_STATE_ADDRESS=<a resource you know is deployed> infra/scripts/deploy.sh plan`
   (a read-only plan; it still takes the local state lock).
2. Read the whole plan. Expected: no or small, explainable differences. A plan that
   wants to create most of the stack means the wrong file was copied or the path is
   wrong; stop.
3. For drift, decide per resource: update the configuration, `deploy.sh import`
   the missing resource, or accept the change. Do not apply to make a diff go away.
4. Apply only after the plan is understood. The apply is backed up first (below).

## What `deploy.sh` enforces

Covered offline by `tests/test_terraform_local_state.py` against a fake Terraform.

- **One fixed, safe path.** The state path (from `AIOPS_TF_STATE_PATH`, or the single
  `path` setting of `AIOPS_TF_BACKEND_CONFIG` / `infra/terraform/backend.local.hcl`) must be
  absolute, free of `..`, and not inside this checkout, any other worktree of this
  repository or any directory that has a `.git` ancestor (symlinks are resolved first).
  Its directory must exist, be yours and have no
  group/other access (0700); an existing state file must be a regular file, not a symlink,
  yours, 0600. Terraform runs with `umask 077` so files it creates are owner-only.
  A config file may contain only that one `path` setting.
- **Initialized for that path.** Initialized means `<TF_DATA_DIR or .terraform>/terraform.tfstate`
  records the local backend at exactly this path (not another path, not another backend
  type, no `workspace_dir`); otherwise `deploy.sh` stops and asks for
  `deploy.sh init -reconfigure`. `deploy.sh init` always passes the path itself and refuses
  `-backend-config` and a
  repeated `-backend` flag. `init -backend=false`, `validate` and `fmt` need no state path.
- **Non-empty state gate** before `plan`, `apply` and `destroy`: `terraform state list`
  must return at least one address (an absent file counts as empty).
  `AIOPS_TF_EXPECTED_STATE_ADDRESS=<address>` additionally requires that resource.
  `AIOPS_TF_BOOTSTRAP_EMPTY_STATE=1` is the explicit opt-in for a genuine first-time
  deployment; do not set it for routine runs. `import` and `output` are not gated.
- **No overrides.** `-state`, `-state-out` and `-backup` are refused for
  plan/apply/destroy/import/output; `-lock=false` is refused for apply/destroy/import;
  `TF_CLI_ARGS*` is refused; a non-default workspace (`TF_WORKSPACE` or
  `.terraform/environment`) is refused because it moves state under the checkout.
- **Backup before every write, under a wrapper lock.** Before `apply`, `destroy` and `import`,
  `deploy.sh` takes an advisory lock (`.deploy.lock` in the state directory, held for the rest
  of the run) so two `deploy.sh` writers cannot interleave, then writes a copy of the
  state to `backups/` next to the state file, named
  `terraform.tfstate.<UTC timestamp>.<sha256 of the content>`, mode 0600 in a 0700
  directory, re-read and hash-checked; if that fails, the command stops before
  Terraform. The newest `AIOPS_TF_BACKUP_KEEP` (default 20) are kept, and the backup just
  taken is never pruned. A staged API release runs several Terraform applies inside one
  `deploy.sh apply`; only the state before the first is backed up.

**Known limitation: saved plans.** `terraform apply <planfile>` uses the backend recorded
inside the plan, not the checkout's. The path checks above cover the checkout's backend
only, so a saved plan created against a different state path is not caught, and the backup
is of the configured state, not necessarily the plan's. Apply only plans created by
`deploy.sh plan -out=...` in a checkout initialized for the fixed path, and keep them in
protected storage (plans embed prior state). A mechanical binding check is not implemented.

## Backup and restore

Backups are only as safe as the machine: they sit next to the state. Copy the state
directory to encrypted storage on a schedule you trust if the machine is not.

Restore, with nobody running Terraform against this root:

```bash
set -euo pipefail
cd "$HOME/.aiops/terraform/dev"
ls -1 backups                                       # pick one: terraform.tfstate.<ts>.<sha256>
b=backups/terraform.tfstate.<timestamp>.<sha256>
printf '%s  %s\n' "<sha256 from the file name>" "$b" | shasum -a 256 -c     # must say OK
install -d -m 700 archive
cp -p terraform.tfstate "archive/terraform.tfstate.before-restore.$(date -u +%Y%m%dT%H%M%SZ)"
install -m 600 "$b" terraform.tfstate
python3 -c 'import json; d=json.load(open("terraform.tfstate")); print("serial",d["serial"],"lineage",d["lineage"],"resources",len(d.get("resources",[])))'
```

Then run `deploy.sh plan` and compare with reality before applying. Terraform also keeps
the previous state as `terraform.tfstate.backup` next to the file (overwritten on each
write). A restored state does not know about resources created after the backup was
taken: reconcile with `import` rather than recreating them.

## Locking, and what is lost compared with a remote backend

Terraform's local backend locks the state file with an operating-system file lock while a
command writes, so a second `plan`/`apply` on the **same machine** fails fast instead of
racing. That is the only locking, and it is advisory:

- **No cross-machine lock.** Two machines (or a CI runner) with their own copy of the
  state can both apply and silently diverge. Use this setup from one machine, or hand
  the state over deliberately (stop, copy with hash verification, archive the old one).
- **No protection from tools that bypass the lock** (`-lock=false`, editing the file,
  tools that do not take the lock). `deploy.sh` refuses `-lock=false` for writers but
  cannot stop direct `terraform` calls.
- **No automatic versioning or soft delete.** History is only the `backups/` that
  `deploy.sh` takes and Terraform's single `.backup`; a direct `terraform apply` takes
  none. Deleting the directory loses the state.
- **No access control or encryption at rest** beyond file permissions and the disk.
  The state holds secrets in plain text.
- **No shared visibility.** Other people and pipelines cannot read the state.

## Offline validation (no state, no Azure access)

```bash
(
  export TF_DATA_DIR="$(mktemp -d)"        # keep .terraform out of the checkout
  trap 'rm -rf "${TF_DATA_DIR}"' EXIT
  terraform -chdir=infra/terraform fmt -check -recursive
  terraform -chdir=infra/terraform init -backend=false -input=false
  terraform -chdir=infra/terraform validate
)
```

`-backend=false` never touches state. It does download the lockfile-pinned providers
from the Terraform registry (or use your configured provider mirror).

## Interaction with isolated API staging (HOLD)

`deploy.sh isolated-api-staging` and `infra/scripts/isolated_api_staging.py` are a
**hard HOLD** (`_require_qualified_platform()` raises before any Terraform call). This
change does not lift it and keeps `deploy.sh`'s staging journal idle check
(`staging_journal.py require-idle`, first for every Terraform-facing command), the
ordinary-operation guard that requires an empty `api_candidate_revision_suffix` and
disabled `api_isolated_staging`, and the saved-plan argument inspection. The state-path
guards are added beside them and only make ordinary operations stricter; the
`isolated-api-staging` command does not use them.

Staging keeps a designated, host-local `terraform.tfstate` in its journal directory and
runs Terraform with `-state=<journal state>`. That is a **separate file** from the fixed
state path in this runbook, and neither replaces the other:

- The fixed state path is authoritative for ordinary operations through `deploy.sh`.
- The journal's state is staging's own isolated state; its hash, pending-marker and
  `require-idle` checks keep guarding that file. Do not copy it into the fixed path,
  do not copy the fixed state into the journal, and do not migrate or move a commissioned
  journal directory.
- `deploy.sh` refuses `-state` for ordinary commands because it would bypass the fixed
  state; the staging script calls Terraform directly and is not affected.

How staging's state should relate to the fixed state (for example binding the journal to
the fixed state's lineage and serial) is a question for the redesign that must precede
lifting the HOLD, with its own review and authorization. While the HOLD stands, no action
is needed.

## Other tooling

- `infra/setup-job` keeps its own isolated local state (see
  [reusable-setup-job.md](reusable-setup-job.md)) and is unchanged. Never point it at the
  fixed state path.
- Scripts that run `terraform` against `infra/terraform` directly (not through
  `deploy.sh`) get none of the guards above and must not use a relative or in-checkout
  state, `-state` overrides or `-lock=false`. Prefer `deploy.sh`.
