"""Run an independently authorized offline fixture or check receipt shape.

Neither mode verifies deployment, authorizes release, or credits full topology.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from httpx import Response

SUB_A = "11111111-1111-4111-8111-111111111111"
SUB_B = "22222222-2222-4222-8222-222222222222"
CONNECTION = "example-connection-a"
INVENTORY_ID = f"/subscriptions/{SUB_A}/resourcegroups/example/providers/microsoft.web/sites/example-inventory"
TOPOLOGY_ID = f"/subscriptions/{SUB_A}/resourcegroups/example/providers/microsoft.network/virtualnetworks/example-topology"
OBSERVED_AT = "2026-01-01T00:00:00Z"
_TENANT = "33333333-3333-4333-8333-333333333333"
_CLIENT = "44444444-4444-4444-8444-444444444444"
_SUBJECT = "example-scq-reader"
_AUTH = {"Authorization": "Bearer example-scq-local-fixture"}
_INVENTORY_SCOPE = {"subscription": [SUB_A]}
_TOPOLOGY_SCOPE = {**_INVENTORY_SCOPE, "subscription_connection": [CONNECTION]}
_INVENTORY_EVIDENCE = ("intelligence.inventory.InventoryService", "inventory/resource_observations")
_TOPOLOGY_EVIDENCE = ("network.NetworkIntelligenceService", "ontology_entities")
_INVENTORY_ROUTE = "/api/v1/inventory/resources"
_TOPOLOGY_ROUTE = "/api/v1/network/topology"

_DECLARATION_KEYS = {"target", "revision", "source_commit", "image_digest"}
_VERIFICATION = "unverified_intended_deployment"
_RECEIPT_HEADER = {
    "scq_evidence_kind": "offline_fixture_receipt",
    "scq_schema_version": 1,
    "scq_origin": "isolated_local_fixture",
    "coverage": "single_connection",
    "multi_connection": "not_exercised",
}
_HOLD_REASONS = {
    "source_unverified", "source_changed", "inventory_incomplete",
    "topology_incomplete", "denial_incomplete", "fixture_interrupted",
}
_ID = re.compile(r"[A-Za-z0-9._:/@-]{1,512}")
_GIT_ID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_IMAGE = re.compile(r"sha256:[a-f0-9]{64}")
_UTC_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", re.ASCII)


class _InvalidInput(ValueError):
    pass


class _SourceUnverified(RuntimeError):
    pass


class _IncompleteFixture(RuntimeError):
    pass


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for name, value in pairs:
        if name in payload:
            raise _InvalidInput
        payload[name] = value
    return payload


def _non_json_constant(_value: str) -> None:
    raise _InvalidInput


def _read_object(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_members,
            parse_constant=_non_json_constant,
        )
    except (OSError, ValueError, RecursionError) as exc:
        raise _InvalidInput from exc
    if not isinstance(payload, dict):
        raise _InvalidInput
    return payload


def _has_shape(value: object, keys: set[str]) -> bool:
    return isinstance(value, dict) and value.keys() == keys


def _exact(value: object, expected: Any) -> bool:
    if type(value) is not type(expected):
        return False
    if isinstance(value, dict):
        return value.keys() == expected.keys() and all(_exact(value[key], expected[key]) for key in value)
    if isinstance(value, list):
        return len(value) == len(expected) and all(_exact(a, b) for a, b in zip(value, expected, strict=True))
    return value == expected


def _valid_git_id(value: object, length: int | None = None) -> bool:
    return (
        isinstance(value, str)
        and (length is None or len(value) == length)
        and _GIT_ID.fullmatch(value) is not None
        and any(char != "0" for char in value)
    )


def _validate_nomination(value: dict[str, Any]) -> None:
    if (
        not _has_shape(value, _DECLARATION_KEYS)
        or any(not isinstance(value[key], str) or not _ID.fullmatch(value[key]) for key in ("target", "revision"))
        or not _valid_git_id(value["source_commit"])
        or not isinstance(value["image_digest"], str)
        or not _IMAGE.fullmatch(value["image_digest"])
        or value["image_digest"] == "sha256:" + "0" * 64
    ):
        raise _InvalidInput


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not _UTC_TIME.fullmatch(value):
        raise _InvalidInput
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise _InvalidInput from exc


def _positive_contract(*, topology: bool) -> dict[str, Any]:
    engine, table = _TOPOLOGY_EVIDENCE if topology else _INVENTORY_EVIDENCE
    return {
        "http_status": 200,
        "scope": _TOPOLOGY_SCOPE if topology else _INVENTORY_SCOPE,
        "resource_ids": [TOPOLOGY_ID if topology else INVENTORY_ID],
        "source_engine": engine,
        "source_table": table,
        "source_observed_at": OBSERVED_AT,
        "observed_fixture_connection" if topology else "declared_fixture_connection": CONNECTION,
    }


_DENIAL_CONTRACT = {
    "http_status": 403,
    "error_code": "forbidden",
    "provider_calls": 0,
    "reader_calls": 0,
    "no_disclosure": True,
}


def receipt_status(receipt: dict[str, Any]) -> str:
    """Check the closed receipt schema; return only its structural status."""
    if not _has_shape(receipt, {*_RECEIPT_HEADER, "scq_intended_deployment", "scq_offline_run"}):
        raise _InvalidInput
    if not all(_exact(receipt[key], expected) for key, expected in _RECEIPT_HEADER.items()):
        raise _InvalidInput
    declaration = receipt["scq_intended_deployment"]
    if (
        not _has_shape(declaration, {*_DECLARATION_KEYS, "verification"})
        or declaration["verification"] != _VERIFICATION
    ):
        raise _InvalidInput
    _validate_nomination({key: declaration[key] for key in _DECLARATION_KEYS})

    run = receipt["scq_offline_run"]
    if not _has_shape(run, {"started_at", "finished_at", "tested_source", "observations", "status", "reason"}):
        raise _InvalidInput
    if _timestamp(run["finished_at"]) < _timestamp(run["started_at"]):
        raise _InvalidInput
    tested, observed, reason = run["tested_source"], run["observations"], run["reason"]
    if run["status"] == "HOLD":
        if not isinstance(reason, str) or reason not in _HOLD_REASONS or tested is not None or observed is not None:
            raise _InvalidInput
        return "HOLD"
    if (
        run["status"] != "offline_complete"
        or reason is not None
        or not _has_shape(tested, {"commit", "tree", "clean_before", "clean_after"})
        or tested["commit"] != declaration["source_commit"]
        or not _valid_git_id(tested["tree"], len(tested["commit"]))
        or tested["clean_before"] is not True
        or tested["clean_after"] is not True
        or not _exact(observed, {
            "inventory_positive": _positive_contract(topology=False),
            "topology_positive": _positive_contract(topology=True),
            "inventory_denial": _DENIAL_CONTRACT,
        })
    ):
        raise _InvalidInput
    return "offline_complete"


@dataclass(frozen=True)
class SourceSnapshot:
    root: Path
    commit: str
    tree: str
    files: frozenset[str]


_REQUIRED_FILES = {"scripts/run_scq_offline_fixture.py", "src/api/app.py"}
_GIT_LOCAL_KEYS = {
    "core.bare", "core.filemode", "core.ignorecase", "core.logallrefupdates",
    "core.precomposeunicode", "core.repositoryformatversion",
    "extensions.objectformat", "remote.origin.url", "remote.origin.fetch",
}
_GIT_INDIR = {
    "commondir", "gitdir", "worktrees", "modules", "shallow", "config.worktree",
    "info/grafts", "objects/info/alternates", "objects/info/http-alternates",
}
_run_git = subprocess.run


def _read_only(path: Path) -> bool:
    return bool(os.statvfs(path).f_flag & os.ST_RDONLY)


def _relative_name(name: bytes) -> str:
    path = name.decode("utf-8")
    if any(part in {"", ".", "..", ".git"} for part in path.split("/")) or "\\" in path:
        raise _SourceUnverified
    return path


def _nul_entries(value: bytes) -> list[bytes]:
    if not value:
        return []
    if not value.endswith(b"\0"):
        raise _SourceUnverified
    return value[:-1].split(b"\0")


def _verify_blob(root: Path, name: str, mode: bytes, oid: str, algorithm: str) -> None:
    path = root
    parts = name.split("/")
    for part in parts[:-1]:
        path /= part
        if not stat.S_ISDIR(path.lstat().st_mode) or not _read_only(path):
            raise _SourceUnverified
    path /= parts[-1]
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or bool(info.st_mode & stat.S_IXUSR) != (mode == b"100755")
        or not _read_only(path)
    ):
        raise _SourceUnverified
    digest = hashlib.new(algorithm)
    digest.update(f"blob {info.st_size}\0".encode("ascii"))
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
            size += len(chunk)
    if size != info.st_size or digest.hexdigest() != oid:
        raise _SourceUnverified


@dataclass(frozen=True)
class GitSource:
    root: Path
    git: Path
    home: Path

    def _git(self, *args: str) -> bytes:
        return _run_git(
            [str(self.git), "-C", str(self.root), "-c", "core.fsmonitor=false",
             "-c", "core.untrackedCache=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.root,
            env={
                "HOME": str(self.home), "LC_ALL": "C", "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1",
                "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_ATTR_NOSYSTEM": "1",
            },
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            check=True, timeout=120,
        ).stdout

    def _check_metadata(self) -> None:
        gitdir = self.root / ".git"
        if not stat.S_ISDIR(gitdir.lstat().st_mode) or not _read_only(gitdir) or not _read_only(self.root):
            raise _SourceUnverified

        def on_error(error: OSError) -> None:
            raise error

        for directory, dirs, files in os.walk(gitdir, followlinks=False, onerror=on_error):
            for name in (*dirs, *files):
                path = Path(directory) / name
                mode = path.lstat().st_mode
                if (
                    not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))
                    or path.relative_to(gitdir).as_posix() in _GIT_INDIR
                    or name.endswith(".promisor")
                    or not _read_only(path)
                ):
                    raise _SourceUnverified
        for entry in _nul_entries(self._git("config", "--local", "--no-includes", "--null", "--list")):
            key, sep, value = entry.partition(b"\n")
            label = key.decode("ascii")
            if (
                not sep
                or (label not in _GIT_LOCAL_KEYS and not re.fullmatch(r"branch\.[^.]+\.(remote|merge)", label))
                or (label == "core.bare" and value != b"false")
            ):
                raise _SourceUnverified

    def inspect(self, nominated_commit: str) -> SourceSnapshot:
        try:
            self._check_metadata()
            if self._git("rev-parse", "--show-toplevel") != os.fsencode(self.root) + b"\n":
                raise _SourceUnverified
            algorithm = self._git("rev-parse", "--show-object-format").decode("ascii").rstrip("\n")
            length = {"sha1": 40, "sha256": 64}.get(algorithm)
            commit = self._git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii").rstrip("\n")
            if length is None or not _valid_git_id(commit, length) or commit != nominated_commit:
                raise _SourceUnverified
            tree = self._git("rev-parse", "--verify", f"{commit}^{{tree}}").decode("ascii").rstrip("\n")
            if not _valid_git_id(tree, length):
                raise _SourceUnverified
            files: set[str] = set()
            for entry in _nul_entries(self._git("ls-tree", "-r", "-z", "--full-tree", tree)):
                metadata, sep, path = entry.partition(b"\t")
                fields = metadata.split(b" ")
                if not sep or len(fields) != 3:
                    raise _SourceUnverified
                mode, kind, digest = fields
                name, oid = _relative_name(path), digest.decode("ascii")
                if (
                    mode not in {b"100644", b"100755"} or kind != b"blob"
                    or not _valid_git_id(oid, length) or name in files
                ):
                    raise _SourceUnverified
                _verify_blob(self.root, name, mode, oid, algorithm)
                files.add(name)
            tracked = set()
            for entry in _nul_entries(self._git("ls-files", "-v", "-z")):
                if not entry.startswith(b"H "):
                    raise _SourceUnverified
                name = _relative_name(entry[2:])
                if name in tracked:
                    raise _SourceUnverified
                tracked.add(name)
            if tracked != files or not _REQUIRED_FILES <= files:
                raise _SourceUnverified
            if self._git(
                "status", "--porcelain=v1", "-z", "--untracked-files=all",
                "--ignored=matching", "--ignore-submodules=none",
            ):
                raise _SourceUnverified
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            raise _SourceUnverified from exc
        return SourceSnapshot(self.root, commit, tree, frozenset(files))


def _private_directory(raw: str | None, root: Path) -> Path:
    if not raw:
        raise _SourceUnverified
    path = Path(raw)
    if not path.is_absolute() or path.resolve(strict=True) != path or path.is_relative_to(root):
        raise _SourceUnverified
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.geteuid():
        raise _SourceUnverified
    if any(path.iterdir()):
        raise _SourceUnverified
    return path


def _candidate_environment() -> tuple[GitSource, Path]:
    root = Path(__file__).resolve(strict=True).parents[1]
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        raise _SourceUnverified
    git_setting = os.environ.get("SCQ_GIT")
    if not git_setting or not Path(git_setting).is_absolute():
        raise _SourceUnverified
    git = Path(git_setting).resolve(strict=True)
    if not git.is_file() or git.is_relative_to(root) or not os.access(git, os.X_OK):
        raise _SourceUnverified
    home = _private_directory(os.environ.get("HOME"), root)
    scratch = _private_directory(os.environ.get("TMPDIR"), root)
    if home == scratch:
        raise _SourceUnverified
    return GitSource(root, git, home), scratch


@contextmanager
def _verified_imports(source: SourceSnapshot) -> Iterator[Callable[[], None]]:
    src = source.root / "src"
    packages = {
        Path(name.removeprefix("src/")).parts[0].removesuffix(".py")
        for name in source.files if name.startswith("src/") and name.endswith(".py")
    }

    def verify() -> None:
        for name, module in tuple(sys.modules.items()):
            if name.partition(".")[0] not in packages:
                continue
            origin = getattr(module, "__file__", None)
            if not origin:
                raise _SourceUnverified
            path = Path(origin).resolve()
            if not path.is_relative_to(src) or path.relative_to(source.root).as_posix() not in source.files:
                raise _SourceUnverified
            for location in getattr(module, "__path__", ()):
                if not Path(location).resolve().is_relative_to(src):
                    raise _SourceUnverified

    verify()
    sys.path.insert(0, str(src))
    try:
        yield verify
    finally:
        sys.path.remove(str(src))


@dataclass
class _Counts:
    provider: int = 0
    reader: int = 0

    def snapshot(self) -> tuple[int, int]:
        return self.provider, self.reader


@dataclass(frozen=True)
class _Fixture:
    client: TestClient
    counts: _Counts
    port: Any
    registry_connection: str


def _fixture(scratch: Path) -> _Fixture:
    from fastapi.testclient import TestClient

    from api.app import create_app
    from api.auth import StaticTokenAuthenticator
    from api.dependencies import ApiContext
    from api.rbac import Authorizer, Grant, Principal
    from api.scope import Scope
    from api.telemetry import ApiTelemetry
    from intelligence.inventory.eol_repository import LocalEOLCatalogRepository
    from intelligence.inventory.eol_review import EOLReviewService
    from intelligence.inventory.models import ResourceObservation
    from intelligence.inventory.read_port import InventoryReadPort
    from intelligence.inventory.service import InventoryService, InventorySnapshot
    from intelligence.lifecycle.eol_catalog import EOLCatalog
    from network.models import NetworkSnapshot, VNet
    from network.service import NetworkIntelligenceService
    from onboarding.service import SubscriptionOnboardingService
    from ontology.subscription_connection import (
        CredentialReference,
        SubscriptionConnection,
    )

    onboarding = SubscriptionOnboardingService(scratch / "onboarding", reconcile_orphaned_syncs=False)
    registry = onboarding.registry
    registry.add(SubscriptionConnection(
        CONNECTION, CONNECTION, _TENANT, SUB_A,
        credential=CredentialReference(
            "example-scq-unused", client_id=_CLIENT, tenant_id=_TENANT, secret_ref="env://EXAMPLE_SCQ_UNUSED"
        ),
    ))
    entries = registry.list(include_disabled=False)
    if [(entry.connection_id, entry.subscription_id) for entry in entries] != [(CONNECTION, SUB_A)]:
        raise _IncompleteFixture("inventory_incomplete")

    snapshot = InventorySnapshot(observations=(), source_status=(), observed_at=OBSERVED_AT,
        resource_observations=(ResourceObservation(
            resource_id=INVENTORY_ID, resource_name="example-inventory",
            resource_type="microsoft.web/sites", family="paas", tenant_id=_TENANT,
            subscription_id=SUB_A, resource_group="example", location="example",
            observed_at=OBSERVED_AT, ingestion_run_id="example-scq-fixture", source_type="arg",
            source_table="Resources", provider_payload=None,
        ),),
    )
    catalog = EOLCatalog([])
    service = InventoryService(snapshot, catalog=catalog, eol_review=EOLReviewService(
        repository=LocalEOLCatalogRepository(scratch / "eol.json", base_catalog=catalog),
    ))
    network = NetworkIntelligenceService(NetworkSnapshot(
        vnets=(VNet(TOPOLOGY_ID, "example-topology", subscription_id=SUB_A, connection_id=CONNECTION,
                    resource_group="example", address_spaces=("10.0.0.0/24",)),),
        observed_at=OBSERVED_AT,
    ))
    counts = _Counts()

    class _CountedPort(InventoryReadPort):
        def list_resources(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
            counts.reader += 1
            return super().list_resources(scope, **kwargs)

    port = _CountedPort(service)

    def provider() -> InventoryReadPort:
        counts.provider += 1
        return port

    context = ApiContext(
        onboarding=onboarding, authorizer=Authorizer(), telemetry=ApiTelemetry(),
        authenticator=StaticTokenAuthenticator({
            _AUTH["Authorization"].removeprefix("Bearer "): Principal(
                subject=_SUBJECT, grants=(Grant("reader", Scope.from_mapping(_INVENTORY_SCOPE)),)
            ),
        }),
        inventory_read_port_provider=provider, network_provider=lambda: network,
    )
    return _Fixture(TestClient(create_app(context)), counts, port, entries[0].connection_id)


def _body(response: Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _positive(response: Response, fixture: _Fixture, *, topology: bool) -> dict[str, Any]:
    reason = "topology_incomplete" if topology else "inventory_incomplete"
    body = _body(response)
    data, evidence = body.get("data"), body.get("evidence")
    if (
        not isinstance(data, dict)
        or not isinstance(evidence, list) or len(evidence) != 1 or not isinstance(evidence[0], dict)
    ):
        raise _IncompleteFixture(reason)
    if topology:
        graph = data.get("topology")
        rows = graph.get("resources") if isinstance(graph, dict) else None
    else:
        if data.get("scope_qualification") != {"status": "supported", "unsupported_dimensions": []}:
            raise _IncompleteFixture(reason)
        rows = data.get("resources")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise _IncompleteFixture(reason)
    result = {
        "http_status": response.status_code,
        "scope": body.get("scope"),
        "resource_ids": [rows[0].get("id" if topology else "resource_id")],
        "source_engine": evidence[0].get("source_engine"),
        "source_table": evidence[0].get("source_table"),
        "source_observed_at": evidence[0].get("timestamp"),
    }
    if topology:
        result["observed_fixture_connection"] = rows[0].get("connection_id")
    else:
        result["declared_fixture_connection"] = fixture.registry_connection
    if not _exact(result, _positive_contract(topology=topology)):
        raise _IncompleteFixture(reason)
    return result


def _observe(scratch: Path, verify_imports: Callable[[], None]) -> dict[str, Any]:
    fixture = _fixture(scratch)
    verify_imports()
    with fixture.client as client:
        before = fixture.counts.snapshot()
        inventory = _positive(
            client.get(_INVENTORY_ROUTE, headers=_AUTH, params={"subscription": SUB_A}),
            fixture, topology=False,
        )
        if fixture.counts.snapshot() != (before[0] + 1, before[1] + 1):
            raise _IncompleteFixture("inventory_incomplete")
        topology = _positive(client.get(
            _TOPOLOGY_ROUTE, headers=_AUTH, params={"subscription": SUB_A, "subscription_connection": CONNECTION},
        ), fixture, topology=True)
        provider_before, reader_before = fixture.counts.snapshot()
        response = client.get(_INVENTORY_ROUTE, headers=_AUTH, params={"subscription": SUB_B})
        provider_after, reader_after = fixture.counts.snapshot()
        correlation = response.headers.get("x-correlation-id")
        error = {
            "error": {
                "code": "forbidden", "message": f"Principal {_SUBJECT!r} is not permitted the requested scope",
                "details": {"correlation_id": correlation},
            },
        }
        denial = {
            "http_status": response.status_code, "error_code": "forbidden",
            "provider_calls": provider_after - provider_before, "reader_calls": reader_after - reader_before,
            "no_disclosure": bool(correlation) and _exact(_body(response), error),
        }
        if not _exact(denial, _DENIAL_CONTRACT):
            raise _IncompleteFixture("denial_incomplete")
    verify_imports()
    return {"inventory_positive": inventory, "topology_positive": topology, "inventory_denial": denial}


def _run_candidate(nomination: dict[str, Any]) -> tuple[dict[str, Any], int]:
    started = datetime.now(UTC)
    tested, observations, reason = None, None, None
    try:
        source, scratch = _candidate_environment()
        original = source.inspect(nomination["source_commit"])
    except (_SourceUnverified, OSError):
        reason = "source_unverified"
    except KeyboardInterrupt:
        reason = "fixture_interrupted"
    else:
        try:
            with _verified_imports(original) as verify, tempfile.TemporaryDirectory(
                dir=scratch, prefix="scq-fixture-",
            ) as fixture_root:
                observed = _observe(Path(fixture_root), verify)
            if source.inspect(nomination["source_commit"]) != original:
                raise _SourceUnverified
        except _SourceUnverified:
            reason = "source_changed"
        except _IncompleteFixture as exc:
            reason = str(exc)
        except KeyboardInterrupt:
            reason = "fixture_interrupted"
        else:
            tested = {"commit": original.commit, "tree": original.tree, "clean_before": True, "clean_after": True}
            observations = observed
    complete = reason is None
    receipt = {
        **_RECEIPT_HEADER,
        "scq_intended_deployment": {**nomination, "verification": _VERIFICATION},
        "scq_offline_run": {
            "started_at": started.isoformat(), "finished_at": datetime.now(UTC).isoformat(),
            "status": "offline_complete" if complete else "HOLD",
            "tested_source": tested, "observations": observations, "reason": reason,
        },
    }
    receipt_status(receipt)
    return receipt, 0 if complete else 3


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] not in {"--candidate", "--validate-receipt"} or not args[1] or args[1].startswith("-"):
        print("use --candidate PATH or --validate-receipt PATH", file=sys.stderr)
        return 2
    candidate = args[0] == "--candidate"
    try:
        payload = _read_object(Path(args[1]))
        if candidate:
            _validate_nomination(payload)
        else:
            status = receipt_status(payload)
    except _InvalidInput:
        print("invalid candidate input" if candidate else "invalid offline receipt", file=sys.stderr)
        return 2
    if candidate:
        receipt, code = _run_candidate(payload)
        print(json.dumps(receipt))
        return code
    print(json.dumps({"status": status}))
    return 0 if status == "offline_complete" else 3


if __name__ == "__main__":
    raise SystemExit(main())
