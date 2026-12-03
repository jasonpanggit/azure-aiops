"""Offline encrypted journal and conditional-write regressions."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "infra/terraform-data-agent-pilot"
for name in ("ingress_control", "ingress_journal"):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
control = sys.modules["ingress_control"]
journal_module = sys.modules["ingress_journal"]

ROOT_ID = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot/providers/Microsoft.App"
TARGET = control.AppTarget(
    f"{ROOT_ID}/containerApps/pilot-api",
    f"{ROOT_ID}/managedEnvironments/environment",
    "eastus",
    "pilot-api.environment.example.invalid",
    8080,
)
HASH = "a" * 64
KEY = b"k" * 32


class MemoryCas:
    def __init__(self):
        self.version = None
        self.value = None
        self.count = 0

    def load(self):
        return self.version, self.value

    def compare_and_set(self, expected, value):
        if expected != self.version:
            raise RuntimeError("sensitive conflict detail")
        self.count += 1
        self.version = str(self.count)
        self.value = value
        return self.version


class LostTransport:
    def __init__(self):
        self.calls = []

    async def request(self, method, url, payload, timeout):
        self.calls.append(method)
        raise control.TransportFailure("lost")


@pytest.fixture(autouse=True)
def clear_registry():
    control._CONTROLLERS.clear()
    yield
    control._CONTROLLERS.clear()


def _journal(backend, target=TARGET, manifest_hash=HASH, key=KEY):
    return journal_module.EncryptedJournal(target, manifest_hash, key=key, backend=backend)


def test_ciphertext_roundtrip_restores_lost_submission_and_never_resubmits():
    backend = MemoryCas()
    journal = _journal(backend)
    transport = LostTransport()
    controller = control.IngressController(TARGET, transport, journal.record)
    with pytest.raises(control.IngressControlError):
        asyncio.run(controller.change("disable"))
    assert backend.value is not None
    assert TARGET.resource_id.encode() not in backend.value
    assert b"disable" not in backend.value
    control._CONTROLLERS.clear()
    recovered_journal = _journal(backend)
    recovered_transport = LostTransport()
    recovered = control.IngressController(
        TARGET, recovered_transport, recovered_journal.record, restore=recovered_journal.latest
    )
    with pytest.raises(control.IngressControlError, match="previous_operation_unresolved"):
        asyncio.run(recovered.change("disable"))
    assert recovered_transport.calls == []


def test_competing_stale_journal_fails_before_submitting_any_patch():
    backend = MemoryCas()
    first, stale = _journal(backend), _journal(backend)
    first_transport = LostTransport()
    first_controller = control.IngressController(TARGET, first_transport, first.record)
    with pytest.raises(control.IngressControlError):
        asyncio.run(first_controller.change("enable"))
    control._CONTROLLERS.clear()
    stale_transport = LostTransport()
    stale_controller = control.IngressController(TARGET, stale_transport, stale.record)
    with pytest.raises(control.JournalWriteError):
        asyncio.run(stale_controller.change("disable"))
    assert stale_transport.calls == []


@pytest.mark.parametrize("kind", ["tamper", "wrong_key", "wrong_manifest", "wrong_target"])
def test_authenticated_receipt_rejects_tampering_or_wrong_bindings(kind):
    backend = MemoryCas()
    journal = _journal(backend)
    controller = control.IngressController(TARGET, LostTransport(), journal.record)
    with pytest.raises(control.IngressControlError):
        asyncio.run(controller.change("disable"))
    if kind == "tamper":
        backend.value = backend.value[:-1] + bytes([backend.value[-1] ^ 1])
    target = TARGET
    if kind == "wrong_target":
        target = control.AppTarget(
            TARGET.resource_id, TARGET.environment_id, TARGET.location, TARGET.public_fqdn, 8081
        )
    with pytest.raises(journal_module.JournalError, match="journal load failed"):
        _journal(
            backend, target=target,
            key=b"z" * 32 if kind == "wrong_key" else KEY,
            manifest_hash="b" * 64 if kind == "wrong_manifest" else HASH,
        )


@pytest.mark.parametrize("bad_version", ["", "with spaces", None])
def test_invalid_backend_versions_never_authorize_submission(bad_version):
    class BadCas(MemoryCas):
        def compare_and_set(self, expected, value):
            return bad_version

    backend = BadCas()
    journal = _journal(backend)
    transport = LostTransport()
    controller = control.IngressController(TARGET, transport, journal.record)
    with pytest.raises(control.JournalWriteError):
        asyncio.run(controller.change("disable"))
    assert transport.calls == []


def test_absent_ciphertext_with_existing_version_fails_closed():
    backend = MemoryCas()
    backend.version = "123"
    with pytest.raises(journal_module.JournalError, match="journal load failed"):
        _journal(backend)
