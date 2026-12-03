"""Contract tests for the inventory publication Job trigger and status routes."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import ANY, patch

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.inventory_publication_job import InventoryPublicationJobStartRejected
from api.rbac import Authorizer, Grant, Principal
from api.telemetry import ApiTelemetry
from intelligence.inventory import InventoryService
from onboarding.service import SubscriptionOnboardingService
from storage.locking import RunLockContended
from storage.onelake_documents import OneLakeDocumentStore

FIXTURE = Path(__file__).parent / "fixtures" / "mock_inventory_arg.json"
SECRET = "trigger-secret-0123456789"
SUBSCRIPTION = "11111111-1111-1111-1111-111111111111"
JOB_ID = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg/"
    "providers/Microsoft.App/jobs/inventory-publication"
)
EXECUTION = "inventory-publication-12345"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("AIOPS_REFRESH_TRIGGER_SECRET", SECRET)
    monkeypatch.setenv("AIOPS_INVENTORY_PUBLICATION_JOB_ID", JOB_ID)
    monkeypatch.setenv("AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", SUBSCRIPTION)
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path / "aiops"))
    monkeypatch.setenv(
        "AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID", "33333333-3333-3333-3333-333333333333"
    )
    monkeypatch.delenv("AIOPS_CONNECTION_HOME", raising=False)
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator(
            {
                "unused-token-0123456789": Principal(
                    subject="unused", grants=(Grant("reader"),)
                )
            }
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        inventory_provider=lambda: InventoryService(payload),
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def _auth(secret: str = SECRET) -> dict[str, str]:
    return {"x-aiops-trigger-secret": secret}


def test_refresh_requires_trigger_secret(client: TestClient) -> None:
    response = client.post("/api/v1/inventory/refresh")
    assert response.status_code == 401


def test_refresh_rejects_wrong_trigger_secret(client: TestClient) -> None:
    response = client.post("/api/v1/inventory/refresh", headers=_auth("wrong-secret"))
    assert response.status_code == 401


def test_refresh_returns_provider_unavailable_when_secret_unconfigured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AIOPS_REFRESH_TRIGGER_SECRET", raising=False)
    response = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "provider_unavailable"


def test_refresh_returns_provider_unavailable_when_job_unconfigured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AIOPS_INVENTORY_PUBLICATION_JOB_ID", raising=False)
    response = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "provider_unavailable"


@pytest.mark.parametrize(
    "name",
    ["AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", "AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID"],
)
def test_refresh_rejects_missing_job_setup_binding(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delenv(name)
    response = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert response.status_code == 503


def test_refresh_returns_execution_identity_from_arm(client: TestClient) -> None:

    def start_job(_job_id: str, *, subscription_id: str, before_start, on_operation):
        before_start()
        return {"status": "running", "execution": EXECUTION}

    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        side_effect=start_job,
    ) as start:
        response = client.post("/api/v1/inventory/refresh", headers=_auth())

    assert response.status_code == 202
    assert response.json()["run_id"] == f"refresh-{EXECUTION}"
    assert response.json()["execution"] == EXECUTION
    assert response.json()["status"] == "running"
    assert response.json()["adopted_existing_run"] is False
    start.assert_called_once_with(
        JOB_ID,
        subscription_id=SUBSCRIPTION,
        before_start=ANY,
        on_operation=ANY,
    )


def test_refresh_adopts_an_existing_execution(client: TestClient) -> None:
    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        return_value={
            "status": "running",
            "execution": EXECUTION,
            "adopted_existing_run": "true",
        },
    ):
        response = client.post("/api/v1/inventory/refresh", headers=_auth())

    assert response.status_code == 200
    assert response.json()["run_id"] == f"refresh-{EXECUTION}"
    assert response.json()["adopted_existing_run"] is True


def test_refresh_rejects_a_concurrent_dispatch_lease(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class ContendedLock:
        def __init__(self, *_args, **_kwargs):
            pass

        def __enter__(self):
            raise RunLockContended("private OneLake root")

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr("api.routers.inventory.RunLock", ContendedLock)
    response = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"
    assert "private OneLake root" not in response.text


def test_refresh_requires_a_shared_dispatch_root(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AIOPS_HOME", raising=False)
    response = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "provider_unavailable"


def test_refresh_reports_start_failure_without_provider_details(
    client: TestClient,
) -> None:

    def fail_after_start_intent(_job_id: str, *, before_start, **_kwargs):
        before_start()
        raise RuntimeError("sensitive-provider-detail")

    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        side_effect=fail_after_start_intent,
    ):
        response = client.post("/api/v1/inventory/refresh", headers=_auth())

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"
    assert "sensitive-provider-detail" not in response.text


def test_refresh_does_not_retry_an_unresolved_start(client: TestClient) -> None:

    def uncertain_start(_job_id: str, *, before_start, **_kwargs):
        before_start()
        raise RuntimeError("start outcome is uncertain")

    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        side_effect=uncertain_start,
    ):
        first = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert first.status_code == 502

    state = OneLakeDocumentStore(os.environ["AIOPS_HOME"]).read_snapshot(
        "state/inventory-dispatch.json"
    )
    assert state.payload["phase"] == "starting"

    with (
        patch("api.inventory_publication_job.start_inventory_publication_job") as start,
    ):
        retry = client.post("/api/v1/inventory/refresh", headers=_auth())

    assert retry.status_code == 409
    assert retry.json()["error"]["code"] == "conflict"
    start.assert_not_called()


def test_refresh_does_not_infer_start_from_unrelated_scheduled_execution(
    client: TestClient,
) -> None:
    def uncertain_start(_job_id: str, *, before_start, **_kwargs):
        before_start()
        raise RuntimeError("start outcome is uncertain")

    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        side_effect=uncertain_start,
    ):
        assert (
            client.post("/api/v1/inventory/refresh", headers=_auth()).status_code == 502
        )

    with (
        patch("api.inventory_publication_job.start_inventory_publication_job") as start,
        patch(
            "api.inventory_publication_job.get_latest_inventory_publication_execution"
        ) as latest,
    ):
        retry = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert retry.status_code == 409
    start.assert_not_called()
    latest.assert_not_called()


def test_refresh_reconciles_a_persisted_start_operation(client: TestClient) -> None:
    location = (
        f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/operations/123"
    )

    def uncertain_start(_job_id: str, *, before_start, **_kwargs):
        before_start()
        _kwargs["on_operation"](location)
        raise RuntimeError("start outcome is uncertain")

    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        side_effect=uncertain_start,
    ):
        first = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert first.status_code == 502

    with (
        patch(
            "api.inventory_publication_job.get_inventory_publication_start_operation",
            return_value=EXECUTION,
        ) as operation,
        patch(
            "api.inventory_publication_job.get_inventory_publication_execution",
            return_value={
                "execution": EXECUTION,
                "status": "Running",
                "started_at": "2026-11-17T02:00:00Z",
            },
        ),
        patch("api.inventory_publication_job.start_inventory_publication_job") as start,
    ):
        retry = client.post("/api/v1/inventory/refresh", headers=_auth())

    assert retry.status_code == 200
    assert retry.json()["run_id"] == f"refresh-{EXECUTION}"
    assert retry.json()["adopted_existing_run"] is True
    operation.assert_called_once_with(JOB_ID, location, subscription_id=SUBSCRIPTION)
    start.assert_not_called()


@pytest.mark.parametrize("arm_status", ["Running", "Succeeded", "Failed"])
def test_refresh_waits_for_execution_visibility_after_operation_recovery(
    client: TestClient, arm_status: str,
) -> None:
    location = (
        f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/operations/123"
    )
    documents = OneLakeDocumentStore(os.environ["AIOPS_HOME"])
    documents.create_only(
        "state/inventory-dispatch.json",
        {
            "phase": "operation",
            "job_id": JOB_ID,
            "started_at": "2026-11-17T02:00:00Z",
            "operation": location,
        },
    )
    with (
        patch(
            "api.inventory_publication_job.get_inventory_publication_start_operation",
            return_value=EXECUTION,
        ) as operation,
        patch(
            "api.inventory_publication_job.get_inventory_publication_execution",
            side_effect=[None, {"execution": EXECUTION, "status": arm_status}],
        ),
        patch("api.inventory_publication_job.start_inventory_publication_job") as start,
    ):
        missing = client.post("/api/v1/inventory/refresh", headers=_auth())
        assert missing.status_code == 409
        state = documents.read_snapshot("state/inventory-dispatch.json").payload
        assert state["phase"] == "resolving"
        assert state["execution"] == EXECUTION
        visible = client.post("/api/v1/inventory/refresh", headers=_auth())

    assert visible.status_code == 200
    assert visible.json()["execution"] == EXECUTION
    assert visible.json()["status"] == {
        "Running": "running", "Succeeded": "succeeded", "Failed": "failed"
    }[arm_status]
    assert visible.json()["adopted_existing_run"] is True
    operation.assert_called_once_with(JOB_ID, location, subscription_id=SUBSCRIPTION)
    start.assert_not_called()


def test_refresh_does_not_restart_a_pending_start_operation(client: TestClient) -> None:
    location = (
        f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/operations/123"
    )

    def interrupted_start(_job_id: str, *, before_start, on_operation, **_kwargs):
        before_start()
        on_operation(location)
        raise RuntimeError("interrupted")

    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        side_effect=interrupted_start,
    ):
        assert (
            client.post("/api/v1/inventory/refresh", headers=_auth()).status_code == 502
        )

    with (
        patch(
            "api.inventory_publication_job.get_inventory_publication_start_operation",
            return_value=None,
        ),
        patch("api.inventory_publication_job.start_inventory_publication_job") as start,
    ):
        retry = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert retry.status_code == 409
    start.assert_not_called()


def test_refresh_does_not_restart_when_prior_execution_is_not_visible(
    client: TestClient,
) -> None:
    def accepted_start(_job_id: str, *, before_start, **_kwargs):
        before_start()
        return {"status": "running", "execution": EXECUTION}

    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        side_effect=accepted_start,
    ):
        assert (
            client.post("/api/v1/inventory/refresh", headers=_auth()).status_code == 202
        )
    with (
        patch(
            "api.inventory_publication_job.get_inventory_publication_execution",
            return_value=None,
        ),
        patch("api.inventory_publication_job.start_inventory_publication_job") as start,
    ):
        retry = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert retry.status_code == 409
    start.assert_not_called()


def test_refresh_rejects_dispatch_state_for_a_different_job(
    client: TestClient,
) -> None:
    documents = OneLakeDocumentStore(os.environ["AIOPS_HOME"])
    documents.create_only(
        "state/inventory-dispatch.json",
        {"phase": "rejected", "job_id": JOB_ID + "-other"},
    )
    with patch(
        "api.inventory_publication_job.start_inventory_publication_job"
    ) as start:
        response = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert response.status_code == 502
    start.assert_not_called()


def test_refresh_allows_retry_after_arm_rejects_the_start(client: TestClient) -> None:

    def rejected_start(_job_id: str, *, before_start, **_kwargs):
        before_start()
        raise InventoryPublicationJobStartRejected("rejected")

    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        side_effect=rejected_start,
    ):
        rejected = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert rejected.status_code == 502

    state = OneLakeDocumentStore(os.environ["AIOPS_HOME"]).read_snapshot(
        "state/inventory-dispatch.json"
    )
    assert state.payload["phase"] == "rejected"

    def accepted_start(_job_id: str, *, before_start, **_kwargs):
        before_start()
        return {"status": "running", "execution": EXECUTION}

    with patch(
        "api.inventory_publication_job.start_inventory_publication_job",
        side_effect=accepted_start,
    ):
        retried = client.post("/api/v1/inventory/refresh", headers=_auth())
    assert retried.status_code == 202
    assert retried.json()["run_id"] == f"refresh-{EXECUTION}"


def test_refresh_status_requires_trigger_secret(client: TestClient) -> None:
    response = client.get("/api/v1/inventory/refresh/refresh-unknown")
    assert response.status_code == 401


def test_refresh_status_is_read_from_arm_after_process_restart(
    client: TestClient,
) -> None:
    with patch(
        "api.inventory_publication_job.get_inventory_publication_execution",
        return_value={
            "execution": EXECUTION,
            "status": "Succeeded",
            "started_at": "2026-11-17T02:00:00Z",
            "finished_at": "2026-11-17T02:05:00Z",
        },
    ) as get_execution:
        response = client.get(
            f"/api/v1/inventory/refresh/refresh-{EXECUTION}", headers=_auth()
        )

    assert response.status_code == 200
    assert response.json()["status"] == "succeeded"
    assert response.json()["result"]["execution"] == EXECUTION
    get_execution.assert_called_once_with(
        JOB_ID,
        EXECUTION,
        subscription_id=SUBSCRIPTION,
    )


def test_refresh_status_returns_not_found_for_unknown_run(client: TestClient) -> None:
    with patch(
        "api.inventory_publication_job.get_inventory_publication_execution",
        return_value=None,
    ):
        response = client.get(
            "/api/v1/inventory/refresh/refresh-unknown", headers=_auth()
        )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_refresh_status_latest_alias(client: TestClient) -> None:
    with patch(
        "api.inventory_publication_job.get_latest_inventory_publication_execution",
        return_value={"execution": EXECUTION, "status": "Running"},
    ):
        response = client.get("/api/v1/inventory/refresh/latest", headers=_auth())

    assert response.status_code == 200
    assert response.json()["run_id"] == f"refresh-{EXECUTION}"
    assert response.json()["status"] == "running"
