"""Tests for the API's Container Apps Job dispatch."""

from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from azure.core.exceptions import ClientAuthenticationError

from api.inventory_publication_job import (
    InventoryPublicationJobStartRejected,
    get_inventory_publication_execution,
    get_inventory_publication_start_operation,
    run_inventory_publication_job,
    start_inventory_publication_job,
    validate_job_resource_id,
)

SUBSCRIPTION = "11111111-1111-1111-1111-111111111111"
JOB_ID = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg/"
    "providers/Microsoft.App/jobs/inventory-publication"
)
NAME = "inventory-publication-12345"
EXECUTION = {"name": NAME, "id": f"{JOB_ID}/executions/{NAME}"}
LOCATION = f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/operations/123"


class Credential:
    def get_token(self, _scope):
        return SimpleNamespace(token="sensitive-token")


class Requests:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        response.request = httpx.Request(method, url)
        return response


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def execution(status):
    return httpx.Response(200, json={**EXECUTION, "properties": {"status": status}})


def run(requests, clock=None):
    clock = clock or Clock()
    return run_inventory_publication_job(
        JOB_ID,
        subscription_id=SUBSCRIPTION,
        credential=Credential(),
        requester=requests,
        clock=clock,
        sleep=clock.sleep,
    )


def test_starts_once_and_reports_completed_execution():
    requests = Requests(
        httpx.Response(200, json=EXECUTION),
        execution("Running"),
        execution("Succeeded"),
    )

    assert run(requests) == {"status": "completed", "execution": NAME}
    assert [call[0] for call in requests.calls] == ["POST", "GET", "GET"]
    assert requests.calls[0][1].endswith(f"{JOB_ID}/start")
    assert requests.calls[1][1].endswith(f"{JOB_ID}/executions/{NAME}")


def test_trigger_adopts_existing_active_execution_without_starting_another():
    active = {
        **EXECUTION,
        "properties": {"status": "Running", "startTime": "2026-11-17T02:00:00Z"},
    }
    requests = Requests(httpx.Response(200, json={"value": [active]}))
    start_intents = []

    assert start_inventory_publication_job(
        JOB_ID,
        subscription_id=SUBSCRIPTION,
        credential=Credential(),
        requester=requests,
        before_start=lambda: start_intents.append("intent"),
    ) == {
        "status": "running",
        "execution": NAME,
        "adopted_existing_run": "true",
    }
    assert start_intents == []
    assert [call[0] for call in requests.calls] == ["GET"]
    assert requests.calls[0][1].endswith(f"{JOB_ID}/executions")


def test_trigger_finds_active_execution_on_a_later_list_page():
    next_page = f"https://management.azure.com{JOB_ID}/executions?api-version=2025-01-01&$skiptoken=next"
    active = {
        **EXECUTION,
        "properties": {"status": "Running", "startTime": "2026-11-17T02:00:00Z"},
    }
    requests = Requests(
        httpx.Response(200, json={"value": [], "nextLink": next_page}),
        httpx.Response(200, json={"value": [active]}),
    )

    result = start_inventory_publication_job(
        JOB_ID,
        subscription_id=SUBSCRIPTION,
        credential=Credential(),
        requester=requests,
    )
    assert result["execution"] == NAME
    assert result["adopted_existing_run"] == "true"
    assert [call[1] for call in requests.calls] == [
        f"https://management.azure.com{JOB_ID}/executions",
        next_page,
    ]
    assert requests.calls[1][2].get("params") is None


def test_trigger_rejects_an_untrusted_execution_list_next_link():
    requests = Requests(
        httpx.Response(
            200,
            json={
                "value": [],
                "nextLink": "https://example.com/subscriptions/"
                f"{SUBSCRIPTION}/executions?api-version=2025-01-01",
            },
        )
    )

    with pytest.raises(RuntimeError, match="invalid operation location"):
        start_inventory_publication_job(
            JOB_ID,
            subscription_id=SUBSCRIPTION,
            credential=Credential(),
            requester=requests,
        )
    assert len(requests.calls) == 1


def test_trigger_starts_after_confirming_there_is_no_active_execution():
    requests = Requests(
        httpx.Response(200, json={"value": []}),
        httpx.Response(200, json=EXECUTION),
    )
    events = []

    result = start_inventory_publication_job(
        JOB_ID,
        subscription_id=SUBSCRIPTION,
        credential=Credential(),
        requester=requests,
        before_start=lambda: events.append("intent"),
    )
    assert result == {"status": "running", "execution": NAME}
    assert events == ["intent"]
    assert [call[0] for call in requests.calls] == ["GET", "POST"]


