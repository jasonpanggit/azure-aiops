---
name: aca-web-api-deploy
description: Prepare, build, deploy, verify, and roll back this repository's web and API Container Apps and manual, scheduled, or event-driven Container Apps Jobs, including targeted image-only updates.
---

# Deploy Azure Container Apps and Jobs

Use this skill when asked to deploy, update, validate, or roll back this
repository's web or API Container App or any Container Apps Job, including the
separately managed inventory publisher. Creating this skill is not
authorization to deploy. Follow applicable Azure preparation, validation, and
deployment skills for the actual deployment, and respect their approval
requirements. Choose their workflow for the actual target; do not introduce an
unrelated Bicep template or `azd` provisioning for an existing job.

## Establish the actual target and scope

1. Determine whether the request concerns the API, web, one or more Jobs, or
   infrastructure. Use the setup-selected tenant, subscription, resource
   group, and resource names; never copy identifiers from a previous rollout.
   Confirm the Azure CLI context and selected setup agree. Use `AIOPS_ENV_FILE`
   when the setup is not `web/.env.local`.
2. Read `infra/terraform/container_apps.tf`, `infra/terraform/variables.tf`,
   `infra/scripts/deploy.sh`, `infra/scripts/build-and-push.sh`, and the
   relevant runtime documentation. For Jobs also read
   `infra/terraform/ontology_discovery_job.tf` and the applicable runbook.
   Check the dirty worktree and current state without overwriting user files.
   Terraform state and documentation may differ from the live deployment;
   inspect both before choosing a path.
3. For each affected app, record the current image digest, active and healthy
   revisions, revision mode, ingress weights, rollback revision and registry
   access. Check workload-profile capacity if a new revision needs replicas.
   For a Job, use the separate Job workflow below, not app traffic commands.
   Do not print or save live environment values, tokens, cookies, or
   credentials. Never inspect, copy, persist, rotate, or resubmit the literal
   `AIOPS_GATEWAY_ASSERTION`. Do not assume a zero-traffic revision is safe to
   retire.
4. Choose the smallest deployment that meets the request. Do not introduce
   unrelated infrastructure changes, new approval gates, or a full rebuild
   merely to deploy one application. Ask for the specific missing decision or
   permission when necessary, and explain how to supply it.

Useful read-only checks, with values chosen from the selected setup:

```bash
az account show --query '{subscription:id,tenant:tenantId}' -o json
az containerapp revision list -g "$RESOURCE_GROUP" -n "$APP_NAME" -o table
az containerapp show -g "$RESOURCE_GROUP" -n "$APP_NAME" \
  --query '{mode:properties.configuration.activeRevisionsMode,traffic:properties.configuration.ingress.traffic}' -o json
```

Revision listings may contain more than traffic-bearing revisions; inspect
health and the current traffic configuration before taking action. Avoid
unfiltered app dumps, exported templates, and debug logs: they may expose
sensitive configuration.

## Build and identify the candidate

- The API and web image references support separate repository and digest
  inputs (`api_image_repository`, `api_image_digest`, `web_image_repository`,
  and `web_image_digest`). A digest overrides the shared `image_tag`. Verify
  the exact repository and immutable digest pushed to the target registry.
- `infra/scripts/build-and-push.sh` builds **four** images: `aiops-api`,
  `aiops-web`, `mcp-server`, and `azure-mcp`. Its normal path updates
  `infra/terraform/terraform.tfvars`; `--deploy` immediately runs an
  auto-approved apply. Do not use either side effect without reviewing its
  scope. ACR is the default build mode; local mode uses the working tree.
- ACR's default context is an archive of `HEAD`, so uncommitted changes are
  excluded. For selected uncommitted changes, follow the reviewed manifest
  procedure in `infra/scripts/README-local-builds.md`. It builds all four
  images with a fresh tag without changing tfvars and does not permit
  `--deploy`. A context hash is not an image attestation; verify image digests.
- The web image embeds its `NEXT_PUBLIC_ENTRA_*` settings at build time.
  Build with the target setup's public client, tenant, API scope, and Data
  Agent OBO scope; do not assume runtime environment changes rebuild the
  browser bundle. Never include secret material in a build context.
- For an API-only or web-only release, preserve the other app's currently
  deployed digest. An existing independently built image may be used if its
  source, platform, configuration, and registry digest are verified.
- A Job may use the API image with a different entry point and identity.
  Verify the candidate contains the exact Job entry point and its dependencies;
  do not replace the inventory publisher with a generic API image that lacks
  its publication safeguards.
