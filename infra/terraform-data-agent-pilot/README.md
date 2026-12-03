# Isolated Data Agent pilot deployment

This separate Terraform root creates only a pull-only identity, its
registry-scoped `AcrPull` assignment, and two new Container Apps. It does not
manage the serving API, production web app, APIM, Fabric resources, or jobs.
It is not a general production release.

Before any build, plan, protected-state handling, or deployment, complete WP0
of the reviewed pilot plan and obtain authorization for each operation. In
particular, explicitly approve the encrypted backend, its access controls and
retention, and the one-user grant and OID/TID policy in protected plan/state.
Never read or resubmit the serving API's protected gateway assertion.

Use the existing setup to verify the environment, registry, exact registry
server, API-only OBO identity and client ID, user grants, Fabric targets,
origins, Entra registration, delegated consent, and network access. The OBO
identity is an OBO client credential, not Fabric user authorization. Build and
qualify the exact API and web image digests only after WP0 permits it.
The private `app_config` also requires the exact UTC submit, poll and final
deadline values. The API has provisional whole-attempt and outbound-transport
deadline guards, but the exact image, clock behavior and live containment remain
unqualified; these inputs do not make the pilot safe to deploy.
The guards do not cancel an already-started synchronous JWKS fetch or remote
Fabric task, and the one-use latch does not survive a process restart.
`Dockerfile.data-agent-pilot` starts `api.data_agent_pilot:create_app` directly
with one worker; it does not start the production runtime or its background
workers. The isolated browser project is in `web/pilot`; its single-submit
client is separate from the unchanged production delegation client.
The query route rejects request bodies over 4,096 bytes. Within a process,
admission closes at the earlier of the wall-clock or monotonic submit cutoff
and does not reopen if the wall clock moves backwards.

Use a unique private backend and a fresh, reviewed plan for each phase:

1. `phase=identity` creates the new pull UAMI and its role assignment. Check
   assignment existence and provisioning at the reviewed bounded intervals;
   this does not prove pull access.
2. `phase=private` creates the two new apps after the identity wait and input
   review with **no ingress block**: neither internal nor external ingress is
   configured. Read back `properties.configuration.ingress` as null.
   Prove both exact images pulled and both replicas are healthy before proceeding.
3. External ingress is not enabled by Terraform. The proposed R20 CLI
   ingress wrapper is obsolete. The components below are provisional; no
   credential supplier, durable CAS backend, executable orchestration, or live
   containment qualification exists. Do not enable ingress.

The installed Azure CLI 2.90.0 ingress-disable implementation retrieves app
secrets and submits a full-app PUT. Do not use it as the pilot's containment
path; a reviewed, qualified alternative is still required.

## ARM ingress control core

`ingress_control.py` emits only the pinned `2024-03-01` JSON Merge PATCH:
`location` plus `properties.configuration.ingress`. Disable sets ingress to
null, not internal-only. Enable uses the fixed port and HTTPS settings from
the target. There is deliberately no CLI or default credential. All requests
use an injected asynchronous transport; offline tests supply synthetic
responses only.

The controller distinguishes immediate completion, `Azure-AsyncOperation`
status bodies, and separately qualified `Location` HTTP completion. It
prefers `Azure-AsyncOperation` and rejects duplicate control headers,
unqualified URLs, redirects and unexpected states. The URL allowlist accepts
only the pinned specification's subscription/location
`containerappOperationResults` pattern; other real provider patterns require
review and qualification, not an automatic fallback. The Location Boolean
is a caller attestation, not evidence that the endpoint has been qualified.

Each call has a 20-second local network wait bound within a 120-second monotonic
invocation budget, including time queued for the controller lock. A timeout
does not cancel ARM work. A process-wide registry permits only one controller
per case-insensitive app resource ID and retains that ownership even if the
caller drops its reference. Unresolved operations or read-back failures prevent
further writes; `resume()` only polls a previously captured handle or retries
independent verification of an already-successful operation, without another
PATCH or unnecessary operation poll. A conflict is a failed submission but blocks
new writes because another operation may still be outstanding. Known
terminal failure is not closure. Successful operations still require a
separate app read-back; `control_plane_verified` does not prove public closure.

