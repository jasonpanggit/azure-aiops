"""Parse an offline ingress control manifest, not a hostname audit manifest.

Control targets require an explicit location and port for each app. Hash
binding and internal consistency do not establish authorization or live state.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Literal

from infra.data_agent_pilot.ingress_target import AppTarget
from scripts.audit_data_agent_pilot_hostnames import verify_hostnames

_MAX_BYTES = 65536
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate manifest key")
        result[key] = value
    return result


@dataclass(frozen=True)
class BoundManifest:
    """Targets derived from the exact supplied bytes, not proof of approval."""

    sha256: str
    api: AppTarget
    web: AppTarget

    def target(self, name: Literal["api", "web"]) -> AppTarget:
        """Return one of the two exact manifest-bound targets."""
        if name == "api":
            return self.api
        if name == "web":
            return self.web
        raise ValueError("Invalid pilot app name")


def parse_manifest(raw: bytes, expected_sha256: str) -> BoundManifest:
    """Validate manifest structure and exact hash without reading or contacting Azure."""
    if (
        not isinstance(raw, bytes)
        or len(raw) > _MAX_BYTES
        or not isinstance(expected_sha256, str)
        or _SHA256.fullmatch(expected_sha256) is None
    ):
        raise ValueError("Invalid pilot ingress manifest")
    digest = hashlib.sha256(raw).hexdigest()
    if not hmac.compare_digest(digest, expected_sha256):
        raise ValueError("Pilot ingress manifest hash mismatch")
    try:
        manifest = json.loads(raw, object_pairs_hook=_unique_pairs)
        if (
            not isinstance(manifest, dict)
            or set(manifest) != {"environment_id", "environment_default_domain", "location", "apps"}
            or not isinstance(manifest["apps"], dict)
            or set(manifest["apps"]) != {"api", "web"}
            or not isinstance(manifest["location"], str)
        ):
            raise ValueError("Invalid manifest structure")
        apps = manifest["apps"]
        for app in apps.values():
            if not isinstance(app, dict) or set(app) != {"id", "name", "external_fqdn", "target_port"}:
                raise ValueError("Invalid app manifest")
        # These synthetic observations check manifest consistency only.
        observations = {
            "environment": {
                "id": manifest["environment_id"],
                "properties": {"defaultDomain": manifest["environment_default_domain"]},
            },
            "apps": {
                name: {
                    "id": app["id"],
                    "name": app["name"],
                    "properties": {
                        "environmentId": manifest["environment_id"],
                        "configuration": {"ingress": None},
                    },
                }
                for name, app in apps.items()
            },
        }
        if not verify_hostnames(manifest, observations, "absent"):
            raise ValueError("Invalid manifest hostnames")
        targets = {
            name: AppTarget(
                resource_id=app["id"],
                environment_id=manifest["environment_id"],
                location=manifest["location"],
                public_fqdn=app["external_fqdn"],
                port=app["target_port"],
            )
            for name, app in apps.items()
        }
        return BoundManifest(digest, targets["api"], targets["web"])
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError(
            "Invalid pilot ingress manifest: control schema requires location and target_port "
            "for each app"
        ) from None
