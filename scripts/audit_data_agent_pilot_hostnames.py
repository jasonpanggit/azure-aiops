"""Compare offline pilot hostname metadata; this does not authorize deployment.

Provide a hash-bound manifest file and sanitized observed metadata on stdin.
See docs/data-agent-pilot-hostname-audit.md for the input contract.
This only checks supplied metadata, not reachability, live state or security.
The absent phase requires no ingress; external checks the app ingress setting.
"""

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
    """Compare supplied ingress metadata, without asserting live state or approval."""
    if (
        phase not in {"absent", "external"}
        or not isinstance(manifest, dict)
        or not isinstance(observed, dict)
    ):
        return False
    environment = manifest.get("environment_id")
    domain = manifest.get("environment_default_domain")
    observed_environment = observed.get("environment")
    if not isinstance(observed_environment, dict):
        return False
    environment_properties = observed_environment.get("properties")
    if (
        not _resource_id(environment, "managedEnvironments")
        or not _dns_name(domain)
        or not isinstance(observed_environment.get("id"), str)
        or observed_environment["id"].casefold() != environment.casefold()
        or not isinstance(environment_properties, dict)
        or environment_properties.get("defaultDomain") != domain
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
        ):
            return False
        properties = actual.get("properties")
        if not isinstance(properties, dict):
            return False
        environment_ids = [
            properties[key] for key in ("environmentId", "managedEnvironmentId")
            if key in properties
        ]
        configuration = properties.get("configuration")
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
            or not environment_ids
            or any(
                not isinstance(value, str) or value.casefold() != environment.casefold()
                for value in environment_ids
            )
            or not isinstance(configuration, dict)
        ):
            return False
        app_ids.add(app_id.casefold())
        expected_fqdn = f"{name}.{domain}"
        if not _dns_name(expected_fqdn) or expected.get("external_fqdn") != expected_fqdn:
            return False
        ingress = configuration.get("ingress")
        if phase == "absent":
            if ingress is not None:
                return False
        elif (
            not isinstance(ingress, dict)
            or ingress.get("fqdn") != expected_fqdn
            or ingress.get("external") is not True
        ):
            return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("absent", "external"))
    parser.add_argument("manifest", type=Path)
    parser.add_argument("expected_sha256")
    args = parser.parse_args()
    try:
        if _SHA256.fullmatch(args.expected_sha256) is None:
            raise ValueError("Invalid hash")
        with args.manifest.open("rb") as source:
            raw = source.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES or hashlib.sha256(raw).hexdigest() != args.expected_sha256:
            raise ValueError("Manifest hash mismatch or input too large")
        manifest = _decode(raw)
        observed = _decode(sys.stdin.buffer.read(_MAX_BYTES + 1))
        if not verify_hostnames(manifest, observed, args.phase):
            raise ValueError("Hostname validation failed")
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        print("Pilot hostname metadata audit failed", file=sys.stderr)
        return 1
    print("Metadata consistent; no reachability, live-state, security or deployment claim.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