Receipts exclude raw bodies and bind the complete target, operation header,
retry interval, validated operation URL and write/verification barriers.
The caller can restore the latest trusted receipt into a new controller.
It rejects mismatched targets or malformed handles before any request, and
waits the complete recorded retry interval again after restart. A lost
submission without an operation handle stays fenced; read-only resume does not
guess completion or issue another PATCH. A journal callback failure fences the
running controller and emits only a sanitized error. A caller must supply a
protected, durably ordered journal, authenticate its latest receipt, and
guarantee exclusive ownership across processes and restarts; restoration
alone does not provide any of those guarantees. The core does not implement a
distributed lock, durable backend, exact-operation approval, or the external
closure probe. Before any live use, independently review a
hash-bound manifest, explicit authority, a no-redirect/no-write-retry transport,
credential redaction, journal recovery, effective status-poll permissions,
exclusive-writer controls, both app targets, public probes and incident
ownership. No live behavior or deployment acceptance follows from mock tests.

`ingress_manifest.py` binds the exact SHA-256 of a strict, non-secret manifest
to both complete app targets. Its `location` field and each app's `target_port`
are additional to the hostname manifest described below. Hostname checks here
validate only internal consistency of manifest bytes; they do not read Azure,
establish actual hostnames or prove review/authorization.

`ingress_transport.py` accepts a caller-supplied HTTP transport and async token
supplier only. It restricts URLs and PATCH bodies before obtaining a token,
sends a fresh canonical PATCH snapshot, disables automatic redirects, refuses
compressed success responses, and filters provider responses to the fields the
controller uses. A deadline or cancellation prevents a new dispatch after a
delayed token supplier returns, but cannot undo a request already sent.
The supplied HTTP transport must itself disable write retries and credential
logging, preserve content-encoding metadata and stream rather than prebuffer
success bodies; prebuffered success responses are rejected. Invoke the adapter
outside an active exception handler: Python otherwise implicitly chains the
caller's exception, so the adapter rejects the request before obtaining a
credential. Its rejection suppresses that context in formatted tracebacks but
Python still retains it in `__context__`; callers must protect their own
exceptions. This adapter has no default Azure credentials or executable entry
point and has only synthetic transport tests; it is not qualified for live use.

`ingress_journal.py` encrypts and authenticates a receipt using an in-memory
AES-256-GCM key and binds it to the manifest digest and full target. It requires
an injected durable linearizable compare-and-set backend; none is provided.
The backend must guarantee current, non-rollbackable reads, exclusive CAS
updates, durable writes before returning, and a verified new-versus-missing
journal. Encryption does not detect rollback to an older valid ciphertext.
Key management, backend identity/ACL/retention, cross-host behavior, bounded
callback execution and independent qualification are not implemented. A stale
or absent receipt cannot be assumed safe.

`verify_hostnames.py` checks sanitized environment and app observations against
a hash-bound manifest. The manifest contains `environment_id`,
`environment_default_domain`, and `apps` entries `api` and `web`; each app
entry has `id`, `name`, and `external_fqdn`. Observations contain the same
environment fields and app entries with `id`, `name`, `environment_id`,
`ingress`. In the private phase `ingress` must be null; the expected public
hostname is derived from the app name and environment default domain, not
from an ingress FQDN. In the external phase `ingress` is an object containing
only `fqdn` and Boolean `external`, which must be the expected public host and
true. Run it with `private` before ingress and `external` after ingress,
passing the manifest path and independently recorded
SHA-256; provide sanitized observations on standard input. A caller-supplied
hash alone is not proof of review, and the gate does not fetch Azure metadata
or establish ingress closure.

The Boolean attestations are reminders, not evidence. The plan guard checks
the identity, private and teardown resource/action allowlists, including
partial-apply no-ops and limited ingress drift on deleted apps. It does not
establish the target subscription, registry, IAM scope, image provenance,
permissions, or health. Those require separate sanitized human review and the
checks above. After private-state handling has been authorized, the guard can
consume a private plan through a pipe without printing its JSON:

```bash
set -o pipefail
terraform show -json "$PRIVATE_PLAN_PATH" | python review_plan.py --phase "$PHASE"
```

Never save or print the raw JSON. Bind review and guard results to the exact
private plan hash, recheck freshness, and apply that exact plan only when
authorized. After externally verified closure and redirect removal, a freshly
generated destroy plan can be checked with `--phase teardown`. Stop on any
unexpected change or failed gate. Withdrawal of new resources is separately
authorized; do not modify production resources as a fallback.

The runtime policy secret is a JSON object with `oid` and `tid`. The grant
secret contains only the designated user's single existing unrestricted read
grant under the selected API grant-resolver subject key. The OID/TID policy is
validated before that principal and grant are resolved; do not manufacture a
second grant key to imitate an object-ID grant. Values are synthetic in tests
only and must never enter source, build contexts, ordinary artifacts, logs, or
command-line arguments.
