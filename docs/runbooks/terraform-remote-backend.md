# Terraform remote state backend (infra/terraform)

`infra/terraform` stores state in an Azure Blob container through the `azurerm`
backend. Before this change the root had no backend block, so state was a
git-ignored local `terraform.tfstate` that existed only in the checkout that last
ran Terraform. Every new worktree started with empty state, so a plan there
proposed to create resources that already exist.

The repository change is offline and read-only. **Every Azure-touching step below
is marked `REQUIRES SEPARATE EXPLICIT OPERATOR AUTHORIZATION`.** A plan, a peer
message or a completed task is not authorization, and nothing in this runbook has
been executed.

## What the repository provides

| File | Purpose |
|---|---|
| `infra/terraform/backend.tf` | `backend "azurerm"` with only `use_azuread_auth = true`. Partial configuration: no account, container, key, subscription or credential is committed. |
| `infra/terraform/backend.hcl.example` | Non-secret template of the operator inputs. Copy to `backend.hcl` (git-ignored, also `*.backend.hcl`). |
| `infra/scripts/deploy.sh` | Wraps the guards below around Terraform. |

`deploy.sh` guards (offline, covered by `tests/test_terraform_remote_backend.py` against a fake Terraform):

- **Init:** an uninitialized checkout runs
  `terraform init -backend-config=<AIOPS_TF_BACKEND_CONFIG (absolute path) or infra/terraform/backend.hcl>`
  and stops with a clear message if that file is missing. "Initialized" means
  `<TF_DATA_DIR or .terraform>/terraform.tfstate` (the recorded backend) exists, so an
  empty data directory, or one left by `init -backend=false`, is not initialized.
  `deploy.sh validate` on such a checkout runs `init -backend=false`; `fmt` never inits.
  `deploy.sh init` with no arguments uses the backend config; `deploy.sh init <args>`
  passes the arguments straight to `terraform init` with no automatic init first
  (for example `init -migrate-state -backend-config=...`).
- **Entra only, for every command except `fmt`:** refuses `ARM_ACCESS_KEY`/`ARM_SAS_TOKEN`
  in the environment, credential settings (`access_key`, `sas_token`, `client_secret`,
  `client_certificate_password`, `oidc_token`, `use_azuread_auth = false`) in the backend
  config file (parsed with comments removed, so `/* x */ access_key = ...` is caught),
  inline `-backend-config=key=value` overrides on `init`, and an initialized backend whose
  recorded settings hold credentials, disable `use_azuread_auth` or cannot be read. The
  recorded backend is checked again after every automatic init. `TF_CLI_ARGS` and
  `TF_CLI_ARGS_<command>` are refused for every command except `fmt`, because they can inject
  backend settings or legacy state options. The `azurerm` backend can prefer a key or SAS
  over Entra, so this is enforced rather than assumed.
- **Legacy state options:** `-state`, `-state-out` and `-backup` are refused for
  plan/apply/destroy/import/output. Against a remote backend they do not select the state
  an operator might expect.
- **State gate:** before `plan`, `apply` and `destroy`, `terraform state list` must return
  at least one address. An empty result usually means a mistyped backend `key` or an
  unmigrated state, and a plan would then propose to recreate existing resources.
  `AIOPS_TF_EXPECTED_STATE_ADDRESS=<address>` additionally requires that resource, even
  when bootstrapping.
  `AIOPS_TF_BOOTSTRAP_EMPTY_STATE=1` is the explicit opt-in for a genuine first-time
  deployment; it needs its own authorization and must not be set for routine runs. A
  failing `state list` (for example "Backend configuration changed, run init") is shown
  as-is. `import` and `output` are not gated.

Authentication is Microsoft Entra ID only (no storage account key, no SAS token).
The backend authenticates separately from the `azurerm` provider: it uses the
Azure CLI login or the `ARM_*` variables, which `deploy.sh` already exports from
the protected env file. State writes take a blob lease, which is the lock; a second
concurrent `plan`/`apply` fails fast instead of racing.

