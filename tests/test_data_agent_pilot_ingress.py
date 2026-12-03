"""Offline ARM response, deadline and no-overlapping-write regressions."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import traceback
from collections import deque
from dataclasses import replace
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "infra/terraform-data-agent-pilot/ingress_control.py"
spec = importlib.util.spec_from_file_location("pilot_ingress_control", SCRIPT)
assert spec is not None and spec.loader is not None
control = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = control
spec.loader.exec_module(control)

SUBSCRIPTION = "11111111-1111-4111-8111-111111111111"
ROOT = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/pilot"
TARGET = control.AppTarget(
    f"{ROOT}/providers/Microsoft.App/containerApps/pilot-api",
    f"{ROOT}/providers/Microsoft.App/managedEnvironments/environment",
    "eastus",
    "pilot-api.environment.example.invalid",
    8080,
)
HANDLE = (
    f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/providers/Microsoft.App/"
    "locations/eastus/containerappOperationResults/22222222-2222-4222-8222-222222222222"
    "?api-version=2024-03-01"
)


@pytest.fixture(autouse=True)
def isolate_offline_controller_ownership():
    control._CONTROLLERS.clear()
    yield
    control._CONTROLLERS.clear()


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Transport:
    def __init__(self, clock, responses):
        self.clock = clock
        self.responses = deque(responses)
        self.requests = []

    async def request(self, method, url, payload, timeout):
        self.requests.append((method, url, payload, timeout))
        assert self.responses, "Unexpected extra ARM request"
        response = self.responses.popleft()
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, tuple):
            seconds, response = response
            self.clock.now += seconds
        return response


def _app(ingress=None, **changes):
    body = {
        "id": TARGET.resource_id,
        "location": TARGET.location,
        "properties": {
            "environmentId": TARGET.environment_id,
            "provisioningState": "Succeeded",
            "configuration": {"ingress": ingress},
        },
    }
    body.update(changes)
    return control.ArmResponse(200, body=body)


def _sync(status="Succeeded"):
    return control.ArmResponse(200, body={"properties": {"provisioningState": status}})


def _start(header="Azure-AsyncOperation", retry="2"):
    return control.ArmResponse(202, ((header, HANDLE), ("Retry-After", retry)))


def _poll(status="Succeeded", headers=()):
    return control.ArmResponse(200, headers, {"status": status})


def _controller(responses, **options):
    clock = Clock()
    transport = Transport(clock, responses)
    records = []
    controller = control.IngressController(
        TARGET, transport, records.append, clock=clock, sleep=clock.sleep, **options
    )
    return controller, transport, records, clock


def test_disable_is_only_minimal_patch_then_independent_app_readback():
    controller, transport, records, _ = _controller([_sync(), _app()])
    result = asyncio.run(controller.change("disable"))
    assert result.outcome is control.Outcome.VERIFIED
    assert [request[0] for request in transport.requests] == ["PATCH", "GET"]
    assert transport.requests[0][2] == {
        "location": "eastus",
        "properties": {"configuration": {"ingress": None}},
    }
    assert all("listSecrets" not in request[1] for request in transport.requests)
    assert records[0].outcome is control.Outcome.SUBMITTING
    assert records[-1].operation_terminal


def test_enable_verifies_the_actual_fixed_public_host_and_https_settings():
    ingress = {
        "external": True,
        "targetPort": 8080,
        "transport": "auto",
        "allowInsecure": False,
        "fqdn": TARGET.public_fqdn,
    }
    controller, transport, _, _ = _controller([_sync(), _app(ingress)])
    asyncio.run(controller.change("enable"))
    expected = {key: value for key, value in ingress.items() if key != "fqdn"}
    assert transport.requests[0][2]["properties"]["configuration"]["ingress"] == expected


def test_async_header_precedence_and_per_response_retry_after():
    initial = control.ArmResponse(
        202,
        (
            ("azure-asyncoperation", HANDLE),
            ("Location", "https://untrusted.invalid/never-use"),
            ("Retry-After", "3"),
        ),
    )
    controller, transport, records, clock = _controller(
        [initial, _poll("InProgress", (("Retry-After", "4"),)), _poll(), _app()]
    )
    asyncio.run(controller.change("disable"))
    assert clock.sleeps == [3, 4]
    assert [request[1] for request in transport.requests[1:3]] == [HANDLE, HANDLE]
    assert any(receipt.operation_url == HANDLE for receipt in records)
    pending = [receipt for receipt in records if receipt.outcome is control.Outcome.PENDING]
    assert [receipt.retry_after_seconds for receipt in pending] == [3, 4]
    assert all(receipt.polling_header == "azure-asyncoperation" for receipt in pending)
    assert HANDLE not in repr(records)


@pytest.mark.parametrize("status", ["Failed", "Canceled"])
def test_known_failed_operation_is_not_closure_and_may_be_followed_by_recovery(status):
    controller, transport, _, _ = _controller(
        [_start(), _poll(status), _sync(), _app()]
    )

    async def run():
        with pytest.raises(control.IngressControlError, match="operation_failed") as failure:
            await controller.change("enable")
        assert failure.value.receipt.operation_terminal
        assert failure.value.receipt.outcome is control.Outcome.FAILED
        await controller.change("disable")

    asyncio.run(run())
    assert [request[0] for request in transport.requests] == ["PATCH", "GET", "PATCH", "GET"]


@pytest.mark.parametrize(
    "url",
    [
        HANDLE.replace("management.azure.com", "untrusted.invalid"),
        HANDLE.replace("https://", "http://"),
        HANDLE.replace("management.azure.com", "user@management.azure.com"),
        HANDLE.replace("management.azure.com", "management.azure.com:443"),
        HANDLE.replace(SUBSCRIPTION, "33333333-3333-4333-8333-333333333333"),
        HANDLE.replace("/eastus/", "/westus/"),
        HANDLE.replace("/containerappOperationResults/", "/operationStatuses/"),
        HANDLE.replace("/locations/", "/%6cocations/"),
        HANDLE + "#fragment",
        HANDLE + "&token=do-not-retain",
        HANDLE + "\n",
    ],
)
def test_unqualified_operation_urls_never_receive_an_authenticated_poll(url):
    controller, transport, records, _ = _controller(
        [control.ArmResponse(202, (("Azure-AsyncOperation", url),))]
    )
    with pytest.raises(control.IngressControlError, match="unqualified_operation_url"):
        asyncio.run(controller.change("disable"))
    assert len(transport.requests) == 1
    assert all(receipt.operation_url is None for receipt in records)


@pytest.mark.parametrize(
    "response",
    [
        control.ArmResponse(202),
        control.ArmResponse(202, (("Azure-AsyncOperation", ""), ("Location", HANDLE))),
        control.ArmResponse(202, (("Location", HANDLE), ("location", HANDLE))),
        control.ArmResponse(500),
        control.ArmResponse(200, (("Azure-AsyncOperation", HANDLE),), {}),
        _sync("Updating"),
        _sync(None),
    ],
)
def test_ambiguous_submission_blocks_any_second_write(response):
    controller, transport, _, _ = _controller([response])

    async def run():
        with pytest.raises(control.IngressControlError):
            await controller.change("enable")
        with pytest.raises(control.IngressControlError, match="previous_operation_unresolved"):
            await controller.change("disable")

    asyncio.run(run())
    assert len(transport.requests) == 1


def test_conflict_is_a_failed_submission_but_does_not_authorize_another_write():
    controller, transport, _, _ = _controller([control.ArmResponse(409)])

    async def run():
        with pytest.raises(control.IngressControlError, match="mutation_conflict") as failure:
            await controller.change("disable")
        assert failure.value.receipt.operation_terminal
        assert failure.value.receipt.outcome is control.Outcome.FAILED
        with pytest.raises(control.IngressControlError, match="previous_operation_unresolved"):
            await controller.change("disable")

    asyncio.run(run())
    assert len(transport.requests) == 1


@pytest.mark.parametrize("status", [None, "Unknown", {}, False])
def test_unknown_async_state_is_not_inferred_from_current_app_state(status):
    controller, transport, _, _ = _controller([_start(), _poll(status)])
    with pytest.raises(control.IngressControlError, match="unknown_operation_state"):
        asyncio.run(controller.change("disable"))
    assert [request[1] for request in transport.requests[1:]] == [HANDLE]


def test_location_http_completion_is_never_assumed_without_provider_qualification():
    controller, _, _, _ = _controller(
        [_start("Location"), control.ArmResponse(200, body={"properties": {}})]
    )
    with pytest.raises(control.IngressControlError, match="unqualified_poll_response"):
        asyncio.run(controller.change("disable"))


def test_qualified_location_uses_http_completion_without_inventing_json_status():
    controller, _, _, _ = _controller(
        [_start("Location"), control.ArmResponse(202), control.ArmResponse(204), _app()],
        location_completion_qualified=True,
    )
    assert asyncio.run(controller.change("disable")).outcome is control.Outcome.VERIFIED


@pytest.mark.parametrize("body", [{"error": {"message": "sensitive"}}, {"status": "Failed"}])
def test_qualified_location_rejects_contradictory_completion(body):
    controller, _, _, _ = _controller(
        [_start("Location"), control.ArmResponse(200, body=body)],
        location_completion_qualified=True,
    )
    with pytest.raises(control.IngressControlError, match="contradictory_location_completion"):
        asyncio.run(controller.change("disable"))


def test_async_operation_cannot_succeed_with_a_contradictory_error():
    response = control.ArmResponse(200, body={"status": "Succeeded", "error": {"code": "bad"}})
    controller, transport, _, _ = _controller([_start(), response])
    with pytest.raises(control.IngressControlError, match="contradictory_operation_completion"):
        asyncio.run(controller.change("disable"))
    assert [request[0] for request in transport.requests] == ["PATCH", "GET"]


def test_synchronous_success_cannot_have_a_contradictory_error():
    response = control.ArmResponse(200, body={
        "properties": {"provisioningState": "Succeeded"}, "error": {"code": "bad"},
    })
    controller, transport, _, _ = _controller([response])
    with pytest.raises(control.IngressControlError, match="contradictory_operation_completion"):
        asyncio.run(controller.change("disable"))
    assert [request[0] for request in transport.requests] == ["PATCH"]


def test_lost_response_does_not_leak_transport_error_or_resubmit():
    controller, transport, records, _ = _controller(
        [control.TransportFailure("raw-token-must-not-leak")]
    )

    async def run():
        with pytest.raises(control.IngressControlError) as failure:
            await controller.change("disable")
        assert "raw-token" not in "".join(traceback.format_exception(failure.value)) + repr(records)
        with pytest.raises(control.IngressControlError, match="previous_operation_unresolved"):
            await controller.change("disable")

    asyncio.run(run())
    assert len(transport.requests) == 1


def test_late_synchronous_response_is_rejected_without_further_network_work():
    controller, transport, _, _ = _controller([(20, _sync())])
    with pytest.raises(control.IngressControlError, match="operation_or_verification_unresolved"):
        asyncio.run(controller.change("disable"))
    assert len(transport.requests) == 1


def test_late_poll_is_unresolved_and_read_only_resume_never_repeats_the_patch():
    controller, transport, _, _ = _controller(
        [_start(retry="115"), (5, _poll()), _poll(), _app()]
    )

    async def run():
        with pytest.raises(control.IngressControlError):
            await controller.change("disable")
        assert len(transport.requests) == 2
        assert transport.requests[1][3] == 5
        await controller.resume()

    asyncio.run(run())
    assert [request[0] for request in transport.requests] == ["PATCH", "GET", "GET", "GET"]


def test_retry_after_is_absolute_across_resumed_polling_budgets():
    controller, transport, _, clock = _controller([_start(retry="130"), _poll(), _app()])

    async def run():
        with pytest.raises(control.IngressControlError):
            await controller.change("disable")
        assert len(transport.requests) == 1
        clock.now = 131
        await controller.resume()

    asyncio.run(run())
    assert clock.sleeps == [0]
    assert sum(request[0] == "PATCH" for request in transport.requests) == 1


@pytest.mark.parametrize("value", ["-1", "1.5", "tomorrow", "9999999"])
def test_invalid_retry_after_cannot_be_bypassed_by_read_only_resume(value):
    controller, transport, _, _ = _controller([_start(retry=value)])

    async def run():
        with pytest.raises(control.IngressControlError, match="invalid_retry_after"):
            await controller.change("disable")
        with pytest.raises(control.IngressControlError):
            await controller.resume()

    asyncio.run(run())
    assert len(transport.requests) == 1


@pytest.mark.parametrize("body_change", ["wrong_id", "missing_environment", "ingress_still_enabled"])
def test_terminal_success_is_not_control_plane_verification(body_change):
    response = _app()
    if body_change == "wrong_id":
        response.body["id"] += "-other"
    elif body_change == "missing_environment":
        response.body["properties"]["environmentId"] = None
    else:
        response.body["properties"]["configuration"]["ingress"] = {"external": True}
    controller, _, records, _ = _controller([_sync(), response])
    with pytest.raises(control.IngressControlError) as failure:
        asyncio.run(controller.change("disable"))
    assert failure.value.receipt.operation_terminal
    assert all(receipt.outcome is not control.Outcome.VERIFIED for receipt in records)


def test_missing_ingress_field_cannot_prove_ingress_is_disabled():
    response = _app()
    del response.body["properties"]["configuration"]["ingress"]
    controller, _, records, _ = _controller([_sync(), response])
    with pytest.raises(control.IngressControlError, match="app_readback_mismatch"):
        asyncio.run(controller.change("disable"))
    assert all(receipt.outcome is not control.Outcome.VERIFIED for receipt in records)


def test_cancellation_keeps_the_submission_unresolved_and_issues_no_cleanup_calls():
    controller, transport, records, _ = _controller([])
    entered = asyncio.Event()

    async def hanging_request(method, url, payload, timeout):
        transport.requests.append((method, url, payload, timeout))
        entered.set()
        await asyncio.Event().wait()

    transport.request = hanging_request

    async def run():
        task = asyncio.create_task(controller.change("enable"))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(control.IngressControlError, match="previous_operation_unresolved"):
            await controller.change("disable")

    asyncio.run(run())
    assert [request[0] for request in transport.requests] == ["PATCH"]
    assert records[-1].outcome is control.Outcome.UNRESOLVED


def test_concurrent_recovery_does_not_overlap_a_pending_enable():
    controller, transport, _, clock = _controller([_start(), _poll("Unknown")])
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked_sleep(seconds):
        entered.set()
        await release.wait()
        clock.now += seconds

    controller.sleep = blocked_sleep

    async def run():
        enable = asyncio.create_task(controller.change("enable"))
        await entered.wait()
        disable = asyncio.create_task(controller.change("disable"))
        await asyncio.sleep(0)
        assert [request[0] for request in transport.requests] == ["PATCH"]
        release.set()
        outcomes = await asyncio.gather(enable, disable, return_exceptions=True)
        assert all(isinstance(outcome, control.IngressControlError) for outcome in outcomes)

    asyncio.run(run())
    assert [request[0] for request in transport.requests] == ["PATCH", "GET"]


def test_second_controller_cannot_bypass_an_unresolved_app_write():
    controller, transport, records, clock = _controller([_start(), _poll("Unknown")])
    with pytest.raises(control.IngressControlError):
        asyncio.run(controller.change("enable"))
    same_app = replace(TARGET, resource_id=TARGET.resource_id.replace("resourceGroups", "resourcegroups"))
    with pytest.raises(ValueError, match="already owns"):
        control.IngressController(
            same_app, transport, records.append, clock=clock, sleep=clock.sleep
        )
    assert [request[0] for request in transport.requests] == ["PATCH", "GET"]


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("readback", [control.TransportFailure("redact"), _app(id="wrong")])
def test_terminal_operation_keeps_write_barrier_until_read_only_verification(asynchronous, readback):
    responses = ([_start(), _poll()] if asynchronous else [_sync()]) + [readback, _app()]
    controller, transport, _, _ = _controller(responses)

    async def run():
        with pytest.raises(control.IngressControlError) as failure:
            await controller.change("disable")
        assert failure.value.receipt.operation_terminal
        with pytest.raises(control.IngressControlError, match="previous_operation_unresolved"):
            await controller.change("enable")
        assert (await controller.resume()).outcome is control.Outcome.VERIFIED

    asyncio.run(run())
    assert [request[0] for request in transport.requests] == (
        ["PATCH", "GET", "GET", "GET"] if asynchronous else ["PATCH", "GET", "GET"]
    )
    assert all(request[1] != HANDLE for request in transport.requests[-2:])


@pytest.mark.parametrize("method", ["change", "resume"])
def test_lock_wait_consumes_the_original_invocation_budget(method):
    controller, transport, records, clock = _controller([])
    entered = asyncio.Event()

    async def run():
        await controller._lock.acquire()
        try:
            async def waiting():
                entered.set()
                if method == "change":
                    await controller.change("disable")
                else:
                    await controller.resume()

            pending = asyncio.create_task(waiting())
            await entered.wait()
            await asyncio.sleep(0)
            clock.now = 121
        finally:
            controller._lock.release()
        with pytest.raises(control.IngressControlError, match="invocation_deadline_exceeded"):
            await pending

    asyncio.run(run())
    assert transport.requests == []
    assert records == []


def _restart(receipt, responses, **options):
    control._CONTROLLERS.clear()
    clock = Clock()
    transport = Transport(clock, responses)
    records = []
    controller = control.IngressController(
        TARGET, transport, records.append, restore=receipt,
        clock=clock, sleep=clock.sleep, **options,
    )
    return controller, transport, records, clock


def test_restart_resumes_pending_operation_after_fresh_retry_delay_without_patch():
    original, _, records, _ = _controller(
        [_start(retry="7"), control.TransportFailure("lost poll")]
    )
    with pytest.raises(control.IngressControlError):
        asyncio.run(original.change("enable"))
    recovered, transport, _, clock = _restart(records[-1], [_poll(), _app({
        "external": True, "targetPort": 8080, "transport": "auto",
        "allowInsecure": False, "fqdn": TARGET.public_fqdn,
    })])

    async def run():
        with pytest.raises(control.IngressControlError, match="previous_operation_unresolved"):
            await recovered.change("disable")
        return await recovered.resume()

    assert asyncio.run(run()).outcome is control.Outcome.VERIFIED
    assert clock.sleeps == [7]
    assert [request[0] for request in transport.requests] == ["GET", "GET"]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_restart_resumes_terminal_success_with_app_readback_only(asynchronous):
    responses = ([_start(), _poll()] if asynchronous else [_sync()]) + [
        control.TransportFailure("lost app readback")
    ]
    original, _, records, _ = _controller(responses)
    with pytest.raises(control.IngressControlError):
        asyncio.run(original.change("disable"))
    recovered, transport, _, _ = _restart(records[-1], [_app()])
    assert asyncio.run(recovered.resume()).outcome is control.Outcome.VERIFIED
    assert [request[0] for request in transport.requests] == ["GET"]
    assert transport.requests[0][1] != HANDLE


@pytest.mark.parametrize("response", [control.TransportFailure("lost submission"), control.ArmResponse(409)])
def test_restart_never_repeats_ambiguous_submission_without_operation_handle(response):
    original, _, records, _ = _controller([response])
    with pytest.raises(control.IngressControlError):
        asyncio.run(original.change("enable"))
    recovered, transport, _, _ = _restart(records[-1], [])

    async def run():
        with pytest.raises(control.IngressControlError, match="previous_operation_unresolved"):
            await recovered.change("disable")
        with pytest.raises(control.IngressControlError, match="no_resumable_operation"):
            await recovered.resume()

    asyncio.run(run())
    assert transport.requests == []


def test_restart_cannot_bypass_an_invalid_retry_after():
    original, _, records, _ = _controller([_start(retry="invalid")])
    with pytest.raises(control.IngressControlError):
        asyncio.run(original.change("disable"))
    recovered, transport, _, _ = _restart(records[-1], [])
    with pytest.raises(control.IngressControlError):
        asyncio.run(recovered.resume())
    assert transport.requests == []


@pytest.mark.parametrize(
    "change",
    [
        {"target": replace(TARGET, port=8081)},
        {"resource_id": TARGET.resource_id + "-other"},
        {"operation_url": HANDLE.replace("management.azure.com", "untrusted.invalid")},
        {"operation_url": HANDLE, "polling_header": None},
        {"retry_after_seconds": True},
        {"writes_blocked": False, "operation_terminal": False},
        {"verification_pending": True, "operation_terminal": False},
        {"verification_pending": True, "terminal_result": "failed", "operation_terminal": True},
        {"outcome": control.Outcome.FAILED, "verification_pending": True, "terminal_result": "failed", "operation_terminal": True},
        {"terminal_result": None, "operation_terminal": True},
        {"outcome": control.Outcome.PENDING, "operation_url": None},
    ],
)
def test_restart_rejects_mismatched_or_invalid_receipts_before_network(change):
    original, _, records, _ = _controller([_start(), control.TransportFailure("lost poll")])
    with pytest.raises(control.IngressControlError):
        asyncio.run(original.change("disable"))
    transport = Transport(Clock(), [])
    control._CONTROLLERS.clear()
    with pytest.raises(ValueError, match="Invalid pilot ingress recovery receipt"):
        control.IngressController(TARGET, transport, lambda receipt: None, restore=replace(records[-1], **change))
    assert transport.requests == []


@pytest.mark.parametrize("fail_at", [control.Outcome.SUBMITTING, control.Outcome.SUCCEEDED, control.Outcome.VERIFIED, control.Outcome.FAILED])
def test_journal_failure_is_redacted_and_preserves_the_local_write_barrier(fail_at):
    responses = [_start(), _poll("Failed")] if fail_at is control.Outcome.FAILED else [_sync(), _app()]
    clock = Clock()
    transport = Transport(clock, responses)
    records = []

    def record(receipt):
        if receipt.outcome is fail_at:
            raise RuntimeError("sensitive journal error")
        records.append(receipt)

    controller = control.IngressController(
        TARGET, transport, record, clock=clock, sleep=clock.sleep
    )

    async def run():
        with pytest.raises(control.JournalWriteError) as failure:
            await controller.change("disable")
        assert "sensitive journal error" not in "".join(traceback.format_exception(failure.value))
        with pytest.raises(control.IngressControlError, match="previous_operation_unresolved"):
            await controller.change("enable")

    asyncio.run(run())
    assert sum(request[0] == "PATCH" for request in transport.requests) == (
        0 if fail_at is control.Outcome.SUBMITTING else 1
    )


def test_failed_success_journal_write_can_be_reverified_without_a_new_patch():
    clock = Clock()
    transport = Transport(clock, [_sync(), _app(), _app()])
    records = []
    fail = True

    def record(receipt):
        nonlocal fail
        if receipt.outcome is control.Outcome.VERIFIED and fail:
            fail = False
            raise OSError("journal unavailable")
        records.append(receipt)

    controller = control.IngressController(TARGET, transport, record, clock=clock, sleep=clock.sleep)

    async def run():
        with pytest.raises(control.JournalWriteError):
            await controller.change("disable")
        assert (await controller.resume()).outcome is control.Outcome.VERIFIED

    asyncio.run(run())
    assert [request[0] for request in transport.requests] == ["PATCH", "GET", "GET"]


def test_resume_after_verified_does_not_replace_the_recoverable_receipt():
    controller, _, records, _ = _controller([_sync(), _app()])

    async def run():
        verified = await controller.change("disable")
        before = list(records)
        with pytest.raises(control.IngressControlError, match="no_resumable_operation"):
            await controller.resume()
        assert records == before
        assert records[-1] == verified

    asyncio.run(run())
    recovered, _, _, _ = _restart(records[-1], [])
    assert recovered._blocked is False


def test_timed_out_waiter_does_not_replace_active_operation_journal():
    controller, transport, records, clock = _controller([_start(), _poll(), _app()])
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked_sleep(seconds):
        entered.set()
        await release.wait()
        clock.now += seconds

    controller.sleep = blocked_sleep

    async def run():
        active = asyncio.create_task(controller.change("disable"))
        await entered.wait()
        waiter = asyncio.create_task(controller.change("enable"))
        await asyncio.sleep(0)
        original_records = list(records)
        clock.now = 121
        release.set()
        with pytest.raises(control.IngressControlError, match="invocation_deadline_exceeded"):
            await waiter
        assert all(record.action == "disable" for record in records)
        assert records[:len(original_records)] == original_records
        with pytest.raises(control.IngressControlError):
            await active

    asyncio.run(run())
    assert sum(request[0] == "PATCH" for request in transport.requests) == 1
