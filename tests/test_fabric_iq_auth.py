from __future__ import annotations

import asyncio
import json
import time
import traceback
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import urlparse

import jwt
import pytest
from azure.core.exceptions import ClientAuthenticationError
from azure.core.pipeline.transport import AsyncHttpResponse, AsyncHttpTransport
from azure.identity.aio import OnBehalfOfCredential
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from test_api_copilot_investigation import HEADERS as STATIC_HEADERS
from test_api_copilot_investigation import _context as investigation_context
from test_data_agent_mcp_client import (
    _AGENT,
    _TOOL,
    _WORKSPACE,
    _extension_server,
    _install_transport,
    _response,
    _Server,
    _task,
)

from api.app import create_app
from api.auth import (
    EntraJwtAuthenticator,
    GatewayOrDirectAuthenticator,
    ManagedIdentityGatewayAuthenticator,
    StaticTokenAuthenticator,
)
from api.fabric_iq_auth import (
    FABRIC_TOKEN_SCOPE,
    FEDERATED_ASSERTION_SCOPE,
    OBO_IDENTITY_ENV,
    FabricDelegationDenied,
    FabricDelegationUnavailable,
    create_fabric_user_delegation,
    validated_delegated_user_identity,
)
from api.rbac import Grant, Principal
from api.runtime import _gateway_grants
from api.scope import Scope
from fabric.data_agent_mcp_client import DataAgentMcpUnavailable, query_data_agent

TENANT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
API_CLIENT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
OBO_IDENTITY = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
SHARED_IDENTITY = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
USER_ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def authenticator(signing_key):
    direct = EntraJwtAuthenticator(
        tenant_id=TENANT,
        audience=f"api://{API_CLIENT}",
        grants_resolver=lambda _subject, _roles: (Grant("reader"),),
        required_user_scope=f"api://{API_CLIENT}/access_as_user",
    )
    direct.jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: SimpleNamespace(
            key=signing_key.public_key()
        )
    )
    return direct


def _headers(signing_key, **overrides):
    now = int(time.time())
    claims = {
        "aud": API_CLIENT,
        "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
        "iat": now,
        "exp": now + 300,
        "oid": USER_ID,
        "preferred_username": "reader@example.test",
        "scp": "access_as_user",
    }
    claims.update(overrides)
    token = jwt.encode(claims, signing_key, algorithm="RS256")
    return {"authorization": f"Bearer {token}"}


def _environment(**overrides):
    return {
        OBO_IDENTITY_ENV: OBO_IDENTITY,
        "AZURE_CLIENT_ID": SHARED_IDENTITY,
        **overrides,
    }


def _delegation(
    authenticator, headers, *, scope=None, environment=None, principal=None
):
    return create_fabric_user_delegation(
        headers=headers,
        authenticator=authenticator,
        principal=principal or authenticator.authenticate(headers),
        effective_scope=scope if scope is not None else Scope.unrestricted(),
        environment=environment if environment is not None else _environment(),
    )


def test_exchange_uses_api_identity_only_as_client_credential(
    monkeypatch, signing_key, authenticator
):
    calls = []
    headers = _headers(signing_key)
    user_assertion = headers["authorization"].split(" ", 1)[1]

    class Identity:
        def __init__(self, *, client_id):
            calls.append(("identity", client_id))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            calls.append(("identity_closed",))

        async def get_token(self, scope):
            calls.append(("identity_scope", scope))
            return SimpleNamespace(token="private-federated-assertion")

    class Obo:
        def __init__(
            self, *, tenant_id, client_id, user_assertion, client_assertion_func
        ):
            calls.append(
                (
                    "obo",
                    tenant_id,
                    client_id,
                    user_assertion,
                    client_assertion_func(),
                )
            )

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            calls.append(("obo_closed",))

        async def get_token(self, scope):
            calls.append(("fabric_scope", scope))
            return SimpleNamespace(token="private-fabric-user-token")

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr("api.fabric_iq_auth.OnBehalfOfCredential", Obo)
    delegation = _delegation(authenticator, headers)

    assert user_assertion not in repr(delegation)
    assert asyncio.run(delegation.get_fabric_token()) == "private-fabric-user-token"
    assert calls == [
        ("identity", OBO_IDENTITY),
        ("identity_scope", FEDERATED_ASSERTION_SCOPE),
        ("identity_closed",),
        ("obo", TENANT, API_CLIENT, user_assertion, "private-federated-assertion"),
        ("fabric_scope", FABRIC_TOKEN_SCOPE),
        ("obo_closed",),
    ]
    with pytest.raises(FabricDelegationUnavailable, match="no longer available"):
        asyncio.run(delegation.get_fabric_token())


