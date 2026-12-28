"""Synthetic deployment identifiers for tests; never real tenant or subscription IDs."""

from __future__ import annotations

from collections.abc import Mapping

TENANT_ID = "00000000-0000-0000-0000-0000000000a1"
SUBSCRIPTION_ID = "00000000-0000-0000-0000-0000000000b2"
DEPLOYMENT_ENV: Mapping[str, str] = {
    "AIOPS_DEPLOYMENT_TENANT_ID": TENANT_ID,
    "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": SUBSCRIPTION_ID,
}
