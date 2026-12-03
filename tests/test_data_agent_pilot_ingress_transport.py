"""Synthetic-only tests for the injected ARM transport."""

from __future__ import annotations

import asyncio
import copy
import gzip
import importlib.util
import json
import sys
import time
import traceback
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1] / "infra/terraform-data-agent-pilot"
for name in ("ingress_control", "ingress_transport"):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
control = sys.modules["ingress_control"]
adapter = sys.modules["ingress_transport"]

SUBSCRIPTION = "11111111-1111-4111-8111-111111111111"
RESOURCE_ROOT = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/pilot"
TARGET = control.AppTarget(
    f"{RESOURCE_ROOT}/providers/Microsoft.App/containerApps/pilot-api",
    f"{RESOURCE_ROOT}/providers/Microsoft.App/managedEnvironments/environment",
    "eastus",
    "pilot-api.environment.example.invalid",
    8080,
)
APP_URL = f"https://management.azure.com{TARGET.resource_id}?api-version=2024-03-01"
HANDLE = (
    f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/providers/Microsoft.App/"
    "locations/eastus/containerappOperationResults/22222222-2222-4222-8222-222222222222"
    "?api-version=2024-03-01"
)
DISABLE = {"location": "eastus", "properties": {"configuration": {"ingress": None}}}
ENABLE = {
    "location": "eastus",
    "properties": {"configuration": {"ingress": {
        "external": True, "targetPort": 8080, "transport": "auto", "allowInsecure": False,
    }}},
}


def _client(handler, token=None):
    async def default_token():
        return "synthetic-token"

    class BytesStream(httpx.AsyncByteStream):
        def __init__(self, content):
            self.content = content

        async def __aiter__(self):
            yield self.content

    def streaming_handler(request):
        response = handler(request)
        if response.is_stream_consumed:
            return httpx.Response(
                response.status_code, headers=response.headers,
                stream=BytesStream(response.content), request=request,
            )
        return response

    return adapter.ArmHttpTransport(
        TARGET, access_token=token or default_token, transport=httpx.MockTransport(streaming_handler)
    )


def test_minimal_patch_and_async_response_do_not_retain_credentials_or_body():
    calls = []

    def handle(request):
        calls.append((request.method, str(request.url), json.loads(request.content)))
        assert request.headers["authorization"] == "Bearer synthetic-token"
        return httpx.Response(202, headers=[
            ("Azure-AsyncOperation", HANDLE),
            ("Retry-After", "3"),
            ("x-secret", "must-not-retain"),
        ], json={"irrelevant": "must-not-retain"})

    async def run():
        client = _client(handle)
        try:
            response = await client.request("PATCH", APP_URL, DISABLE, 5)
        finally:
            await client.close()
        assert response.status_code == 202
        assert response.body is None
        assert response.headers == (("azure-asyncoperation", HANDLE), ("retry-after", "3"))
        assert "must-not-retain" not in repr(response)

    asyncio.run(run())
    assert calls == [("PATCH", APP_URL, DISABLE)]


def test_app_response_only_exposes_required_metadata_and_not_secrets():
    def handle(request):
        return httpx.Response(200, json={
            "id": TARGET.resource_id,
            "location": "eastus",
            "properties": {
                "environmentId": TARGET.environment_id,
                "provisioningState": "Succeeded",
                "configuration": {
                    "ingress": None,
                    "secrets": [{"value": "never-retain"}],
                },
                "template": {"containers": [{"env": [{"value": "never-retain"}]}]},
            },
        })

    async def run():
        client = _client(handle)
        try:
            response = await client.request("GET", APP_URL, None, 5)
        finally:
            await client.close()
        assert response.body == {
            "id": TARGET.resource_id, "location": "eastus",
            "properties": {
                "environmentId": TARGET.environment_id,
                "provisioningState": "Succeeded",
                "configuration": {"ingress": None},
            },
        }
        assert "never-retain" not in str(response.body)

    asyncio.run(run())


def test_missing_ingress_is_not_transformed_into_an_explicit_null():
    async def run():
        client = _client(lambda request: httpx.Response(200, json={
            "id": TARGET.resource_id, "location": "eastus",
            "properties": {"configuration": {}},
        }))
        try:
            response = await client.request("GET", APP_URL, None, 5)
        finally:
            await client.close()
        assert "configuration" not in response.body["properties"]

    asyncio.run(run())


def test_operation_body_is_filtered_and_duplicate_headers_are_preserved():
    async def run():
        client = _client(lambda request: httpx.Response(
            200,
            headers=[("Retry-After", "1"), ("retry-after", "2")],
            json={"status": "Failed", "error": {"message": "secret"}, "unused": "secret"},
        ))
        try:
            response = await client.request("GET", HANDLE, None, 5)
        finally:
            await client.close()
        assert response.body == {"status": "Failed", "error": True}
        assert response.headers == (("retry-after", "1"), ("retry-after", "2"))

    asyncio.run(run())