@pytest.mark.parametrize("authorized", [True, False])
def test_installed_azure_sdk_sends_a_user_delegated_obo_request(
    monkeypatch, signing_key, authenticator, authorized
):
    headers = _headers(signing_key)
    user_assertion = headers["authorization"].split(" ", 1)[1]
    captured_requests = []
    identity_scopes = []

    class Identity:
        def __init__(self, *, client_id):
            assert client_id == OBO_IDENTITY

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, scope):
            identity_scopes.append(scope)
            return SimpleNamespace(token="synthetic-federated-client-assertion")

    class Response(AsyncHttpResponse):
        def __init__(self, request):
            super().__init__(request, None)
            self.status_code = 200 if authorized else 400
            self.headers = {"content-type": "application/json"}
            self.content_type = "application/json"
            self._body = json.dumps(
                {"access_token": "synthetic-fabric-user-token", "expires_in": 3600}
                if authorized
                else {"error": "invalid_grant", "error_description": "synthetic refusal"}
            ).encode()

        def body(self):
            return self._body

    class Transport(AsyncHttpTransport):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            await self.close()

        async def open(self):
            pass

        async def close(self):
            pass

        async def send(self, request, **_kwargs):
            captured_requests.append((request.url, dict(request.body)))
            return Response(request)

    transport = Transport()
    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr(
        "api.fabric_iq_auth.OnBehalfOfCredential",
        lambda **kwargs: OnBehalfOfCredential(**kwargs, transport=transport),
    )
    delegation = _delegation(authenticator, headers)

    if authorized:
        assert asyncio.run(delegation.get_fabric_token()) == "synthetic-fabric-user-token"
    else:
        with pytest.raises(FabricDelegationUnavailable, match="user delegation failed") as error:
            asyncio.run(delegation.get_fabric_token())
        assert "synthetic refusal" not in str(error.value)

    assert identity_scopes == [FEDERATED_ASSERTION_SCOPE]
    assert len(captured_requests) == 1
    url, body = captured_requests[0]
    assert urlparse(url).hostname == "login.microsoftonline.com"
    assert urlparse(url).path == f"/{TENANT}/oauth2/v2.0/token"
    assert body["client_id"] == API_CLIENT
    assert body["assertion"] == user_assertion
    assert body["client_assertion"] == "synthetic-federated-client-assertion"
    assert body["client_assertion_type"] == "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
    assert body["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    assert body["requested_token_use"] == "on_behalf_of"
    assert body["scope"] == FABRIC_TOKEN_SCOPE
    assert "client_secret" not in body


def test_audit_identity_comes_from_the_validated_user_without_credentials(
    signing_key, authenticator
):
    headers = _headers(signing_key)
    delegation = _delegation(authenticator, headers)
    identity = delegation.audit_identity

    assert identity.principal_subject == "reader@example.test"
    assert identity.tenant_id == TENANT
    assert identity.object_id == USER_ID
    assert headers["authorization"] not in repr(identity)
    assert "reader@example.test" not in repr(identity)

    delegation.close()
    assert delegation.audit_identity is identity


def test_record_identity_uses_the_same_validated_user_without_obo_configuration(
    signing_key, authenticator, monkeypatch
):
    monkeypatch.delenv(OBO_IDENTITY_ENV, raising=False)
    headers = _headers(signing_key)
    identity = validated_delegated_user_identity(
        headers=headers,
        authenticator=authenticator,
        principal=authenticator.authenticate(headers),
        effective_scope=Scope.unrestricted(),
    )

    assert identity.principal_subject == "reader@example.test"
    assert identity.tenant_id == TENANT
    assert identity.object_id == USER_ID
    assert headers["authorization"] not in repr(identity)


@pytest.mark.parametrize("owner_kind", ["ledger", "canonical-thread"])
def test_audit_requires_the_same_signed_user_as_the_owner(
    signing_key, authenticator, tmp_path, owner_kind
):
    from api.delegated_identity import delegated_user_fingerprint
    from operations.gold_grounding_audit import (
        GoldAuditUnavailable,
        persist_gold_audit,
    )
    from operations.investigation_thread_store import (
        InvestigationThreadStore,
        ThreadNotFound,
    )
    from operations.orchestration_contract import (
        EvidenceSnapshotV2,
        InvestigationRequest,
        SnapshotCoverage,
    )
    from operations.orchestration_service import OrchestrationService
    from operations.owner_document_paths import ledger_document_name
    from storage.onelake_documents import OneLakeDocumentStore

    original = _delegation(authenticator, _headers(signing_key))
    replacement = _delegation(
        authenticator,
        _headers(signing_key, oid="ffffffff-ffff-4fff-8fff-ffffffffffff"),
    )
    assert (
        replacement.audit_identity.principal_subject
        == original.audit_identity.principal_subject
    )
    documents = OneLakeDocumentStore(tmp_path)
    if owner_kind == "ledger":
        owner_id = "ctx-123456789abc"
        documents.create_only(
            ledger_document_name(
                owner_id,
                delegated_user_sha256=delegated_user_fingerprint(
                    original.audit_identity
                ),
            ),
            {
                "ledger_id": owner_id,
                "created_by": original.audit_identity.principal_subject,
                "delegated_user_sha256": delegated_user_fingerprint(
                    original.audit_identity
                ),
                "delegated_identity_version": 1,
                "scope": {},
            },
        )
    else:
        service = OrchestrationService(
            thread_store=InvestigationThreadStore(documents=documents)
        )
        request = InvestigationRequest(
            question="What changed?",
            requested_scope={},
            snapshot=EvidenceSnapshotV2(
                page_kind="inventory",
                page_id="inventory",
                coverage=SnapshotCoverage(
                    visible_count=0, total_count=0, complete=False
                ),
            ),
        )
        result = service.unsupported(
            request,
            principal_subject=original.audit_identity.principal_subject,
            effective_scope=Scope.unrestricted(),
            delegated_user=original.audit_identity,
        )
        owner_id = result.thread_id
        with pytest.raises(ThreadNotFound):
            service.unsupported(
                request.model_copy(update={"thread_id": owner_id}),
                principal_subject=replacement.audit_identity.principal_subject,
                effective_scope=Scope.unrestricted(),
                delegated_user=replacement.audit_identity,
            )
    args = {
        "documents": documents,
        "owner_id": owner_id,
        "effective_scope": Scope.unrestricted(),
        "generation_id": "generation-1",
        "item_version": "version-1",
        "source_observed_at": datetime.now(UTC),
        "max_owner_document_bytes": 1_000_000,
        "max_audit_document_bytes": 64_000,
        "evidence": {
            "findings": [
                {
                    "finding_id": "finding-1",
                    "resource_ids": ["/subscriptions/sub-a/resourceGroups/rg-a"],
                    "citations": [
                        {
                            "gold_table": "ontology_entities",
                            "row_key": "row-1",
                            "as_of": "2026-09-01T00:00:00Z",
                            "confidence": 0.9,
                        }
                    ],
                    "scope_ok": True,
                    "degraded": False,
                    "degraded_reason": "",
                    "summary": "example finding",
                }
            ]
        },
    }

    receipt = persist_gold_audit(delegated_user=original.audit_identity, **args)
    with pytest.raises(GoldAuditUnavailable):
        persist_gold_audit(delegated_user=replacement.audit_identity, **args)
    assert documents.list_names("gold-audit", limit=10)[0] == [
        f"gold-audit/{owner_id}/{receipt.record_id}.json"
    ]
    original.close()
    replacement.close()


@pytest.mark.parametrize(
    "scope", [Scope({"subscription": ["sub-a"]}), Scope({"environment": ["prod"]})]
)
def test_restricted_scope_is_denied_before_authentication_or_transport(
    authenticator, scope
):
    with pytest.raises(FabricDelegationDenied, match="source isolation"):
        create_fabric_user_delegation(
            headers={},
            authenticator=authenticator,
            principal=SimpleNamespace(),
            effective_scope=scope,
            environment=_environment(),
        )


def test_valid_user_cannot_delegate_a_restricted_data_agent_scope(
    signing_key, authenticator
):
    headers = _headers(signing_key)
    with pytest.raises(FabricDelegationDenied, match="source isolation"):
        _delegation(
            authenticator,
            headers,
            scope=Scope({"subscription": ["sub-a"]}),
        )


def test_scope_subclass_cannot_override_the_source_isolation_check(authenticator):
    class PretendUnrestricted(Scope):
        def is_unrestricted(self):
            return True

    with pytest.raises(FabricDelegationDenied, match="source isolation"):
        create_fabric_user_delegation(
            headers={},
            authenticator=authenticator,
            principal=SimpleNamespace(),
            effective_scope=PretendUnrestricted({"subscription": ["sub-a"]}),
            environment=_environment(),
        )


@pytest.mark.parametrize(
    "claims",
    [
        {"scp": ""},
        {"scp": None},
        {"scp": ["access_as_user"]},
        {"idtyp": "app"},
        {"idtyp": "APP"},
        {"idtyp": "unexpected"},
        {"idtyp": 123},
        {"oid": ""},
        {"oid": 123},
        {"oid": "not-an-object-id"},
        {"oid": "00000000-0000-0000-0000-000000000000"},
    ],
)
def test_app_only_and_invalid_user_assertions_are_denied(
    signing_key, authenticator, claims
):
    headers = _headers(signing_key, **claims)
    with pytest.raises(FabricDelegationDenied, match="validated delegated user"):
        _delegation(authenticator, headers)


@pytest.mark.parametrize("scope", ["other_permission", "access_as_user_extra", "ACCESS_AS_USER"])
def test_unrelated_api_scopes_cannot_be_delegated(signing_key, authenticator, scope):
    headers = _headers(signing_key, scp=scope)
    principal = authenticator.authenticate(headers)

    with pytest.raises(FabricDelegationDenied, match="validated delegated user"):
        _delegation(authenticator, headers, principal=principal)
    with pytest.raises(FabricDelegationDenied, match="validated delegated user"):
        validated_delegated_user_identity(
            headers=headers,
            authenticator=authenticator,
            principal=principal,
            effective_scope=Scope.unrestricted(),
        )


@pytest.mark.parametrize(
    "scope_name",
    ["access_as_user", "Records.Read", "Records.Read/write:1!", "a" * 120],
)
@pytest.mark.parametrize("audience", [API_CLIENT, f"api://{API_CLIENT}"])
def test_configured_api_scope_is_exactly_matched_in_multiple_scopes(
    signing_key, audience, scope_name
):
    direct = EntraJwtAuthenticator(
        tenant_id=TENANT,
        audience=audience,
        grants_resolver=lambda _subject, _roles: (Grant("reader"),),
        required_user_scope=f"api://{API_CLIENT}/{scope_name}",
    )
    direct.jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: SimpleNamespace(
            key=signing_key.public_key()
        )
    )
    headers = _headers(signing_key, scp=f"other {scope_name} another")

    delegation = _delegation(direct, headers)
    assert delegation.audit_identity.object_id == USER_ID
    delegation.close()
    assert validated_delegated_user_identity(
        headers=headers,
        authenticator=direct,
        principal=direct.authenticate(headers),
        effective_scope=Scope.unrestricted(),
    ).object_id == USER_ID