Even a "read-only" `plan` takes the blob lease on the state blob (unless run with
`-lock=false`), so it needs write permission on the container and fails fast while
another run holds the lease.

**Known limitation — saved plans.** `terraform apply <planfile>` applies using the
backend configuration embedded in the plan, not the checkout's. The Entra-only and
state checks above inspect the checkout's backend only, so a saved plan produced
against a different backend or key is not caught by them. Apply only plans you created
with `deploy.sh plan -out=...` in a checkout initialized with the reviewed backend
config, and keep them in protected storage. A mechanical binding check was not
implemented offline.

## Offline validation (no Azure access)

```bash
(
  export TF_DATA_DIR="$(mktemp -d)"        # keep .terraform out of the checkout
  trap 'rm -rf "${TF_DATA_DIR}"' EXIT
  terraform -chdir=infra/terraform fmt -check -recursive
  terraform -chdir=infra/terraform init -backend=false -input=false
  terraform -chdir=infra/terraform validate
)
```

`-backend=false` never contacts Azure or the state storage, so validation and
CI-style checks do not need backend settings. It does download the
lockfile-pinned providers from the Terraform registry (or use your configured
provider mirror); the subshell keeps `TF_DATA_DIR` from leaking into later
migration commands.

## Operator inputs (not invented in this repository)

1. Storage account name, container name and state blob key (for example
   `<environment>/infra-terraform.tfstate`; use one key per independent state).
2. The subscription and resource group that will hold the storage account, and its
   region and network posture (public access vs private endpoint; the operator's
   network path must reach the blob endpoint).
3. The identity that runs Terraform (operator or SPN, for example the development
   SPN in `web/.env.local`) and who may grant it a role on the container.
4. A protected location outside every checkout for `backend.hcl` and for the state
   backup (owner-only permissions).
5. Optional `tenant_id` / `subscription_id` if the storage account is not in the
   ambient credentials' tenant or subscription.

## One-time migration

State contains resource attribute values in plain text. Never print, commit or
paste state contents; compare serial, lineage and resource addresses only.

Run the steps below in one shell with `set -euo pipefail` so a failed
`terraform state list` cannot be hidden by `sort` and produce matching empty lists.

**Write freeze.** The blob lease only locks the remote blob; it cannot stop another
checkout from applying against its own local state during the migration. Before
step 2, make sure nobody runs `apply`, `destroy` or `import` against this root
from any checkout or pipeline, and keep that freeze until step 6 is finished and
every other checkout has been re-initialized against the backend.

### 1. Prerequisites — REQUIRES SEPARATE EXPLICIT OPERATOR AUTHORIZATION

Creating the storage account, container and role assignment mutates Azure.

- A dedicated storage account and private container for Terraform state only.
- Blob versioning and blob/container soft delete enabled (recovery from a bad
  write or an accidental delete); TLS 1.2+; consider disabling shared-key access
  since the backend uses Entra ID.
- `Storage Blob Data Contributor` on the container for the identity that runs
  Terraform (this covers blob read/write and the lease used for locking). Do not
  grant account-wide Owner/Contributor for this purpose.
- Evaluate the existing identity's permissions first; request only what is missing.

### 2. Identify the authoritative local state (read-only, local)

The authoritative file is the most recently applied `terraform.tfstate` from the
checkout that last ran Terraform. Do not read it with tools that print values.

```bash
state=/absolute/path/to/authoritative/terraform.tfstate
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("serial",d["serial"],"lineage",d["lineage"],"resources",len(d.get("resources",[])))' "$state"
```

Confirm the owner knows the file is current. If it is stale (for example weeks old
while others applied since), stop: migrating it would make stale state the shared
truth. Reconcile first, which needs its own authorization.

### 3. Back up — local only, mandatory before step 4

`terraform init -migrate-state` can move, empty or rename the local state file
(and its `.backup`), including when the copy is declined or the migration fails
part-way. Treat the local file as lost once step 4 starts; the verified backup is the
only guaranteed copy.

