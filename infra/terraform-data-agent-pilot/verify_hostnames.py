"""Verify sanitized pilot hostname metadata against a reviewed manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

_MAX_BYTES = 65536
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_APP_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _decode(raw: bytes) -> object:
    if len(raw) > _MAX_BYTES:
        raise ValueError("Input too large")
    return json.loads(raw, object_pairs_hook=_object)


def _dns_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= 253
        and all(_DNS_LABEL.fullmatch(label) is not None for label in value.split("."))
    )


def _resource_id(value: object, kind: str) -> bool:
    if not isinstance(value, str):
        return False
    parts = value.split("/")
    return (
        len(parts) == 9
        and parts[0] == ""
        and parts[1].casefold() == "subscriptions"
        and bool(parts[2])
        and parts[3].casefold() == "resourcegroups"
        and bool(parts[4])
        and parts[5].casefold() == "providers"
        and parts[6].casefold() == "microsoft.app"
        and parts[7].casefold() == kind.casefold()
        and bool(parts[8])
    )


def verify_hostnames(manifest: object, observed: object, phase: str) -> bool:
    """Verify ingress absence or public FQDNs against the bound app manifest."""
    if (
        phase not in {"private", "external"}
        or not isinstance(manifest, dict)
        or not isinstance(observed, dict)
    ):
        return False
    environment = manifest.get("environment_id")
    domain = manifest.get("environment_default_domain")
    if (
        not _resource_id(environment, "managedEnvironments")
        or not _dns_name(domain)
        or not isinstance(observed.get("environment_id"), str)
        or observed["environment_id"].casefold() != environment.casefold()
        or observed.get("environment_default_domain") != domain
    ):
        return False
    expected_apps = manifest.get("apps")
    actual_apps = observed.get("apps")
    if (
        not isinstance(expected_apps, dict)
        or not isinstance(actual_apps, dict)
        or set(expected_apps) != {"api", "web"}
        or set(actual_apps) != {"api", "web"}
    ):
        return False
    app_ids: set[str] = set()
    for key in ("api", "web"):
        expected = expected_apps[key]
        actual = actual_apps[key]
        if (
            not isinstance(expected, dict)
            or not isinstance(actual, dict)
            or set(actual) != {"id", "name", "environment_id", "ingress"}
        ):
            return False
        name, app_id = expected.get("name"), expected.get("id")
        if (
            not isinstance(name, str)
            or _APP_NAME.fullmatch(name) is None
            or "--" in name
            or not _resource_id(app_id, "containerApps")
            or app_id.split("/")[-1] != name
            or app_id.casefold() in app_ids
            or not isinstance(actual.get("id"), str)
            or actual["id"].casefold() != app_id.casefold()
            or actual.get("name") != name
            or not isinstance(actual.get("environment_id"), str)
            or actual["environment_id"].casefold() != environment.casefold()
        ):
            return False
        app_ids.add(app_id.casefold())
        public_fqdn = f"{name}.{domain}"
        if not _dns_name(public_fqdn) or expected.get("external_fqdn") != public_fqdn:
            return False
        ingress = actual["ingress"]
        if phase == "private":
            if ingress is not None:
                return False
        elif (
            not isinstance(ingress, dict)
            or set(ingress) != {"fqdn", "external"}
            or ingress["fqdn"] != public_fqdn
            or ingress["external"] is not True
        ):
            return False
    return True


def main() -> int:
    """Check a hash-bound manifest and sanitized observations from standard input."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("private", "external"))
    parser.add_argument("manifest", type=Path)
    parser.add_argument("expected_sha256")
    args = parser.parse_args()
    try:
        if _SHA256.fullmatch(args.expected_sha256) is None:
            raise ValueError("Invalid hash")
        with args.manifest.open("rb") as source:
            raw = source.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("Manifest too large")
        if hashlib.sha256(raw).hexdigest() != args.expected_sha256:
            raise ValueError("Manifest hash mismatch")
        manifest = _decode(raw)
        observed = _decode(sys.stdin.buffer.read(_MAX_BYTES + 1))
        if not verify_hostnames(manifest, observed, args.phase):
            raise ValueError("Hostname validation failed")
    except (OSError, UnicodeDecodeError, ValueError):
        print("Pilot hostname verification failed", file=sys.stderr)
        return 1
    print("Pilot hostname verification passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