@pytest.mark.parametrize(
    "configured_scope",
    [
        f"api://{API_CLIENT}/",
        "api://other/access_as_user",
        f"api://{API_CLIENT}/.default",
        f"api://{API_CLIENT}/.private",
        f"api://{API_CLIENT}/access as user",
        f"api://{API_CLIENT}/access\nas_user",
        f"api://{API_CLIENT}/access\\user",
        f'api://{API_CLIENT}/access"user',
        f"api://{API_CLIENT}/é",
        f"api://{API_CLIENT}/" + "a" * 121,
    ],
)
def test_malformed_required_api_scope_is_rejected_at_configuration(configured_scope):
    with pytest.raises(ValueError, match="required delegated API scope is invalid"):
        EntraJwtAuthenticator(
            tenant_id=TENANT,
            audience=f"api://{API_CLIENT}",
            grants_resolver=lambda _subject, _roles: (Grant("reader"),),
            required_user_scope=configured_scope,
        )


def test_missing_api_scope_denies_delegation_but_not_ordinary_authentication(
    signing_key, authenticator
):
    authenticator.required_user_scope = None
    headers = _headers(signing_key)
    principal = authenticator.authenticate(headers)

    with pytest.raises(FabricDelegationUnavailable, match="scope is not configured"):
        _delegation(authenticator, headers, principal=principal)
    with pytest.raises(FabricDelegationUnavailable, match="scope is not configured"):
        validated_delegated_user_identity(
            headers=headers,
            authenticator=authenticator,
            principal=principal,
            effective_scope=Scope.unrestricted(),
        )


