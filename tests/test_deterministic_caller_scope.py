"""Snapshot routes must reject evidence outside the effective caller scope."""

from __future__ import annotations

import pytest

from api.errors import ApiError, ErrorCode
from api.rbac import Grant, Principal
from api.routers import copilot, mcp
from api.scope import Scope


@pytest.mark.parametrize(
    ("router", "request_type", "route", "error_code"),
    [
        (copilot, copilot.ContextInvestigationRequest, copilot.investigate_context,
         ErrorCode.INVALID_REQUEST),
        (mcp, mcp.SnapshotRequest, mcp.submit_snapshot, ErrorCode.FORBIDDEN),
    ],
)
@pytest.mark.parametrize("violation", ["declared", "selected", "evidence"])
def test_snapshot_routes_reject_out_of_scope_input_before_dispatch(
    monkeypatch, router, request_type, route, error_code, violation
):
    scope = Scope.from_mapping({"subscription": ["sub-1"]})
    principal = Principal(subject="reader@example.test", grants=(Grant("reader", scope),))
    snapshot = {
        "page_kind": "network",
        "page_id": "network",
        "question": "Check network topology",
        "scope": {"declared": {"subscription": ["sub-1"]}},
    }
    resource_id = (
        "/subscriptions/sub-2/resourceGroups/rg/providers/"
        "Microsoft.Network/virtualNetworks/vnet"
    )
    if violation == "declared":
        snapshot["scope"] = {"declared": {"subscription": ["sub-1", "sub-2"]}}
    elif violation == "selected":
        snapshot["selected_resources"] = [{
            "resource_id": resource_id,
            "resource_type": "Microsoft.Network/virtualNetworks",
        }]
    else:
        snapshot["evidence"] = [{
            "evidence_id": "e1", "section": "network", "resource_id": resource_id,
        }]

    def forbidden(*_args, **_kwargs):
        pytest.fail("out-of-scope snapshots must not be dispatched or stored")

    monkeypatch.setattr(router, "run_context_investigation", forbidden)
    monkeypatch.setattr(router, "ledger_store", forbidden)
    if router is copilot:
        monkeypatch.setattr(copilot, "_run_context_via_canonical", forbidden)

    with pytest.raises(ApiError) as exc:
        route(
            request_type(snapshot=snapshot),
            context=object(),
            scope=scope,
            principal=principal,
        )

    assert exc.value.code == error_code
    assert "scope" in exc.value.message