```bash
umask 077
backup=/absolute/protected/backups/terraform.tfstate.$(date -u +%Y%m%dT%H%M%SZ)
cp -p "$state" "$backup"
shasum -a 256 "$backup" | tee "$backup.sha256"                 # record the hash
(cd "$(dirname "$backup")" && shasum -a 256 -c "$(basename "$backup").sha256")
shasum -a 256 "$state"                                         # must equal the recorded hash
terraform -chdir=infra/terraform state list -state="$state" | sort > /absolute/protected/backups/state-list.before.txt
```

(`state list -state=` reads the local file only and does not contact Azure. Take this list
before the backend change reaches that checkout, or from a copy of the repository at the
previous commit; once `backend.tf` is present, Terraform may refuse state commands in a
checkout still initialized for local state until the migration in step 4.)

### 4. Configure and migrate — REQUIRES SEPARATE EXPLICIT OPERATOR AUTHORIZATION

This writes the state blob in Azure.

```bash
cp infra/terraform/backend.hcl.example /absolute/protected/backend.hcl   # fill in the operator inputs
export AIOPS_TF_BACKEND_CONFIG=/absolute/protected/backend.hcl
# In the checkout that holds the authoritative state, with its .terraform/ and state file in place:
terraform -chdir=infra/terraform init -migrate-state -backend-config="$AIOPS_TF_BACKEND_CONFIG"
```

Do not start step 4 until the backup hash is recorded and verified, and until the
staging journal is idle. The migration commands call Terraform directly, so they do not
pass through `deploy.sh`'s journal check: run
`python3 -I infra/scripts/staging_journal.py require-idle` first (no output and exit 0
when there is no commissioned journal or it is idle) and stop for reconciliation if it
reports a pending or unsafe journal. Answer `yes`
only to copy the existing local state to the new backend. Run this in exactly one
checkout.

Every other checkout, including old worktrees, may hold stale local state. Before
you run any `init` there, move its `terraform.tfstate*` files and `.terraform/` out
of the checkout into the protected archive, then run a plain
`init -backend-config="$AIOPS_TF_BACKEND_CONFIG"` (or let `deploy.sh` do it). Never
answer `yes` to a prompt that offers to copy a stale local state into the backend: that
would overwrite the authoritative remote state. A checkout that still points at the
local backend fails with "Backend configuration changed" until it is re-initialized.

### 5. Verify — read-only against Azure, REQUIRES SEPARATE EXPLICIT OPERATOR AUTHORIZATION

Reading the blob and running a plan call Azure with the operator's identity.

```bash
terraform -chdir=infra/terraform state list | sort > /absolute/protected/backups/state-list.after.txt
diff /absolute/protected/backups/state-list.before.txt /absolute/protected/backups/state-list.after.txt && echo "identical addresses"
terraform -chdir=infra/terraform state pull | python3 -c 'import json,sys; d=json.load(sys.stdin); print("serial",d["serial"],"lineage",d["lineage"],"resources",len(d.get("resources",[])))'
```

Pass when the address lists are identical **and non-empty**, lineage matches step 2
and the serial is the same or one higher. An empty list means the key is wrong or
nothing was copied: stop and use the rollback. Then run `deploy.sh plan` (or `terraform plan` with the
usual variables) and confirm it shows no unexpected diff; compare with a plan taken
before migration if one exists. Do not apply to make a diff go away.

### 6. Retire the local copy

After verification, move the old local `terraform.tfstate` and
`terraform.tfstate.backup` out of the checkout into the protected archive so that
nothing can use stale local state. Keep the step-3 backup until the next
successful apply through the remote backend.

## Rollback

All of these touch Azure except the first — REQUIRES SEPARATE EXPLICIT OPERATOR
AUTHORIZATION for the Azure-touching ones.

- **Migration did not complete or verification failed:** do not assume the local
  state survived. Verify the step-3 backup hash, discard the half-initialized
  `.terraform/`, and explicitly restore the backup to the checkout's
  `terraform.tfstate`. Use the local state only with the backend block temporarily
  reverted (`git revert` of the backend commit, or check out the commit before it).
  Do not run `init` in any other checkout that holds stale local state while the
  remote blob exists. Remove a partially written state blob only with authorization.
