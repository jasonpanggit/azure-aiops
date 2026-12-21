# Offline Data Agent pilot hostname metadata audit

`scripts/audit_data_agent_pilot_hostnames.py` compares a local manifest with
supplied metadata. It neither contacts Azure nor changes resources. A match is
not proof of live state, reachable endpoints, security, or deployment approval.
In particular, an app's `external: true` exposes it through its *environment's*
inbound endpoint; it does not establish internet reachability. Network policy,
environment accessibility, routing, and authorization are outside this check.

The manifest is a JSON object with `environment_id`,
`environment_default_domain`, and exactly two `apps` entries, `api` and
`web`. Each app has `id`, `name`, and `external_fqdn`. The expected FQDN is
`<name>.<environment_default_domain>`. Supply the lowercase SHA-256 digest of
the exact manifest bytes. The digest checks consistency with the caller's
expected bytes; it does not authenticate or approve the manifest.

The separate, offline ingress-control manifest parser requires an explicit
top-level `location` and an explicit `target_port` for each app, in addition
to the fields above. The hostname audit manifest shown here does not provide
those values and cannot be used to construct control targets. Do not infer
them; a separately supplied control manifest and its own exact-byte digest
are required. Parsing it does not authorize or qualify ingress changes.

Observed metadata is a JSON object on standard input containing an
`environment` and `apps` with `api` and `web`. These values are sanitized
objects in the Azure Resource Manager GET response shape: environment `id` and
`properties.defaultDomain`, app `id`, `name`, `properties.environmentId` or
`properties.managedEnvironmentId`, and `properties.configuration.ingress`.
If both environment ID properties exist they must agree. Other ARM fields,
including normal ingress properties such as `targetPort`, are ignored. Remove
unnecessary sensitive values from the input; the audit does not print input
values. Both inputs are limited to 65,536 bytes.

For example, with synthetic IDs, this manifest:

```json
{
  "environment_id": "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot/providers/Microsoft.App/managedEnvironments/environment",
  "environment_default_domain": "environment.example.invalid",
  "apps": {
    "api": {
      "id": "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot/providers/Microsoft.App/containerApps/pilot-api",
      "name": "pilot-api",
      "external_fqdn": "pilot-api.environment.example.invalid"
    },
    "web": {
      "id": "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot/providers/Microsoft.App/containerApps/pilot-web",
      "name": "pilot-web",
      "external_fqdn": "pilot-web.environment.example.invalid"
    }
  }
}
```

matches the following observed metadata in `external` mode, irrespective of
the environment being internal:

```json
{
  "environment": {
    "id": "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot/providers/Microsoft.App/managedEnvironments/environment",
    "properties": {
      "defaultDomain": "environment.example.invalid",
      "vnetConfiguration": {"internal": true}
    }
  },
  "apps": {
    "api": {
      "id": "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot/providers/Microsoft.App/containerApps/pilot-api",
      "name": "pilot-api",
      "properties": {
        "managedEnvironmentId": "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot/providers/Microsoft.App/managedEnvironments/environment",
        "configuration": {"ingress": {"fqdn": "pilot-api.environment.example.invalid", "external": true, "targetPort": 3000}}
      }
    },
    "web": {
      "id": "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot/providers/Microsoft.App/containerApps/pilot-web",
      "name": "pilot-web",
      "properties": {
        "managedEnvironmentId": "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot/providers/Microsoft.App/managedEnvironments/environment",
        "configuration": {"ingress": {"fqdn": "pilot-web.environment.example.invalid", "external": true, "targetPort": 3000}}
      }
    }
  }
}
```

Use `absent` to require each app's `configuration` object to contain no
ingress (missing or null). Use `external` to require `external: true` and the
expected FQDN for each app. For example:

```sh
python3 scripts/audit_data_agent_pilot_hostnames.py external manifest.json MANIFEST_SHA256 < observed.json
```

Inputs are caller-provided offline evidence, not automatically acquired.
The ARM object shapes are documented by Microsoft for
[Container Apps GET](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/container-apps/get?view=rest-resource-manager-containerapps-2025-01-01)
and [Managed Environments GET](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/managed-environments/get?view=rest-resource-manager-containerapps-2025-01-01);
see also [ingress visibility](https://learn.microsoft.com/en-us/azure/container-apps/ingress-overview#external-and-internal-ingress).