- For a reviewed single-image overlay, use the same ACR Tasks build mechanism
  as `build-and-push.sh` without invoking its four-image or tfvars side
  effects. Stage a minimal context containing only the reviewed Dockerfile
  and required source files; pin the Dockerfile's base to the serving digest:

  ```bash
  (
    cd "$REVIEWED_CONTEXT"
    az acr build --registry "$ACR_NAME" --image "$REPOSITORY:$NEW_TAG" \
      --platform linux/amd64 --file Dockerfile .
  )
  ```

  Check that the tag is fresh first, and verify the resulting registry digest
  and candidate before rollout. ACR Tasks builds an image; it does not by
  itself update Container Apps. For a network-isolated ACR verification
  step, define a `none` network with `skipCreation: true` in task YAML and set
  the step's `network: none`; passing `--network none` via `--cmd` conflicts
  with the task's default network. This repository's normal infrastructure
  path is Terraform, not a user-supplied Bicep template.

## Validate and deploy apps

For Jobs, use the Job-specific workflow below instead of the app revision and
traffic commands in this section.

Use the existing Terraform path when its state and inputs accurately represent
the intended change. `deploy.sh` obtains setup bindings from the protected
setup file. Existing API plans require a current sensitive
`api_live_environment` snapshot; secret drift is intentionally ignored and
setup bindings are checked. The importer can write sensitive values to disk:
use it only where the applicable secret-handling policy permits, and never
display or share the snapshot. Do not weaken the existing preconditions.

Review the **complete**, candidate-specific plan, including changes to apps,
identities, registry, secrets, traffic, Fabric, and unrelated resources.
Use a private, new plan path, never overwrite another user's plan, and apply
the exact reviewed plan only if it remains current and the user authorized
the deployment:

```bash
./infra/scripts/deploy.sh plan -out="$PRIVATE_PLAN_PATH"
./infra/scripts/deploy.sh apply "$PRIVATE_PLAN_PATH"
```

Supply the reviewed image variables or private variable file as appropriate
to the `plan` invocation. Plans and state may contain sensitive values: keep
them private and do not post their contents. Note that `deploy.sh apply`
can also publish a governed Fabric remediation catalog and capture an APIM
snapshot; inspect these side effects and any deferral options before using it.
Successful Terraform apply alone does not establish that the intended revision
is healthy or serving traffic.

For an explicitly scoped image-only rollout, an Azure CLI update may be more
appropriate than applying unrelated Terraform drift. First complete the
applicable deployment preparation and candidate-specific validation. The
locally customized existing Container App recipes in `azure-prepare`,
`azure-validate`, and `azure-deploy` provide an isolated named plan and
checkpoint without replacing another rollout's files. Keep the same
deployment ID and verify the final plan hash; the hash does not prove that
the underlying checks ran. The Container Apps update command creates a new revision from the **latest**
revision in multiple-revision mode, which may not be the serving revision.
Inspect the base and traffic routing first; a `latest` traffic rule may move
traffic automatically. Do not claim a zero-traffic canary unless the live
traffic configuration actually guarantees it. ARM container arrays replace
omitted entries: never submit an image-only array as if it were a merge.
The installed Container Apps CLI extension must also be checked before using
`revision copy --from-revision` with an image override: extension `1.3.0b5`
copies the current app's container array into the update even when another
source revision is named. Image updates resubmit that array and its
environment entries; do not treat them as a secret-free preview or resubmit
secret-backed live values where that is prohibited.

Azure CLI `2.90.0`'s `containerapp secret set` retrieves existing secret
values and sends a full-app PUT, including container environment entries.
Do not use it to add a Key Vault reference to an app with a protected inline
gateway assertion. A vault URI alone does not establish a safe migration path.

Older binding-enabled Operations request stores reserve only owner-specific
receipt paths. Draining revisions alone does not prevent a recently admitted
key from being readmitted after a forward switch or rollback. For handovers
involving those writers, follow the admission quiescence and clock-skew
requirements in `docs/PRODUCTION_RUNTIME_ACTIVATION.md`; establish all ingress
paths and the last possible admission, and hold the switch if the required
pause cannot be safely authorized and enforced. Do not treat this pause as
historical receipt migration.

Some older API revisions discard request keys and do not support request
admission or receipt recovery. Verify those capabilities in each reachable
writer and rollback revision; zero traffic does not prevent revision-specific
ingress. An admission pause alone cannot make an incompatible writer enforce
keys, so block its ingress before relying on request-key recovery.