def test_trigger_fails_closed_when_multiple_executions_are_active():
    active = {
        **EXECUTION,
        "properties": {"status": "Running"},
    }
    other = {
        "name": "another",
        "id": f"{JOB_ID}/executions/another",
        "properties": {"status": "Processing"},
    }
    requests = Requests(httpx.Response(200, json={"value": [active, other]}))

    with pytest.raises(RuntimeError, match="Multiple.*active"):
        start_inventory_publication_job(
            JOB_ID,
            subscription_id=SUBSCRIPTION,
            credential=Credential(),
            requester=requests,
        )
    assert [call[0] for call in requests.calls] == ["GET"]


def test_status_is_read_directly_from_arm():
    requests = Requests(execution("Succeeded"))

    assert get_inventory_publication_execution(
        JOB_ID,
        NAME,
        subscription_id=SUBSCRIPTION,
        credential=Credential(),
        requester=requests,
    ) == {
        "execution": NAME,
        "status": "Succeeded",
        "started_at": "",
        "finished_at": "",
    }
    assert requests.calls[0][0] == "GET"
    assert requests.calls[0][1].endswith(f"{JOB_ID}/executions/{NAME}")


def test_status_missing_execution_returns_none():
    requests = Requests(httpx.Response(404, text="not found"))
    assert (
        get_inventory_publication_execution(
            JOB_ID,
            NAME,
            subscription_id=SUBSCRIPTION,
            credential=Credential(),
            requester=requests,
        )
        is None
    )


def test_async_start_polls_location_before_execution():
    requests = Requests(
        httpx.Response(202, headers={"Location": LOCATION}),
        httpx.Response(202),
        httpx.Response(200, json={"status": "InProgress"}),
        httpx.Response(200, json=EXECUTION),
        execution("Succeeded"),
    )

    assert run(requests)["execution"] == NAME
    assert [call[0] for call in requests.calls] == ["POST", "GET", "GET", "GET", "GET"]
    assert requests.calls[1][1] == LOCATION


def test_async_start_persists_operation_before_polling():
    requests = Requests(
        httpx.Response(200, json={"value": []}),
        httpx.Response(202, headers={"Location": LOCATION}),
        httpx.Response(200, json=EXECUTION),
    )
    saved = []

    def save_location(location):
        assert [call[0] for call in requests.calls] == ["GET", "POST"]
        saved.append(location)

    result = start_inventory_publication_job(
        JOB_ID,
        subscription_id=SUBSCRIPTION,
        credential=Credential(),
        requester=requests,
        on_operation=save_location,
    )
    assert saved == [LOCATION]
    assert result["execution"] == NAME


def test_start_operation_recovers_only_its_identified_execution():
    requests = Requests(httpx.Response(202), httpx.Response(200, json=EXECUTION))
    for expected in (None, NAME):
        assert (
            get_inventory_publication_start_operation(
                JOB_ID,
                LOCATION,
                subscription_id=SUBSCRIPTION,
                credential=Credential(),
                requester=requests,
            )
            == expected
        )


def test_start_operation_does_not_send_token_to_untrusted_location():
    requests = Requests()
    with pytest.raises(RuntimeError, match="invalid operation location"):
        get_inventory_publication_start_operation(
            JOB_ID,
            "https://example.test/operations/123",
            subscription_id=SUBSCRIPTION,
            credential=Credential(),
            requester=requests,
        )
    assert requests.calls == []


@pytest.mark.parametrize(
    "location",
    [
        "https://example.com/subscriptions/11111111-1111-1111-1111-111111111111/operations/123",
        "https://management.azure.com/subscriptions/22222222-2222-2222-2222-222222222222/operations/123",
        f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/../other",
        "",
    ],
)
def test_rejects_untrusted_operation_location_without_sending_token(location):
    requests = Requests(httpx.Response(202, headers={"Location": location}))
    with pytest.raises(RuntimeError, match="invalid operation location"):
        run(requests)
    assert len(requests.calls) == 1


@pytest.mark.parametrize(
    "job_id,subscription",
    [
        ("not-a-resource-id", SUBSCRIPTION),
        (JOB_ID, "22222222-2222-2222-2222-222222222222"),
        (JOB_ID.replace("/resourceGroups/rg/", "/resourceGroups/../"), SUBSCRIPTION),
        (JOB_ID.replace("/jobs/inventory-publication", "/jobs/.."), SUBSCRIPTION),
    ],
)
def test_rejects_invalid_or_wrong_subscription_job(job_id, subscription):
    with pytest.raises(ValueError):
        validate_job_resource_id(job_id, subscription)


def test_rejects_mismatched_execution_identity():
    requests = Requests(
        httpx.Response(200, json={**EXECUTION, "id": EXECUTION["id"] + "-wrong"})
    )
    with pytest.raises(RuntimeError, match="invalid execution identity"):
        run(requests)
    assert len(requests.calls) == 1