def test_principal_must_match_the_validated_user(signing_key, authenticator):
    headers = _headers(signing_key)
    principal = authenticator.authenticate(headers)
    with pytest.raises(FabricDelegationDenied, match="validated delegated user"):
        _delegation(
            authenticator, headers, principal=replace(principal, subject="other")
        )


def test_static_authenticator_cannot_delegate():
    principal = Principal(subject="local-user", grants=(Grant("reader"),))
    authenticator = StaticTokenAuthenticator({"local-token-123456789": principal})
    with pytest.raises(FabricDelegationDenied, match="Direct Entra"):
        create_fabric_user_delegation(
            headers={"authorization": "Bearer local-token-123456789"},
            authenticator=authenticator,
            principal=principal,
            effective_scope=Scope.unrestricted(),
            environment=_environment(),
        )


def test_restricted_grants_cannot_be_widened_by_the_supplied_scope(
    signing_key, authenticator
):
    authenticator.grants_resolver = lambda _subject, _roles: (
        Grant("reader", Scope({"subscription": ["sub-a"]})),
    )
    headers = _headers(signing_key)
    principal = authenticator.authenticate(headers)
    with pytest.raises(FabricDelegationDenied, match="source isolation"):
        create_fabric_user_delegation(
            headers=headers,
            authenticator=authenticator,
            principal=principal,
            effective_scope=Scope.unrestricted(),
            environment=_environment(),
        )


