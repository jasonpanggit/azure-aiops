# One-node AKS validation environment

This standalone addition is deliberately separate from the application's
Terraform state and Fabric publisher. It is a **dev/test, non-HA** cluster,
not a production AKS reference architecture.

## Configuration

| Setting | Value |
|---------|-------|
| Region | The setup-selected Log Analytics workspace region |
| Cluster / resource group | `aiops-dev-validation-aks` / `aiops-dev-aks-validation-rg` |
| AKS-managed node group | `aiops-dev-aks-validation-nodes-rg` |
| Node pool | One fixed `Standard_D2s_v5` system node, 2 vCPU / 8 GiB |
| OS | Azure Linux 3, 32-GiB managed OS disk |
| Control plane | Free tier; no financially backed API SLA |
| Network | Azure CNI Overlay/Cilium; no node public IPs |
| API access | Node-access-only authorized IP setting `0.0.0.0/32` |
| Authentication | Entra/Azure RBAC; static local accounts disabled |
| Monitoring | MSI-auth Container Insights, dedicated DCR/association, setup-selected workspace |

There is no autoscaling or user workload. Patch/node-image upgrades can
temporarily surge another node and interrupt single-node workloads. External
`kubectl` access is intentionally not opened to all IPs; use authorized ARM
Run Command, or separately approve a tightly scoped operator access change.
The template creates no user/admin role assignments or registry grants.
AKS itself provisions standard control-plane identity permissions on its new
managed node resource group; those platform-managed permissions are distinct
from user-authored grants.

Official Azure retail Linux node pricing checked on 2026-10-18 was
USD 0.12/hour (~USD 87.60 per 730-hour month), **compute only**. Managed disk,
networking, log ingestion, and existing Defender billing are additional.
Stopping the cluster saves node compute, not every resource charge. No
automatic shutdown/deletion or budget ceiling is configured.

## Preview and deployment

The deployment uses `monitoring_workspace_binding` from the current Terraform
outputs and the same setup file used for the platform. It validates the
workspace resource ID and region from Terraform, checks that the tenant and
subscription match setup, and requires the Azure CLI to use the setup-selected
service principal. This command does not change the Azure CLI login.
The output is state-derived, not proof that the workspace is still live; it
is available after the corresponding infrastructure deployment.
If it is missing, review a fresh Terraform plan rather than copying an old
workspace ID or applying an unrelated saved plan.

```bash
.venv/bin/python infra/aks-validation/deploy.py what-if
```

Only after validation and inspecting the exact additive changes:

```bash
.venv/bin/python infra/aks-validation/deploy.py create
```

For a nondefault setup file, pass `--env-file PATH` or set `AIOPS_ENV_FILE`.
`main.parameters.json` intentionally contains no workspace ID; the deployment
helper supplies the verified workspace and region. Other cluster parameters
remain specific to this standalone dev/test environment.

The ContainerService resource provider must be registered. The first
preflight proved that the current execution identity could not write role
assignments. That denial did not prove that a grant was needed. Current
[Container Insights managed-identity guidance](https://learn.microsoft.com/azure/azure-monitor/containers/container-insights-authentication)
states that MSI authentication uses the cluster identity and removes the
legacy requirement for a Monitoring Metrics Publisher role on the cluster.
Do not infer an additional grant from a null `omsagent.identity`, or confuse
Prometheus remote-write role requirements with Container Insights logs.
**The template deliberately contains no role assignment.**

Do not assume an enabled addon or an associated DCR means telemetry has
successfully ingested. Diagnose actual agent/data-plane evidence before
requesting permissions. Do not activate broader roles, use another identity
to evade a denial, switch to workspace shared keys, or silently change
existing subscription Defender pricing/policies.

Kubernetes observation is a separate permission. A caller permitted to create
the Azure resource is not necessarily authorized to list Kubernetes nodes.
For this cluster, ARM Run Command executed but its inner node-list request was
Forbidden. An administrator may separately grant appropriately scoped AKS RBAC
Reader access if needed; this deployment does not grant it or enable static
admin credentials. Do not equate that command wrapper's success with a
successful inner `kubectl` command.

## Acceptance remains evidence-driven

Deployment `aiops-aks-validation-20261018` succeeded on 2026-10-18. Azure
platform metrics established the single node Ready. At 15:37Z, the exact
cluster-scoped destination-workspace check returned 108 fresh KubePodInventory
rows and 148 ContainerInventory rows. The platform's unchanged three fixed
query projections all succeeded; all 148 container rows had supported
immutable ImageID digests, while ContainerImageInventory was empty.
These are point-in-time receipts, not permanently current counts.
The managed `aks-managed-azure-monitor-logs` extension also read back
Succeeded. Initial zero rows were superseded by this live ingestion evidence;
no monitoring role grant or Kubernetes RBAC relaxation was needed.

Verify terminal ARM success, one Ready node, monitoring-agent readiness, the
exact DCR destination/association, and fresh rows scoped to this cluster in
the supported Container Insights tables. If rows are absent, report that
fact rather than treating addon configuration as telemetry success.
Authorized Azure platform `kube_node_status_condition` metrics can establish
node readiness independently of direct Kubernetes access; they do not prove
monitoring-agent readiness or successful Log Analytics ingestion.

This environment does not automatically clear the Exposure gates. They still
require supported exact Defender-image digest evidence joined to observed
running-container/application evidence, full source-attempt coverage, and the
independent release/generation-bound Fabric SQL benchmark. Do not deploy
deliberately vulnerable images or manufacture findings to satisfy a gate.

Creating this cluster does not authorize inventory replay, a publication,
pointer changes, protected app configuration changes, or scheduling changes.
No automatic cleanup runs. Any later stop/delete operation must be separately
requested and scoped to these named resources.
