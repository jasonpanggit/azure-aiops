# Local image builds (Apple Silicon)

`build-and-push.sh` defaults to `AIOPS_BUILD_MODE=acr`, which builds natively
on amd64 inside Azure Container Registry. That is the right default and is
usually the fastest option (~90-150s per image with a warm layer cache).
These are illustrative warm-cache timings, not a release SLA.

## Building only what changed

`--only` takes any of `api`, `web`, `mcp-server` and `azure-mcp`, separated by
commas. It builds those images, records their digests in `terraform.tfvars`
(leaving `image_tag` alone) and prints the matching `deploy.sh apply -target=...`
command:

```bash
./infra/scripts/build-and-push.sh my-fix --only web
```

It cannot be combined with `--deploy`, `--api-authorization-release` or a
reviewed source build, and it needs `terraform.tfvars` and a new tag. Jobs that
share the API image move only on a full `deploy.sh apply`. A full build moves a
recorded `web_image_digest` forward and releases the MCP digests `--only` pinned
(marked `# --only`); MCP digests you set yourself are left alone.

## Bounded parallel builds

Full application builds submit two independent images at a time in ACR.
All four builds must finish successfully and all four manifests must exist
before the script records the release in `terraform.tfvars` or deploys it.
A failed batch is fully joined before its immutable source archive is removed;
the tag remains unrecorded. API-only authorization releases still build only
the API, with the same immutable-tag and source-revision checks.

Use `AIOPS_BUILD_PARALLELISM=1` for serial execution if ACR capacity is limited.
Values 1 through 4 are supported; local builds default to 1 to avoid exhausting
Docker Desktop memory. Higher concurrency can increase peak resource usage or
queue time; it does not reduce total build compute.

```bash
AIOPS_BUILD_PARALLELISM=1 ./infra/scripts/build-and-push.sh my-release
AIOPS_BUILD_PARALLELISM=2 ./infra/scripts/build-and-push.sh my-release
```

CI caches Python package downloads using `pyproject.toml` and `uv.lock` as
cache keys. Installation and every test/lint/build still run; a cache hit is
not validation evidence. Keep external release evidence tied to its exact
commit and command/environment rather than skipping checks on a changed tree.

The API virtual environment is copied with its final numeric owner. The final
ownership step prunes that directory rather than recursively modifying it in
a later layer, avoiding a second copy of installed packages in the image.
Other application paths retain their existing `aiops` ownership and writable
behavior. Runtime commands, dependencies and readiness probes are unchanged.

`AIOPS_BUILD_MODE=local` builds with `docker buildx` and pushes. It only beats
ACR if the Docker VM is configured for it. Out of the box on an M-series Mac it
is *slower*, and the web image build fails outright.

## Why the default local build fails

Container Apps runs `linux/amd64`. On aarch64 hardware Docker must emulate
that. Check which emulator you have:

```bash
docker run --rm --platform linux/amd64 alpine sh -c \
  'ls /run/rosetta >/dev/null 2>&1 && echo ROSETTA || echo QEMU'
```

* `ROSETTA` — hardware-assisted, roughly 2-3x faster. Usable.
* `QEMU` — pure software emulation. `npm ci` + `next build` under QEMU
  exhausts the VM and dies with `Exit handler never called!`.

## Making local builds viable

In **Docker Desktop → Settings**:

1. **General** → enable *Use Rosetta for x86_64/amd64 emulation on Apple
   Silicon*. Requires the VirtioFS file sharing implementation.
2. **Resources** → raise **Memory to at least 12 GB**. The Next.js production
   build is the memory hog; the default (~8 GB) is not enough once emulation
   overhead is added.
3. Apply & restart, then re-run the check above and confirm it prints
   `ROSETTA`.

Install Rosetta itself if missing:

```bash
softwareupdate --install-rosetta --agree-to-license
```

## Registry layer cache

Local mode passes `--cache-from`/`--cache-to` against a `:buildcache` tag in
the registry, so an incremental build reuses the dependency stage from the
previous push instead of re-resolving `uv sync` / `npm ci` every time. The
first local build populates the cache and is therefore no faster than ACR;
subsequent ones are substantially faster. Source-manifest builds do not use
this shared local cache.

## Usage

```bash
AIOPS_BUILD_MODE=local ./infra/scripts/build-and-push.sh
AIOPS_BUILD_MODE=local ./infra/scripts/build-and-push.sh my-fix --deploy
```

## Selected-source candidate builds

For a candidate containing selected uncommitted changes, create a manifest
from the repository root, replacing the example paths with the intended image
inputs. Review both those changes and the committed base, including any
configuration it contains; never include credentials.

```bash
python3 infra/scripts/build_source_context.py create \
  --root "$PWD" --output candidate-source.json \
  src/path/to/changed.py web/path/to/changed.tsx
```

The manifest is created as a new, owner-only file. It records the current
commit, selected file hashes and executable bits, and selected deletions.
Both ACR and local candidate builds use a private staged context based on that
commit plus only the selected changes. Changed inputs or HEAD, ignored or
protected selections, symlinks, and unsafe paths are rejected. The printed
context SHA-256 identifies staged source, not the resulting images: it does
not attest to base images, downloaded packages, build arguments, or registry
tags.

Only with explicit authorization to build and push to the registry, set
`AIOPS_BUILD_SOURCE_MANIFEST` to the reviewed manifest and pass a new image
tag to `build-and-push.sh`. It checks that the tag is absent for all four
images; this check is not an atomic reservation. Candidate builds do not
update `terraform.tfvars` and reject `--deploy`, `--api-authorization-release`,
and `AIOPS_FORCE_REBUILD=1`. Verify the resulting image digests independently.
Building or pushing a candidate does not authorize deployment; normal
candidate-specific validation and deployment approval remain required.

## When to still prefer ACR

* First build of the day / cold cache — ACR's cache lives next to the registry.
* Slow uplink. Local mode pushes full layers from your machine; `az acr build`
  uploads only the build context.
* CI, or any machine without Rosetta.