def test_mutable_username_grant_alone_cannot_authorize_delegation(
    signing_key, authenticator
):
    authenticator.grants_resolver = lambda subject, _roles: (
        (Grant("reader"),) if subject == "reader@example.test" else ()
    )
    headers = _headers(signing_key)
    principal = authenticator.authenticate(headers)
    with pytest.raises(FabricDelegationDenied, match="validated delegated user"):
        _delegation(authenticator, headers, principal=principal)


def test_object_id_grant_cannot_widen_restricted_scope(signing_key, authenticator):
    authenticator.grants_resolver = lambda subject, _roles: (
        (Grant("reader", Scope({"subscription": ["sub-a"]})),)
        if subject == USER_ID
        else (Grant("reader"),)
    )
    headers = _headers(signing_key)
    principal = authenticator.authenticate(headers)
    with pytest.raises(FabricDelegationDenied, match="source isolation"):
        _delegation(authenticator, headers, principal=principal)


def test_configured_username_and_object_id_grants_allow_delegation(
    monkeypatch, signing_key, authenticator
):
    grants = [{"role": "reader"}]
    monkeypatch.setenv(
        "AIOPS_API_GATEWAY_GRANTS",
        json.dumps({"reader@example.test": grants, USER_ID: grants}),
    )
    authenticator.grants_resolver = _gateway_grants()
    headers = _headers(signing_key, roles=["reader"])
    delegation = _delegation(authenticator, headers)
    delegation.close()


