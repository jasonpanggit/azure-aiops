"""Canonical offline pilot ingress target; this is not authorization."""

from __future__ import annotations

import re
from dataclasses import dataclass

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_APP_ID = re.compile(
    rf"/subscriptions/({_UUID})/resourceGroups/([A-Za-z0-9_.()-]+)/"
    r"providers/Microsoft\.App/containerApps/([a-z][a-z0-9-]{0,30}[a-z0-9])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AppTarget:
    """One exact target derived from a manifest, without implying approval."""

    resource_id: str
    environment_id: str
    location: str
    public_fqdn: str
    port: int

    def __post_init__(self) -> None:
        match = _APP_ID.fullmatch(self.resource_id)
        if (
            match is None
            or "--" in match[3]
            or match[2] in {".", ".."}
            or re.fullmatch(r"[a-z0-9]+", self.location) is None
            or not self.environment_id.casefold().startswith(
                f"/subscriptions/{match[1]}/resourcegroups/".casefold()
            )
            or re.fullmatch(
                rf"/subscriptions/{_UUID}/resourceGroups/[A-Za-z0-9_.()-]+/"
                r"providers/Microsoft\.App/managedEnvironments/[A-Za-z0-9_-]+",
                self.environment_id,
                re.IGNORECASE,
            ) is None
            or self.environment_id.split("/")[4] in {".", ".."}
            or len(self.public_fqdn) > 253
            or not self.public_fqdn.startswith(f"{match[3]}.")
            or any(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is None
                for label in self.public_fqdn.split(".")
            )
            or type(self.port) is not int
            or not 1 <= self.port <= 65535
        ):
            raise ValueError("Invalid pilot ingress target")