def test_explicit_null_error_stays_null_on_a_successful_response():
    async def run():
        client = _client(lambda request: httpx.Response(
            200, json={"status": "Succeeded", "error": None},
        ))
        try:
            response = await client.request("GET", HANDLE, None, 5)
        finally:
            await client.close()
        assert response.body == {"status": "Succeeded", "error": None}

    asyncio.run(run())


def test_untrusted_control_fields_cannot_carry_sensitive_nested_data():
    async def run():
        client = _client(lambda request: httpx.Response(
            200,
            headers={"Azure-AsyncOperation": HANDLE + "&token=secret"},
            json={
                "status": {"detail": "secret"},
                "error": {"message": "secret"},
                "properties": {"provisioningState": ["secret"]},
            },
        ))
        try:
            response = await client.request("GET", HANDLE, None, 5)
        finally:
            await client.close()
        assert response.body == {
            "status": "Invalid", "error": True, "properties": {"provisioningState": "Invalid"},
        }
        assert response.headers == (("azure-asyncoperation", "<invalid>"),)
        assert "secret" not in repr(response) + str(response.body) + str(response.headers)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("method", "url", "payload"),
    [
        ("GET", "https://attacker.invalid/", None),
        ("GET", HANDLE.replace("eastus", "westus"), None),
        ("GET", HANDLE + "&token=extra", None),
        ("GET", APP_URL, DISABLE),
        ("POST", APP_URL, DISABLE),
        ("PATCH", APP_URL.replace("pilot-api", "other-app"), DISABLE),
        ("PATCH", APP_URL, {"location": "eastus", "properties": {"secrets": []}}),
        ("PATCH", APP_URL, {"location": "westus", "properties": {"configuration": {"ingress": None}}}),
    ],
)
def test_wrong_url_or_payload_is_rejected_before_credentials_or_network(method, url, payload):
    calls = []

    async def token():
        calls.append("credential")
        return "synthetic-token"

    client = _client(lambda request: calls.append("network"), token=token)

    async def run():
        try:
            with pytest.raises(control.TransportFailure, match="Invalid pilot ARM request"):
                await client.request(method, url, payload, 5)
        finally:
            await client.close()

    asyncio.run(run())
    assert calls == []


def test_redirect_is_never_followed():
    requests = []

    def handle(request):
        requests.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://attacker.invalid/"})

    async def run():
        client = _client(handle)
        try:
            response = await client.request("PATCH", APP_URL, ENABLE, 5)
        finally:
            await client.close()
        assert response.status_code == 302

    asyncio.run(run())
    assert requests == [APP_URL]


@pytest.mark.parametrize("body", [b'{"status":"Succeeded","status":"Failed"}', b"x" * (256 * 1024 + 1)])
def test_duplicate_keys_and_large_response_fail_closed(body):
    async def run():
        client = _client(lambda request: httpx.Response(200, content=body))
        try:
            with pytest.raises(control.TransportFailure):
                await client.request("GET", HANDLE, None, 5)
        finally:
            await client.close()

    asyncio.run(run())


def test_token_and_transport_errors_are_redacted_without_retry():
    requests = []

    def handle(request):
        requests.append(request)
        raise httpx.RequestError("sensitive exception text", request=request)

    async def run():
        client = _client(handle)
        try:
            with pytest.raises(control.TransportFailure) as failure:
                await client.request("PATCH", APP_URL, DISABLE, 5)
            assert "sensitive exception text" not in "".join(traceback.format_exception(failure.value))
            assert failure.value.__context__ is None
            assert failure.value.__cause__ is None
        finally:
            await client.close()

    asyncio.run(run())
    assert len(requests) == 1


def test_json_parse_failure_does_not_retain_sensitive_response_in_exception_context():
    async def run():
        client = _client(lambda request: httpx.Response(200, content=b"secret malformed json"))
        try:
            with pytest.raises(control.TransportFailure) as failure:
                await client.request("GET", HANDLE, None, 5)
            assert failure.value.__context__ is None
            assert "secret" not in "".join(traceback.format_exception(failure.value))
        finally:
            await client.close()

    asyncio.run(run())


def test_active_caller_exception_blocks_request_without_exposing_its_traceback():
    calls = []

    async def token():
        calls.append("credential")
        return "synthetic-token"

    async def run():
        client = _client(lambda request: calls.append("network"), token=token)
        try:
            try:
                raise ValueError("sensitive caller exception")
            except ValueError as caller_error:
                with pytest.raises(control.TransportFailure) as failure:
                    await client.request("PATCH", APP_URL, DISABLE, 5)
                assert failure.value.__context__ is caller_error
                assert failure.value.__suppress_context__
                assert "sensitive caller exception" not in "".join(
                    traceback.format_exception(failure.value)
                )
        finally:
            await client.close()

    asyncio.run(run())
    assert calls == []


def test_prebuffered_success_response_is_rejected():
    async def token():
        return "synthetic-token"

    async def run():
        client = adapter.ArmHttpTransport(
            TARGET, access_token=token,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"status": "Succeeded"})
            ),
        )
        try:
            with pytest.raises(control.TransportFailure):
                await client.request("GET", HANDLE, None, 5)
        finally:
            await client.close()

    asyncio.run(run())