@pytest.mark.parametrize(
    ("roles", "allowed"),
    [
        (["admin"], False),
        (["admin", "reader"], True),
        ([], True),
    ],
)
def test_admin_username_and_object_id_reader_require_matching_asserted_role(
    monkeypatch, signing_key, authenticator, roles, allowed
):
    monkeypatch.setenv(
        "AIOPS_API_GATEWAY_GRANTS",
        json.dumps(
            {
                "reader@example.test": [{"role": "admin"}],
                USER_ID: [{"role": "reader"}],
            }
        ),
    )
    authenticator.grants_resolver = _gateway_grants()
    headers = _headers(signing_key, roles=roles)
    principal = authenticator.authenticate(headers)
    if allowed:
        delegation = _delegation(authenticator, headers, principal=principal)
        delegation.close()
    else:
        with pytest.raises(FabricDelegationDenied, match="validated delegated user"):
            _delegation(authenticator, headers, principal=principal)


def test_matching_reader_claim_does_not_widen_object_id_scope(
    monkeypatch, signing_key, authenticator
):
    monkeypatch.setenv(
        "AIOPS_API_GATEWAY_GRANTS",
        json.dumps(
            {
                "reader@example.test": [{"role": "admin"}],
                USER_ID: [
                    {
                        "role": "reader",
                        "scope": {"subscription": ["sub-a"]},
                    }
                ],
            }
        ),
    )
    authenticator.grants_resolver = _gateway_grants()
    headers = _headers(signing_key, roles=["admin", "reader"])
    principal = authenticator.authenticate(headers)
    with pytest.raises(FabricDelegationDenied, match="source isolation"):
        _delegation(authenticator, headers, principal=principal)


def test_explicit_user_identity_type_is_accepted(signing_key, authenticator):
    delegation = _delegation(authenticator, _headers(signing_key, idtyp="USER"))
    delegation.close()


def test_gateway_workload_never_reuses_an_unvalidated_bearer(
    signing_key, authenticator
):
    headers = {
        **_headers(signing_key),
        "x-aiops-workload-authorization": "Bearer synthetic-workload-token",
    }
    gateway = ManagedIdentityGatewayAuthenticator(
        verifier=SimpleNamespace(verify=lambda _headers: None),
        grants_resolver=lambda _subject, _roles: (Grant("reader"),),
    )
    combined = GatewayOrDirectAuthenticator(gateway=gateway, direct=authenticator)
    principal = authenticator.authenticate(headers)
    with pytest.raises(FabricDelegationDenied, match="Gateway requests"):
        create_fabric_user_delegation(
            headers=headers,
            authenticator=combined,
            principal=principal,
            effective_scope=Scope.unrestricted(),
            environment=_environment(),
        )


def test_composite_direct_authenticator_can_delegate(signing_key, authenticator):
    headers = _headers(signing_key)
    gateway = ManagedIdentityGatewayAuthenticator(
        verifier=SimpleNamespace(verify=lambda _headers: None),
        grants_resolver=lambda _subject, _roles: (Grant("reader"),),
    )
    combined = GatewayOrDirectAuthenticator(gateway=gateway, direct=authenticator)
    delegation = create_fabric_user_delegation(
        headers=headers,
        authenticator=combined,
        principal=combined.authenticate(headers),
        effective_scope=Scope.unrestricted(),
        environment=_environment(),
    )
    delegation.close()
    with pytest.raises(FabricDelegationUnavailable, match="no longer available"):
        asyncio.run(delegation.get_fabric_token())


@pytest.mark.parametrize(
    "env",
    [
        {},
        _environment(**{OBO_IDENTITY_ENV: "not-a-guid"}),
        _environment(**{OBO_IDENTITY_ENV: "00000000-0000-0000-0000-000000000000"}),
        _environment(**{OBO_IDENTITY_ENV: SHARED_IDENTITY}),
        _environment(AZURE_CLIENT_ID="invalid-shared-identity"),
        _environment(AZURE_CLIENT_ID="00000000-0000-0000-0000-000000000000"),
    ],
)
def test_missing_invalid_or_shared_confidential_identity_is_refused(
    signing_key, authenticator, env
):
    with pytest.raises(FabricDelegationUnavailable):
        _delegation(authenticator, _headers(signing_key), environment=env)


def test_forged_assertion_cannot_be_substituted_after_authentication(
    signing_key, authenticator
):
    valid_headers = _headers(signing_key)
    principal = authenticator.authenticate(valid_headers)
    attacker_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged_headers = _headers(attacker_key)
    with pytest.raises(FabricDelegationDenied, match="validated delegated user"):
        _delegation(authenticator, forged_headers, principal=principal)


