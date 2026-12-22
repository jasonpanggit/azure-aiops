"""Refresh an Azure CLI user session for a Microsoft Graph claims challenge."""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any
from uuid import UUID

GRAPH_ME = "https://graph.microsoft.com/v1.0/me?$select=id"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"
CLAIMS_PATTERN = re.compile(r'\bclaims="([A-Za-z0-9+/_=-]+)"')


class GraphAuthError(RuntimeError):
    """The CLI session cannot safely complete the requested Graph sign-in."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Do not forward an Azure CLI bearer token to a redirected endpoint."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def _cli_json(arguments: list[str], description: str) -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["az", *arguments, "--output", "json", "--only-show-errors"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GraphAuthError(f"{description} could not run") from error
    if result.returncode:
        raise GraphAuthError(f"{description} failed (Azure CLI exit {result.returncode})")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise GraphAuthError(f"{description} returned invalid JSON") from error
    if not isinstance(payload, dict):
        raise GraphAuthError(f"{description} returned an invalid response")
    return payload


def _selected_user(tenant: str, subscription: str) -> str:
    account = _cli_json(["account", "show"], "Azure CLI account check")
    user = account.get("user")
    if (
        not isinstance(account.get("tenantId"), str)
        or account["tenantId"].casefold() != tenant
        or not isinstance(account.get("id"), str)
        or account["id"].casefold() != subscription
        or not isinstance(user, dict)
        or user.get("type") != "user"
        or not isinstance(user.get("name"), str)
        or not user["name"]
    ):
        raise GraphAuthError(
            "The selected Azure CLI account must be a user in the requested tenant and subscription"
        )
    return user["name"].casefold()


def _graph_token(subscription: str) -> str:
    payload = _cli_json(
        [
            "account", "get-access-token", "--subscription", subscription,
            "--resource-type", "ms-graph",
        ],
        "Microsoft Graph token request",
    )
    token = payload.get("accessToken")
    if (
        not isinstance(token, str)
        or not token
        or len(token) > 262_144
        or any(ord(char) < 33 or ord(char) > 126 for char in token)
    ):
        raise GraphAuthError("Azure CLI returned an invalid Microsoft Graph token")
    return token


def _graph_response(token: str) -> tuple[int, str]:
    request = urllib.request.Request(GRAPH_ME, headers={"Authorization": f"Bearer {token}"})
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(request, timeout=15) as response:
            return response.status, response.headers.get("WWW-Authenticate", "")
    except urllib.error.HTTPError as error:
        try:
            return error.code, error.headers.get("WWW-Authenticate", "") if error.headers else ""
        finally:
            error.close()
    except (urllib.error.URLError, OSError) as error:
        raise GraphAuthError("Microsoft Graph request could not be completed") from error


def _claims(header: str) -> str:
    match = CLAIMS_PATTERN.search(header)
    if not match or len(match.group(1)) > 16_384:
        raise GraphAuthError("Microsoft Graph did not return a usable claims challenge")
    value = match.group(1)
    try:
        decoded = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        claims = json.loads(decoded)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise GraphAuthError("Microsoft Graph returned an invalid claims challenge") from error
    if not isinstance(claims, dict) or not isinstance(claims.get("access_token"), dict):
        raise GraphAuthError("Microsoft Graph returned an invalid claims challenge")
    return value


def refresh_graph_login(tenant: str, subscription: str) -> None:
    """Use the returned Graph challenge without logging out or clearing Azure credentials."""
    try:
        tenant = str(UUID(tenant))
        subscription = str(UUID(subscription))
    except ValueError as error:
        raise GraphAuthError("Tenant and subscription must be UUIDs") from error
    user = _selected_user(tenant, subscription)
    status, header = _graph_response(_graph_token(subscription))
    if status == 200:
        print("Microsoft Graph already accepts the selected Azure CLI user.")
        return
    if status != 401:
        raise GraphAuthError(f"Microsoft Graph returned HTTP {status}, not a sign-in challenge")
    challenge = _claims(header)
    print("Complete the Azure CLI sign-in in your browser.", flush=True)
    try:
        result = subprocess.run(
            [
                "az", "login", "--tenant", tenant, "--subscription", subscription,
                "--scope", GRAPH_SCOPE, "--claims-challenge", challenge,
                "--output", "none", "--only-show-errors",
            ],
            check=False,
        )
    except OSError as error:
        raise GraphAuthError("Azure CLI sign-in could not start") from error
    if result.returncode:
        raise GraphAuthError(f"Azure CLI sign-in failed (exit {result.returncode})")
    if _selected_user(tenant, subscription) != user:
        raise GraphAuthError("Azure CLI selected a different user during sign-in")
    status, _ = _graph_response(_graph_token(subscription))
    if status != 200:
        raise GraphAuthError(f"Microsoft Graph still rejects the CLI session (HTTP {status})")
    print("Microsoft Graph accepts the selected Azure CLI user.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--subscription", required=True)
    args = parser.parse_args(argv)
    try:
        refresh_graph_login(args.tenant, args.subscription)
    except GraphAuthError as error:
        print(f"reauth-graph: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