def test_patch_payload_rejects_spoofed_equality_before_credential_acquisition():
    class SpoofedPayload(dict):
        def __eq__(self, other):
            return True

    calls = []

    async def token():
        calls.append("credential")
        return "synthetic-token"

    async def run():
        client = _client(lambda request: calls.append("network"), token=token)
        try:
            with pytest.raises(control.TransportFailure, match="Invalid pilot ARM request"):
                await client.request("PATCH", APP_URL, SpoofedPayload({"secrets": []}), 5)
        finally:
            await client.close()

    asyncio.run(run())
    assert calls == []


def test_patch_uses_a_canonical_snapshot_after_token_supplier_mutates_input():
    payload = copy.deepcopy(ENABLE)
    calls = []

    async def token():
        payload["properties"]["configuration"]["secrets"] = ["not permitted"]
        payload["properties"]["configuration"]["ingress"]["targetPort"] = 9999
        return "synthetic-token"

    def handle(request):
        calls.append(json.loads(request.content))
        return httpx.Response(202)

    async def run():
        client = _client(handle, token=token)
        try:
            await client.request("PATCH", APP_URL, payload, 5)
        finally:
            await client.close()

    asyncio.run(run())
    assert calls == [ENABLE]


def test_slow_blocking_token_supplier_cannot_dispatch_after_deadline():
    calls = []

    async def token():
        time.sleep(0.03)  # noqa: ASYNC251
        return "synthetic-token"

    async def run():
        client = _client(lambda request: calls.append("network"), token=token)
        try:
            with pytest.raises(control.TransportFailure):
                await client.request("PATCH", APP_URL, DISABLE, 0.01)
        finally:
            await client.close()

    asyncio.run(run())
    assert calls == []


def test_blocking_transport_response_past_deadline_is_not_accepted():
    def handle(request):
        time.sleep(0.03)
        return httpx.Response(202)

    async def run():
        client = _client(handle)
        try:
            with pytest.raises(control.TransportFailure):
                await client.request("PATCH", APP_URL, DISABLE, 0.01)
        finally:
            await client.close()

    asyncio.run(run())


def test_token_supplier_suppressing_cancellation_cannot_dispatch():
    calls = []
    started = asyncio.Event()

    async def token():
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            return "synthetic-token"

    async def run():
        client = _client(lambda request: calls.append("network"), token=token)
        try:
            task = asyncio.create_task(client.request("PATCH", APP_URL, DISABLE, 5))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError) as failure:
                await task
            assert failure.value.__context__ is None
        finally:
            await client.close()

    asyncio.run(run())
    assert calls == []


def test_compressed_response_is_rejected_without_decoding():
    class CompressedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise AssertionError("compressed body must not be read")
            yield gzip.compress(b"x" * 100)

    async def run():
        client = _client(lambda request: httpx.Response(
            200, headers={"content-encoding": "gzip"}, stream=CompressedStream()
        ))
        try:
            with pytest.raises(control.TransportFailure):
                await client.request("GET", HANDLE, None, 5)
        finally:
            await client.close()

    asyncio.run(run())


def test_token_acquisition_is_inside_the_request_deadline():
    async def token():
        await asyncio.sleep(10)
        return "synthetic-token"

    requests = []
    client = _client(lambda request: requests.append(request), token=token)

    async def run():
        try:
            with pytest.raises(control.TransportFailure):
                await client.request("GET", APP_URL, None, 0.01)
        finally:
            await client.close()

    asyncio.run(run())
    assert requests == []


def test_controller_uses_adapter_for_patch_poll_and_independent_readback():
    requests = []

    def handle(request):
        requests.append((request.method, str(request.url)))
        if request.method == "PATCH":
            return httpx.Response(202, headers={
                "Azure-AsyncOperation": HANDLE, "Retry-After": "1",
            })
        if str(request.url) == HANDLE:
            return httpx.Response(200, json={"status": "Succeeded"})
        return httpx.Response(200, json={
            "id": TARGET.resource_id,
            "location": "eastus",
            "properties": {
                "environmentId": TARGET.environment_id,
                "provisioningState": "Succeeded",
                "configuration": {"ingress": None},
            },
        })

    class Clock:
        now = 0.0

        def __call__(self):
            return self.now

        async def sleep(self, seconds):
            self.now += seconds

    async def run():
        client = _client(handle)
        clock = Clock()
        records = []
        controller = control.IngressController(
            TARGET, client, records.append, clock=clock, sleep=clock.sleep
        )
        try:
            assert (await controller.change("disable")).outcome is control.Outcome.VERIFIED
        finally:
            await client.close()
            control._CONTROLLERS.clear()
        assert records[-1].writes_blocked is False

    asyncio.run(run())
    assert requests == [("PATCH", APP_URL), ("GET", HANDLE), ("GET", APP_URL)]