def test_exchange_failure_is_sanitized_and_credential_is_closed(
    monkeypatch, signing_key, authenticator
):
    closed = []

    class Identity:
        def __init__(self, *, client_id):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            closed.append(True)

        async def get_token(self, _scope):
            raise ClientAuthenticationError(message="private-provider-token")

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    delegation = _delegation(authenticator, _headers(signing_key))
    with pytest.raises(
        FabricDelegationUnavailable, match="user delegation failed"
    ) as exc:
        asyncio.run(delegation.get_fabric_token())
    assert "private-provider-token" not in "".join(
        traceback.format_exception(exc.value)
    )
    assert closed == [True]


def test_exchange_cancellation_closes_identity_and_discards_assertion(
    monkeypatch, signing_key, authenticator
):
    closed = []

    class Identity:
        def __init__(self, *, client_id):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            closed.append(True)

        async def get_token(self, _scope):
            raise asyncio.CancelledError

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    delegation = _delegation(authenticator, _headers(signing_key))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(delegation.get_fabric_token())
    assert closed == [True]
    with pytest.raises(FabricDelegationUnavailable, match="no longer available"):
        asyncio.run(delegation.get_fabric_token())


def test_delegation_cannot_be_consumed_by_two_concurrent_tasks(
    monkeypatch, signing_key, authenticator
):
    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()

        class Identity:
            def __init__(self, *, client_id):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                pass

            async def get_token(self, _scope):
                entered.set()
                await release.wait()
                return SimpleNamespace(token="federated-assertion")

        class Obo:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                pass

            async def get_token(self, _scope):
                return SimpleNamespace(token="fabric-user-token")

        monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
        monkeypatch.setattr("api.fabric_iq_auth.OnBehalfOfCredential", Obo)
        delegation = _delegation(authenticator, _headers(signing_key))
        first = asyncio.create_task(delegation.get_fabric_token())
        await entered.wait()
        with pytest.raises(FabricDelegationUnavailable, match="no longer available"):
            await delegation.get_fabric_token()
        release.set()
        assert await first == "fabric-user-token"

    asyncio.run(run())


def test_validated_user_delegation_reaches_mcp_without_forwarding_api_token(
    monkeypatch, signing_key, authenticator
):
    headers = _headers(signing_key)
    assertion = headers["authorization"].split(" ", 1)[1]
    captured = []

    class Identity:
        def __init__(self, *, client_id):
            assert client_id == OBO_IDENTITY

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, scope):
            assert scope == FEDERATED_ASSERTION_SCOPE
            return SimpleNamespace(token="federated-assertion")

    class Obo:
        def __init__(
            self, *, tenant_id, client_id, user_assertion, client_assertion_func
        ):
            captured.append(
                (tenant_id, client_id, user_assertion, client_assertion_func())
            )

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, scope):
            assert scope == FABRIC_TOKEN_SCOPE
            return SimpleNamespace(token="fabric.delegated-user-token")

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr("api.fabric_iq_auth.OnBehalfOfCredential", Obo)
    for name in (
        "FABRIC_WORKSPACE_ID",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME",
    ):
        monkeypatch.delenv(name, raising=False)
    server = _extension_server()
    tool_result = server.call_result
    server.call_result = _task("working", initial=True, pollIntervalMs=0)
    server.overrides["tasks/get"] = lambda _request, payload: _response(
        payload["id"], _task("completed", result=tool_result)
    )
    _install_transport(monkeypatch, server)
    delegation = _delegation(authenticator, headers)

    result = asyncio.run(
        query_data_agent(
            workspace_id=_WORKSPACE,
            data_agent_id=_AGENT,
            tool_name=_TOOL,
            question="What changed?",
            delegation=delegation,
            effective_scope=Scope.unrestricted(),
        )
    )

    assert result == tool_result
    assert any(call["method"] == "tasks/get" for call in server.calls)
    assert captured == [(TENANT, API_CLIENT, assertion, "federated-assertion")]
    assert all(
        call["headers"]["authorization"] == "Bearer fabric.delegated-user-token"
        for call in server.calls
    )
    assert all(assertion not in str(call) for call in server.calls)