`azd` 1.34.0's image-based `AddRevision` also reloads the full app, syncs its
existing secrets, and sends 100% of traffic to the new revision in
multiple-revision mode. Check the installed version's implementation before
assuming an image-based `azd` deployment is secret-free or preserves traffic.
The [1.34.0 implementation](https://github.com/Azure/azure-dev/blob/127491451b9940e3ca7e5faf03f107b4f9442eac/cli/azd/pkg/containerapps/container_app.go)
shows the update and secret-sync behavior.

After confirming the intended container and a safe rollout and rollback path:

```bash
az containerapp update -g "$RESOURCE_GROUP" -n "$APP_NAME" \
  --container-name "$CONTAINER_NAME" --image "$REGISTRY_IMAGE_DIGEST" \
  --output none
```

This command changes Azure. Do not execute it, change traffic, retire a
revision, or change identity or registry configuration without authorization
for the action. If capacity prevents staging, diagnose the actual constraint,
identify genuinely unused capacity and free it when authorized, while
preserving the serving and rollback revisions. If the required action is not
authorized, request approval for the specific change rather than stopping at
"no free slots". Do not repeat an ambiguous prior Operations request as a
deployment test.

## Deploy Container Apps Jobs

Use this workflow for manual, scheduled, and event-driven Jobs. A Job update
changes its execution template; it is not an app traffic cutover. Identify the
exact Job and container, trigger, next possible execution, image, command,
resources, identities, registry configuration, and workload-specific side
effects before choosing an update. Do not start a Job merely to test an image.

1. **Determine ownership.** Match the live Job ID to the selected Terraform
   state and configuration; check the correct workspace rather than assuming
   an empty state lookup proves the Job is unmanaged. The inventory-publication
   Job is separately managed; `ontology_publisher` and the other ontology Jobs
   are Terraform resources. The exposure-enrichment Job is also Terraform
   managed. Prefer a reviewed Terraform plan when it represents the target;
   otherwise use a narrowly scoped, explicitly authorized Job update. Do not
   claim an unrelated Terraform plan validates an unmanaged Job.
2. **Capture a non-secret baseline.** Record the target container and immutable
   rollback image, trigger and UTC cron or event settings, retry/timeout,
   parallelism, identity, registry binding, workload profile, and existing
   executions. Review all container, init-container, volume, command, argument,
   environment and secret-reference settings as permitted, without printing,
   copying, or saving secret values. For example:

   ```bash
   az containerapp job show -g "$RESOURCE_GROUP" -n "$JOB_NAME" \
     --query '{
       name:name,provisioning:properties.provisioningState,
       trigger:properties.configuration.triggerType,
       workloadProfile:properties.workloadProfileName,
       replicaTimeout:properties.configuration.replicaTimeout,
       replicaRetryLimit:properties.configuration.replicaRetryLimit,
       manual:properties.configuration.manualTriggerConfig.{parallelism:parallelism,completions:replicaCompletionCount},
       schedule:properties.configuration.scheduleTriggerConfig.{cron:cronExpression,parallelism:parallelism,completions:replicaCompletionCount},
       event:properties.configuration.eventTriggerConfig.{parallelism:parallelism,completions:replicaCompletionCount,min:scale.minExecutions,max:scale.maxExecutions,pollSeconds:scale.pollingInterval,ruleNames:scale.rules[].name},
       identityType:identity.type,
       identities:keys(identity.userAssignedIdentities || `{}`),
       registries:properties.configuration.registries[].{server:server,identity:identity},
       containers:properties.template.containers[].{name:name,image:image},
       initContainers:properties.template.initContainers[].{name:name,image:image}
     }' -o json
   az containerapp job execution list -g "$RESOURCE_GROUP" -n "$JOB_NAME" \
     --query '[].{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}' \
     -o json
   ```

3. **Validate the actual candidate.** Build through ACR Tasks as described
   above, verify the registry's immutable digest and the exact built image,
   and run the relevant Job-specific tests. Check that the selected registry
   identity is attached or otherwise available to the Job and has effective
   pull access under the registry's authorization mode. Prefer managed identity
   over registry-admin credentials; do not grant roles or change registry
   authentication without authorization. The inventory publisher uses its
   attached managed identity with registry-scoped `AcrPull`; also verify its
   source scope, incomplete-input handling, publication/graph safeguards, and
   coexistence with other writers. Passing an image build or a synthetic test
   alone is not proof of safe live publication.

   For a user-assigned registry identity, inspect its principal and assignments
   without using registry-admin credentials:

   ```bash
   (
     set -eu
     JOB_IDENTITY_PRINCIPAL_ID=$(az identity show --ids "$JOB_UAMI_ID" \
       --query principalId -o tsv)
     if [ -z "$JOB_IDENTITY_PRINCIPAL_ID" ]; then
       echo "Could not resolve the Job identity principal." >&2
       exit 1
     fi
     az role assignment list --assignee-object-id "$JOB_IDENTITY_PRINCIPAL_ID" \
       --scope "$REGISTRY_RESOURCE_ID" --include-inherited \
       --query '[].{role:roleDefinitionName,scope:scope}' -o json
   )
   ```

   The listed assignments alone do not prove effective access when deny
   assignments, repository-scoped conditions, or role propagation apply.
4. **Use a candidate-specific plan.** For an image-only update to an existing
   Job, follow the `Container Apps Job` recipes in `azure-prepare`,
   `azure-validate`, and `azure-deploy`. Create a unique
   `.azure/deployments/<deployment-id>/deployment-plan.md` and pass that ID
   to every validation workflow invocation. The colocated checkpoint binds
   the final plan hash but does not prove that the checks were performed.
   Do not reset or overwrite another rollout's plan or checkpoint. Build and
   validate the exact candidate, obtain the applicable approvals, and recheck
   the plan hash immediately before the update.

   For Terraform Jobs, review the complete plan and apply the exact reviewed
   plan via `deploy.sh` when appropriate. Ontology Jobs support
   `ontology_job_image_digests`; preserve the other entries when setting this
   map, since omitted entries fall back to the shared ontology image. The
   exposure-enrichment Job inherits the API image, so changing the shared API
   digest can also change the API. For a separately managed Job, validate its
   actual image and live configuration rather than inventing a Bicep template
   or using an unrelated Terraform plan.
5. **Update only the intended Job.** The installed `containerapp` extension
   `1.3.0b5` copies the existing container array, including environment
   entries, into an image-update request. JSON Merge Patch replaces arrays;
   an image-only array would discard omitted container settings. Recheck the
   installed extension for other versions. Use the command below only after
   verifying the exact existing container name, that resubmitting its
   configuration is permitted, and that schedule/event-triggered executions
   and in-flight work are safe. A wrong container name can add a container.
   `--yaml` is not a secret-free alternative: this extension reads existing
   secret values and ignores other update flags when using YAML. Do not inspect,
   copy, persist, rotate, or resubmit protected literal values. Never remove
   safety checks or send a partial array to avoid this constraint.

   ```bash
   az containerapp job update -g "$RESOURCE_GROUP" -n "$JOB_NAME" \
     --container-name "$JOB_CONTAINER" --image "$REGISTRY_IMAGE_DIGEST" \
     --output none
   ```

   Updating a Terraform-managed Job outside Terraform introduces drift; record
   and reconcile it through the reviewed configuration rather than silently
   allowing a later apply to undo the release. Preserve the trigger, schedule,
   identities, registry, secrets, and unrelated containers. Do not alter a
   schedule, stop an execution, grant roles, or retire other resources without
   authorization.
6. **Verify and roll back.** Re-read the Job's provisioning state, image and
   non-secret baseline. An existing execution may use an older template; use
   the execution ID to verify the image actually run and its terminal status:

   ```bash
   az containerapp job execution show -g "$RESOURCE_GROUP" -n "$JOB_NAME" \
     --job-execution-name "$EXECUTION_NAME" \
     --query '{name:name,status:properties.status,start:properties.startTime,end:properties.endTime,containers:properties.template.containers[].{name:name,image:image}}' \
     -o json
   ```

   Start a new execution only when its workload side effects are within the
   user's authorization and overlap is safe. Check the Job's actual output
   and domain-specific freshness/completeness; `Succeeded` alone is not proof
   of correct data. A mutable tag in an execution template does not prove which
   digest was pulled; use immutable pins and runtime evidence. If no qualifying
   execution has run, report that runtime verification is pending. To roll
   back, use the same reviewed update path with the recorded previous
   immutable image, then verify the template and any authorized subsequent
   execution. App revision traffic commands do not roll back a Job.

## Verify and roll back apps

Inspect the actual new revision's provisioning and health status, immutable
image, replicas, and traffic weights. Test API `/health` and `/ready`, the web
page, signed-in API access, and any changed user journey. When Fabric Data
Agent is in scope, use a real signed-in user's delegated access and verify the
answer and its freshness; managed identity is the OBO client credential, not
the user's Fabric authorization. Test a newly created Operations request,
not an earlier request with an unknown outcome.

`infra/scripts/validate-runtime-e2e.sh` is a broader test, not a read-only
smoke test: it runs activation and a runtime refresh and requires specific
connections and credentials. Use it only when those side effects and its
scope are authorized. Do not log or inspect bearer tokens. Report precisely
which checks passed, failed, or were not run.

If rollout fails, restore the recorded known-good revision or image using the
method appropriate to the **live** revision mode. In multiple mode, traffic
can be returned to an already active, healthy previous revision:

```bash
az containerapp ingress traffic set -g "$RESOURCE_GROUP" -n "$APP_NAME" \
  --revision-weight "$PREVIOUS_REVISION=100" --output none
```

In single mode, restore the verified previous image using the reviewed
deployment path; do not assume traffic splitting is available. Verify the
restored image, health, traffic, and user-facing behavior. Preserve evidence
and report unresolved failures rather than declaring success.