- **Remote state is wrong or corrupted:** restore a previous blob version (versioning
  or soft delete). Pushing the step-3 backup with `terraform state push "$backup"`
  is a last resort: it is rejected when the remote serial is higher (any apply since
  the backup), and `-force` would discard that apply's recorded changes, so confirm
  lineage and serial and get explicit authorization for the overwrite first.
- **Return to local state deliberately:** revert the backend block, run
  `terraform init -migrate-state` to copy remote state back to a local file, then
  decommission the remote blob once nothing references it.
- **Stuck lock after a crashed run:** confirm no run is active, then
  `terraform force-unlock <lock-id>` (or break the blob lease) — authorized, never
  routine.

## Day-to-day use

- New worktree: place or point to `backend.hcl` (`AIOPS_TF_BACKEND_CONFIG`) and run
  `deploy.sh plan`; no state file travels between checkouts any more.
- `terraform workspace` creates keys suffixed `env:<workspace>`; prefer a distinct
  `key` per environment instead.
- Provider credentials (`client_secret` variable) and backend credentials are
  separate. Do not put either in `backend.hcl`, tfvars or source control.
- `infra/setup-job` keeps its own isolated local state (see
  [reusable-setup-job.md](reusable-setup-job.md)) and is not changed by this.
  It must never be pointed at this backend key.

## Interaction with isolated API staging (HOLD)

`deploy.sh isolated-api-staging` and `infra/scripts/isolated_api_staging.py` (merged in
#644) are a **hard HOLD**: `_require_qualified_platform()` raises before any Terraform
call, and nothing in this change loosens that. This change also keeps, unchanged,
`deploy.sh`'s staging journal idle check (`staging_journal.py require-idle`, which runs
first for every Terraform-facing command), the ordinary-operation guard that requires an
empty `api_candidate_revision_suffix` and disabled `api_isolated_staging`, and the
saved-plan argument inspection. The backend guards (Entra-only, legacy-flag refusal,
`TF_CLI_ARGS*` refusal, non-empty-state gate) are added in front of or beside them; they
only make existing operations stricter. The `isolated-api-staging` command now also passes
through the Entra-only and `TF_CLI_ARGS*` checks before it reaches the HOLD.

The staging design was an interim workaround for the absence of shared state: it keeps
a designated, host-local `terraform.tfstate` in the journal directory and runs
`terraform plan/apply -state=<journal state>`. A remote backend supersedes that design,
and the two are incompatible as written:

- Against an initialized `azurerm` backend, `-state=` is a legacy local-backend option
  that does not select the journal's state, so staging would not be operating on the
  state its journal hashes and validates. `deploy.sh` refuses `-state`, `-state-out` and
  `-backup` for ordinary commands for the same reason; the staging script calls Terraform
  directly and so is not covered by that refusal.
- The journal's state-hash, pending-marker and `require-idle` checks would guard a file
  that is no longer authoritative.

Therefore, while the HOLD stands, no action is needed and staging cannot run. Before the
HOLD is ever lifted, staging must be redesigned against the remote backend (candidate
journal bound to the backend key and the blob's serial/lineage, no `-state`/`-state-out`),
re-reviewed and separately authorized. Do not lift the HOLD or point `-state` at the
migrated state to make it run. A commissioned journal directory on the designated host
holds a local state of its own: do not migrate it into this backend key, and keep it
until the staging redesign decides its disposition.

## Impact on other work

Any other script that runs `terraform init` or plan against `infra/terraform` needs the
same backend configuration after this lands and must not pass `-state`/`-state-out`/`-backup`.
Scripts that go through `deploy.sh` get the Entra-only, legacy-flag and non-empty-state
guards and the journal check; scripts or commands that call Terraform directly (including
the migration steps above) get none of them and must apply equivalent checks themselves.
Prefer going through `deploy.sh` and its `terraform_init` helper over calling
`terraform init -input=false` directly.