def test_obo_failure_does_not_contact_mcp_or_leak_provider_error(
    monkeypatch, signing_key, authenticator
):
    class Identity:
        def __init__(self, *, client_id):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, _scope):
            raise ClientAuthenticationError(message="private-provider-token")

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    for name in (
        "FABRIC_WORKSPACE_ID",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME",
    ):
        monkeypatch.delenv(name, raising=False)
    server = _Server()
    _install_transport(monkeypatch, server)
    delegation = _delegation(authenticator, _headers(signing_key))
    with pytest.raises(
        DataAgentMcpUnavailable, match="delegation is unavailable"
    ) as exc:
        asyncio.run(
            query_data_agent(
                workspace_id=_WORKSPACE,
                data_agent_id=_AGENT,
                tool_name=_TOOL,
                question="What changed?",
                delegation=delegation,
                effective_scope=Scope.unrestricted(),
            )
        )
    assert not server.calls
    assert "private-provider-token" not in "".join(
        traceback.format_exception(exc.value)
    )


@pytest.mark.parametrize(
    "caller", ["direct_user", "app_only", "restricted_user", "static", "gateway"]
)
def test_canonical_route_never_uses_unadmitted_data_agent(
    tmp_path, monkeypatch, signing_key, authenticator, caller: str
) -> None:
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "canonical")
    monkeypatch.setenv("AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", OBO_IDENTITY)
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _AGENT)

    def forbidden(*_args, **_kwargs):
        pytest.fail(
            "unadmitted Data Agent execution must not obtain credentials or call Fabric"
        )

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", forbidden)
    monkeypatch.setattr("api.fabric_iq_auth.OnBehalfOfCredential", forbidden)
    monkeypatch.setattr("fabric.data_agent_mcp_client.httpx.AsyncClient", forbidden)
    context = investigation_context(tmp_path, None)
    if caller == "static":
        headers = STATIC_HEADERS
    elif caller == "gateway":
        context.authenticator = ManagedIdentityGatewayAuthenticator(
            verifier=SimpleNamespace(verify=lambda _headers: None),
            grants_resolver=lambda _subject, _roles: (Grant("reader"),),
        )
        headers = {
            "x-aiops-workload-authorization": "Bearer synthetic-workload-token",
            "x-ms-client-principal-name": "reader@example.test",
        }
    else:
        if caller == "restricted_user":
            authenticator.grants_resolver = lambda _subject, _roles: (
                Grant("reader", Scope.from_mapping({"subscription": ["sub-a"]})),
            )
        context.authenticator = authenticator
        headers = (
            _headers(signing_key, scp=None, idtyp="app")
            if caller == "app_only"
            else _headers(signing_key)
        )

    client = TestClient(create_app(context), raise_server_exceptions=False)
    body = {
        "question": "Tell me about Retail Banking",
        "tool": "business_service_context",
        "tool_arguments": {"name": "Retail Banking"},
    }
    monkeypatch.setenv("AIOPS_ENABLE_DATA_AGENT_GROUNDING", "false")
    baseline = client.post(
        "/api/v1/copilot/investigate?subscription=sub-a", json=body, headers=headers
    )
    monkeypatch.setenv("AIOPS_ENABLE_DATA_AGENT_GROUNDING", "true")
    flagged = client.post(
        "/api/v1/copilot/investigate?subscription=sub-a", json=body, headers=headers
    )

    assert baseline.status_code == flagged.status_code == 200
    baseline_data, flagged_data = baseline.json()["data"], flagged.json()["data"]
    assert baseline_data["tool_calls"]
    assert [
        (call["tool"], call["status"], call["data"])
        for call in flagged_data["tool_calls"]
    ] == [
        (call["tool"], call["status"], call["data"])
        for call in baseline_data["tool_calls"]
    ]
    assert flagged_data["fact_status"] == baseline_data["fact_status"]
    assert any("admission and audit" in warning for warning in flagged_data["warnings"])
    assert any(
        "admission and audit" in warning for warning in flagged.json()["warnings"]
    )
    assert not any(
        "admission and audit" in warning for warning in baseline_data["warnings"]
    )
    assert "gold_grounding" not in json.dumps(flagged.json())