def test_rejects_execution_identity_changed_during_poll():
    changed = {"name": NAME, "id": f"{JOB_ID}/executions/another-execution"}
    requests = Requests(
        httpx.Response(200, json=EXECUTION), httpx.Response(200, json=changed)
    )
    with pytest.raises(RuntimeError, match="invalid execution identity"):
        run(requests)
    assert [call[0] for call in requests.calls] == ["POST", "GET"]


def test_failure_is_reported_without_service_details():
    requests = Requests(httpx.Response(200, json=EXECUTION), execution("Failed"))
    with pytest.raises(RuntimeError, match="execution did not succeed"):
        run(requests)


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, text="not json"), httpx.Response(200, json=[])],
)
def test_invalid_start_response_is_not_success(response):
    requests = Requests(response)
    with pytest.raises((RuntimeError, TypeError), match="invalid"):
        run(requests)
    assert len(requests.calls) == 1


def test_configured_identity_is_selected_for_job_requests(monkeypatch):
    client_id = "33333333-3333-3333-3333-333333333333"
    monkeypatch.setenv("AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID", client_id)
    requests = Requests(httpx.Response(200, json=EXECUTION), execution("Succeeded"))
    with patch(
        "api.inventory_publication_job.ManagedIdentityCredential",
        return_value=Credential(),
    ) as credential:
        run_inventory_publication_job(JOB_ID, requester=requests)
    credential.assert_called_once_with(client_id=client_id)


def test_uncertain_start_is_not_retried_or_exposed():
    requests = Requests(httpx.ConnectTimeout("sensitive-token"))
    with pytest.raises(RuntimeError, match="outcome is uncertain") as error:
        run(requests)
    assert "sensitive-token" not in str(error.value)
    assert [call[0] for call in requests.calls] == ["POST"]


def test_http_request_timeout_is_an_uncertain_start():
    requests = Requests(httpx.Response(408))
    with pytest.raises(RuntimeError, match="outcome is uncertain"):
        run(requests)
    assert [call[0] for call in requests.calls] == ["POST"]


def test_rejected_start_does_not_expose_provider_response():
    requests = Requests(httpx.Response(403, text="sensitive-provider-detail"))
    with pytest.raises(RuntimeError, match="start was rejected") as error:
        run(requests)
    assert "sensitive-provider-detail" not in str(error.value)
    assert [call[0] for call in requests.calls] == ["POST"]


def test_credential_failure_is_redacted_and_does_not_send_request():
    class FailedCredential:
        def get_token(self, _scope):
            raise ClientAuthenticationError(message="sensitive-token")

    requests = Requests()
    with pytest.raises(RuntimeError, match="credential is unavailable") as error:
        run_inventory_publication_job(
            JOB_ID, credential=FailedCredential(), requester=requests
        )
    assert "sensitive-token" not in str(error.value)
    assert requests.calls == []


def test_credential_failure_after_intent_is_definitely_not_sent():
    class FailedStartCredential:
        def __init__(self):
            self.calls = 0

        def get_token(self, _scope):
            self.calls += 1
            if self.calls == 2:
                raise ClientAuthenticationError(message="credential unavailable")
            return SimpleNamespace(token="sensitive-token")

    requests = Requests(httpx.Response(200, json={"value": []}))
    intents = []
    with pytest.raises(InventoryPublicationJobStartRejected):
        start_inventory_publication_job(
            JOB_ID,
            credential=FailedStartCredential(),
            requester=requests,
            before_start=lambda: intents.append(True),
        )
    assert intents == [True]
    assert [call[0] for call in requests.calls] == ["GET"]


def test_async_start_without_execution_identity_is_not_success():
    requests = Requests(
        httpx.Response(202, headers={"Location": LOCATION}),
        httpx.Response(200, json={"status": "Succeeded"}),
    )
    with pytest.raises(RuntimeError, match="outcome is uncertain"):
        run(requests)
    assert [call[0] for call in requests.calls] == ["POST", "GET"]


def test_async_start_timeout_is_uncertain_without_retry():
    clock = Clock()
    requests = Requests(
        httpx.Response(202, headers={"Location": LOCATION}), httpx.Response(202)
    )

    def sleep(_seconds):
        clock.now += 300

    with pytest.raises(RuntimeError, match="outcome is uncertain"):
        run_inventory_publication_job(
            JOB_ID,
            credential=Credential(),
            requester=requests,
            clock=clock,
            sleep=sleep,
        )
    assert [call[0] for call in requests.calls] == ["POST", "GET"]


def test_execution_poll_timeout_is_not_success():
    clock = Clock()
    requests = Requests(httpx.Response(200, json=EXECUTION), execution("Running"))

    def sleep(_seconds):
        clock.now += 4 * 60 * 60

    with pytest.raises(RuntimeError, match="did not reach a terminal state"):
        run_inventory_publication_job(
            JOB_ID,
            credential=Credential(),
            requester=requests,
            clock=clock,
            sleep=sleep,
        )
