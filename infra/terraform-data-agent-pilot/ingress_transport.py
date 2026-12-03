"""Explicitly injected ARM HTTP adapter for the isolated pilot controller."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Awaitable, Callable, Mapping
from urllib.parse import urlsplit

import httpx
from ingress_control import (
    _API_VERSION,
    _AUTHORITY,
    _UUID,
    AppTarget,
    ArmResponse,
    TransportFailure,
)

_MAX_RESPONSE_BYTES = 256 * 1024
_HEADERS = frozenset({"azure-asyncoperation", "location", "retry-after"})
_STATES = frozenset({"Accepted", "InProgress", "Running", "Updating", "Succeeded", "Failed", "Canceled"})


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate response key")
        result[key] = value
    return result


def _state(value: object) -> str:
    return value if isinstance(value, str) and value in _STATES else "Invalid"


def _exact_payload(value: object, expected: object) -> bool:
    if type(value) is not type(expected):
        return False
    if type(expected) is dict:
        return (
            all(type(key) is str for key in value)
            and value.keys() == expected.keys()
            and all(_exact_payload(value[key], item) for key, item in expected.items())
        )
    return value == expected


def _selected_body(body: object, *, app: bool, target: AppTarget) -> dict[str, object]:
    if not isinstance(body, dict):
        raise TypeError("Invalid response body")
    if not app:
        result: dict[str, object] = {}
        if "status" in body:
            result["status"] = _state(body["status"])
        if "error" in body:
            result["error"] = None if body["error"] is None else True
        properties = body.get("properties")
        if isinstance(properties, dict) and "provisioningState" in properties:
            result["properties"] = {"provisioningState": _state(properties["provisioningState"])}
        return result
    properties = body.get("properties")
    if not isinstance(properties, dict):
        return {}
    filtered_properties: dict[str, object] = {}
    for key in ("environmentId", "managedEnvironmentId"):
        if key in properties:
            value = properties[key]
            filtered_properties[key] = (
                target.environment_id
                if isinstance(value, str) and value.casefold() == target.environment_id.casefold()
                else None
            )
    if "provisioningState" in properties:
        filtered_properties["provisioningState"] = _state(properties["provisioningState"])
    configuration = properties.get("configuration")
    if isinstance(configuration, dict) and "ingress" in configuration:
        ingress = configuration["ingress"]
        if isinstance(ingress, dict):
            ingress = {
                "external": ingress.get("external") if type(ingress.get("external")) is bool else None,
                "fqdn": target.public_fqdn if ingress.get("fqdn") == target.public_fqdn else None,
                "targetPort": target.port if type(ingress.get("targetPort")) is int and ingress["targetPort"] == target.port else None,
                "allowInsecure": ingress.get("allowInsecure") if type(ingress.get("allowInsecure")) is bool else None,
                "transport": "auto" if ingress.get("transport") == "auto" else None,
            }
        elif ingress is not None:
            ingress = {"invalid": True}
        filtered_properties["configuration"] = {"ingress": ingress}
    app_id = body.get("id")
    return {
        "id": target.resource_id
        if isinstance(app_id, str) and app_id.casefold() == target.resource_id.casefold() else None,
        "location": target.location if body.get("location") == target.location else None,
        "properties": filtered_properties,
    }


class ArmHttpTransport:
    """Adapt injected HTTP transport and token supplier without default credentials.

    The caller must enforce exact-operation authorization and an exclusive
    writer window. Call outside an active exception handler. Injected transports
    must not retry writes, log credentials, prebuffer bodies, or conceal content
    encoding.
    """

    def __init__(
        self,
        target: AppTarget,
        *,
        access_token: Callable[[], Awaitable[str]],
        transport: httpx.AsyncBaseTransport,
    ) -> None:
        self._app_url = f"{_AUTHORITY}{target.resource_id}?api-version={_API_VERSION}"
        self._target = target
        self._access_token = access_token
        self._client = httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=None,
        )

    async def close(self) -> None:
        """Close the injected HTTP transport without sending an ARM request."""
        await self._client.aclose()

    def _operation_url_valid(self, url: str) -> bool:
        subscription = self._target.resource_id.split("/")[2]
        path = (
            rf"/subscriptions/{re.escape(subscription)}/providers/Microsoft\.App/locations/"
            rf"{re.escape(self._target.location)}/containerappOperationResults/{_UUID}"
        )
        try:
            parsed = urlsplit(url)
            return (
                len(url) <= 8192
                and url == url.strip()
                and not any(character.isspace() or ord(character) < 32 for character in url)
                and "%" not in url
                and "\\" not in url
                and parsed.scheme == "https"
                and parsed.netloc == "management.azure.com"
                and re.fullmatch(path, parsed.path, re.IGNORECASE) is not None
                and parsed.query == f"api-version={_API_VERSION}"
                and not parsed.fragment
            )
        except ValueError:
            return False

    def _control_headers(self, response: httpx.Response) -> tuple[tuple[str, str], ...]:
        headers = []
        for key, value in response.headers.multi_items():
            if key.lower() not in _HEADERS:
                continue
            valid = (
                re.fullmatch(r"[0-9]{1,6}", value) is not None
                if key.lower() == "retry-after"
                else self._operation_url_valid(value)
            )
            headers.append((key, value if valid else "<invalid>"))
        return tuple(headers)

    async def request(
        self, method: str, url: str, payload: Mapping[str, object] | None, timeout: float
    ) -> ArmResponse:
        """Send one bounded request and return only controller-required metadata."""
        if sys.exception() is not None:
            raise TransportFailure("Pilot ARM request requires a clean exception context") from None
        disabled = {
            "location": self._target.location,
            "properties": {"configuration": {"ingress": None}},
        }
        enabled = {
            "location": self._target.location,
            "properties": {"configuration": {"ingress": {
                "external": True,
                "targetPort": self._target.port,
                "transport": "auto",
                "allowInsecure": False,
            }}},
        }
        if (
            type(method) is not str
            or method not in ("GET", "PATCH")
            or type(url) is not str
            or (method == "PATCH" and url != self._app_url)
            or (method == "GET" and (
                payload is not None
                or (url != self._app_url and not self._operation_url_valid(url))
            ))
            or type(timeout) not in (int, float)
            or not 0 < timeout <= 20
        ):
            raise TransportFailure("Invalid pilot ARM request")
        canonical = None
        if method == "PATCH":
            if _exact_payload(payload, disabled):
                canonical = disabled
            elif _exact_payload(payload, enabled):
                canonical = enabled
            else:
                raise TransportFailure("Invalid pilot ARM request")

        cancelled = False
        try:
            return await self._dispatch(method, url, canonical, timeout)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:  # noqa: BLE001, S110
            pass
        # Raise outside the handler to discard internal exceptions and suppress
        # any implicit context if a caller changes its exception state.
        if cancelled:
            raise asyncio.CancelledError() from None
        raise TransportFailure("Pilot ARM request failed") from None

    async def _dispatch(
        self, method: str, url: str, payload: dict[str, object] | None, timeout: float
    ) -> ArmResponse:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        def remaining() -> float:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise asyncio.CancelledError()
            result = deadline - loop.time()
            if result <= 0:
                raise TimeoutError("Pilot ARM request deadline reached")
            return result

        async with asyncio.timeout(timeout):
            token = await self._access_token()
            if (
                type(token) is not str
                or not token
                or len(token) > 65536
                or any(ord(character) < 33 or ord(character) > 126 for character in token)
            ):
                raise ValueError("Invalid access token")
            async with self._client.stream(
                method,
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                timeout=remaining(),
            ) as response:
                token = None
                remaining()
                headers = self._control_headers(response)
                selected = None
                if response.status_code == 200:
                    if response.is_stream_consumed:
                        raise ValueError("Prebuffered response not accepted")
                    encoding = response.headers.get_list("content-encoding")
                    if encoding and (len(encoding) != 1 or encoding[0].lower() != "identity"):
                        raise ValueError("Compressed response not accepted")
                    content = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(content) + len(chunk) > _MAX_RESPONSE_BYTES:
                            raise ValueError("Response too large")
                        content.extend(chunk)
                    if content:
                        body = json.loads(content, object_pairs_hook=_unique_pairs)
                        selected = _selected_body(
                            body, app=method == "GET" and url == self._app_url, target=self._target
                        )
                result = ArmResponse(response.status_code, headers, selected)
            remaining()
            return result
