"""Exercise Graph claims-challenge sign-in without opening a browser."""

from __future__ import annotations

import base64
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "reauth_graph", ROOT / "infra/scripts/reauth_graph.py"
)
graph = importlib.util.module_from_spec(spec)
spec.loader.exec_module(graph)

TENANT = "11111111-1111-1111-1111-111111111111"
SUBSCRIPTION = "22222222-2222-2222-2222-222222222222"
TOKEN = "synthetic-token-not-a-credential"
CHALLENGE = base64.b64encode(json.dumps({"access_token": {"test": {}}}).encode()).decode()
HEADER = f'Bearer realm="", claims="{CHALLENGE}"'


@pytest.mark.parametrize(
    "header",
    [
        "",
        'Bearer claims="not-valid-base64"',
        f'Bearer claims="{base64.b64encode(b"{}").decode()}"',
        'Bearer claims="' + "a" * 16_385 + '"',
    ],
)
def test_invalid_challenges_are_rejected(header):
    with pytest.raises(graph.GraphAuthError, match="challenge"):
        graph._claims(header)


def test_claims_challenge_is_extracted_without_interpretation():
    assert graph._claims(HEADER) == CHALLENGE


def test_graph_login_uses_exact_challenge_and_verifies_new_session(monkeypatch, capsys):
    calls = []
    responses = iter([(401, HEADER), (200, "")])
    monkeypatch.setattr(graph, "_selected_user", lambda *args: "same-user")
    monkeypatch.setattr(graph, "_graph_token", lambda *args: TOKEN)
    monkeypatch.setattr(graph, "_graph_response", lambda token: next(responses))

    def run(arguments, **kwargs):
        calls.append((arguments, kwargs))
        return subprocess.CompletedProcess(arguments, 0)

    monkeypatch.setattr(graph.subprocess, "run", run)
    graph.refresh_graph_login(TENANT, SUBSCRIPTION)
    assert len(calls) == 1
    arguments = calls[0][0]
    assert arguments[:2] == ["az", "login"]
    assert arguments[arguments.index("--tenant") + 1] == TENANT
    assert arguments[arguments.index("--subscription") + 1] == SUBSCRIPTION
    assert arguments[arguments.index("--scope") + 1] == graph.GRAPH_SCOPE
    assert arguments[arguments.index("--claims-challenge") + 1] == CHALLENGE
    assert "--output" in arguments
    output = capsys.readouterr()
    assert TOKEN not in output.out + output.err
    assert CHALLENGE not in output.out + output.err
    assert "accepts" in output.out


def test_working_graph_session_does_not_open_a_browser(monkeypatch, capsys):
    monkeypatch.setattr(graph, "_selected_user", lambda *args: "same-user")
    monkeypatch.setattr(graph, "_graph_token", lambda *args: TOKEN)
    monkeypatch.setattr(graph, "_graph_response", lambda token: (200, ""))
    monkeypatch.setattr(
        graph.subprocess, "run", lambda *args, **kwargs: pytest.fail("Unexpected login")
    )
    graph.refresh_graph_login(TENANT, SUBSCRIPTION)
    assert "already accepts" in capsys.readouterr().out


@pytest.mark.parametrize("status", [302, 403, 429, 500])
def test_non_authentication_graph_errors_do_not_start_login(monkeypatch, status):
    monkeypatch.setattr(graph, "_selected_user", lambda *args: "same-user")
    monkeypatch.setattr(graph, "_graph_token", lambda *args: TOKEN)
    monkeypatch.setattr(graph, "_graph_response", lambda token: (status, HEADER))
    monkeypatch.setattr(
        graph.subprocess, "run", lambda *args, **kwargs: pytest.fail("Unexpected login")
    )
    with pytest.raises(graph.GraphAuthError, match=f"HTTP {status}"):
        graph.refresh_graph_login(TENANT, SUBSCRIPTION)


@pytest.mark.parametrize("outcome", ["login-failed", "wrong-user", "still-rejected"])
def test_login_is_not_reported_as_success_without_exact_user_and_graph_access(
    monkeypatch, outcome
):
    users = iter(["same-user", "wrong-user" if outcome == "wrong-user" else "same-user"])
    responses = iter([(401, HEADER), (401 if outcome == "still-rejected" else 200, HEADER)])
    monkeypatch.setattr(graph, "_selected_user", lambda *args: next(users))
    monkeypatch.setattr(graph, "_graph_token", lambda *args: TOKEN)
    monkeypatch.setattr(graph, "_graph_response", lambda token: next(responses))
    monkeypatch.setattr(
        graph.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, 1 if outcome == "login-failed" else 0
        ),
    )
    with pytest.raises(graph.GraphAuthError):
        graph.refresh_graph_login(TENANT, SUBSCRIPTION)


@pytest.mark.parametrize(
    "account",
    [
        {"tenantId": "other", "id": SUBSCRIPTION, "user": {"type": "user", "name": "u"}},
        {"tenantId": TENANT, "id": "other", "user": {"type": "user", "name": "u"}},
        {"tenantId": TENANT, "id": SUBSCRIPTION, "user": {"type": "servicePrincipal", "name": "u"}},
        {"tenantId": TENANT, "id": SUBSCRIPTION, "user": {"type": "user", "name": ""}},
    ],
)
def test_selected_account_must_match_exact_user_tenant_and_subscription(monkeypatch, account):
    monkeypatch.setattr(graph, "_cli_json", lambda *args: account)
    with pytest.raises(graph.GraphAuthError, match="selected Azure CLI account"):
        graph._selected_user(TENANT, SUBSCRIPTION)


def test_token_request_uses_subscription_without_conflicting_tenant(monkeypatch):
    seen = []

    def cli(arguments, description):
        seen.append(arguments)
        return {"accessToken": TOKEN}

    monkeypatch.setattr(graph, "_cli_json", cli)
    assert graph._graph_token(SUBSCRIPTION) == TOKEN
    assert "--tenant" not in seen[0]
    assert seen[0][seen[0].index("--subscription") + 1] == SUBSCRIPTION


def test_cli_failures_do_not_expose_tokens_in_errors(monkeypatch):
    monkeypatch.setattr(
        graph.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, 1, stdout=TOKEN, stderr=TOKEN
        ),
    )
    with pytest.raises(graph.GraphAuthError) as error:
        graph._cli_json(["account", "show"], "Azure CLI account check")
    assert TOKEN not in str(error.value)
    assert "Azure CLI exit 1" in str(error.value)


@pytest.mark.parametrize("token", ["", "token\ninjection", None])
def test_invalid_tokens_are_rejected_without_exposing_them(monkeypatch, token):
    monkeypatch.setattr(graph, "_cli_json", lambda *args: {"accessToken": token})
    with pytest.raises(graph.GraphAuthError, match="invalid Microsoft Graph token"):
        graph._graph_token(SUBSCRIPTION)


def test_redirects_are_not_followed():
    assert graph.NoRedirect().redirect_request(None, None, 302, "", None, "https://other.test") is None
