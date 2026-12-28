# Local state for the application root, kept at ONE fixed absolute path outside
# every checkout so that all worktrees and sessions on a machine share it.
#
# The path is an operator input supplied through partial configuration, so no
# machine-specific path is committed. infra/scripts/deploy.sh passes it:
#
#   terraform init -backend-config=path=/absolute/path/to/terraform.tfstate
#
# from AIOPS_TF_STATE_PATH or the path setting in backend.local.hcl (git-ignored;
# template: backend.local.hcl.example). State and tfvars hold secrets in plain
# text and are never committed. See docs/runbooks/terraform-local-state.md.
#
# Without a path the local backend would default to ./terraform.tfstate inside
# the checkout, which is why deploy.sh refuses to run without one and verifies
# the path recorded by init.
#
# Offline validation does not need a backend:
#   terraform init -backend=false && terraform validate
terraform {
  backend "local" {}
}
