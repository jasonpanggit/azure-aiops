"""Unit tests for `storage.locking.RunLock`.

The lock stops two replicas ingesting into the same data root at once. It
replaced a PostgreSQL advisory lock, so the OneLake path must preserve the two
guarantees the advisory lock gave for free:

- exactly one holder, with no race window, and
- automatic recovery if the holder dies without releasing (hence a finite,
  renewable lease rather than an infinite one).

The remote tests inject a fake Data Lake service client so they exercise the
real lease logic without Azure.
"""

from __future__ import annotations

from typing import ClassVar

import pytest
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)
from azure.core.pipeline.transport import HttpResponse, HttpTransport
from azure.storage.filedatalake import DataLakeFileClient

from storage.locking import (
    LEASE_DURATION_SECONDS,
    LeaseLostError,
    MonotonicFenceAllocator,
    RunLock,
)
from storage.onelake_documents import OneLakeDocumentStore

ROOT = "abfss://ws-aiops@onelake.dfs.fabric.microsoft.com/lakehouse/Files/aiops"


class _FakeLease:
    """Stands in for the service-side lease: one holder at a time per file."""

    holders: ClassVar[dict[str, object]] = {}

    def __init__(self, file_client):
        self._client = file_client
        self.duration = None
        self.id = "test-lease"

    def acquire(self, lease_duration):
        if _FakeLease.holders.get(self._client.path) is not None:
            error = HttpResponseError("LeaseAlreadyPresent")
            error.status_code = 409
            error.error_code = "LeaseAlreadyPresent"
            raise error
        _FakeLease.holders[self._client.path] = self
        self.duration = lease_duration

    def renew(self):
        self._client.renewals += 1

    def release(self):
        _FakeLease.holders.pop(self._client.path, None)


class _FakeFileClient:
    def __init__(self, path, created):
        self.path = path
        self._created = created
        self.renewals = 0

    def exists(self):
        return self.path in self._created

    def create_file(self, **kwargs):
        if self.path in self._created and kwargs.get("if_none_match") == "*":
            error = ResourceModifiedError("condition not met")
            error.status_code = 412
            error.error_code = "ConditionNotMet"
            raise error
        if self.path in self._created:
            _FakeLease.holders.pop(self.path, None)
        self._created.add(self.path)


class _FakeFileSystem:
    def __init__(self, name, created):
        self.name = name
        self._created = created

    def get_file_client(self, path):
        return _FakeFileClient(f"{self.name}/{path}", self._created)


class _FakeService:
    def __init__(self):
        self.created: set[str] = set()
        self.file_systems: list[str] = []

    def get_file_system_client(self, name):
        self.file_systems.append(name)
        return _FakeFileSystem(name, self.created)


@pytest.fixture(autouse=True)
def _reset_leases(monkeypatch):
    _FakeLease.holders = {}
    monkeypatch.setattr(
        "azure.storage.filedatalake.DataLakeLeaseClient", _FakeLease, raising=False
    )


def test_local_root_lock_is_exclusive(tmp_path):
    # Nested deliberately: the inner acquisition must fail while the outer
    # lock is still held.
    with RunLock(tmp_path):  # noqa: SIM117
        with pytest.raises(RuntimeError, match="already running"):
            with RunLock(tmp_path):
                pass


def test_local_lock_is_reacquirable_after_release(tmp_path):
    with RunLock(tmp_path):
        pass
    with RunLock(tmp_path):
        pass


def test_remote_lock_acquires_a_finite_lease():
    service = _FakeService()
    with RunLock(ROOT, service_client=service) as lock:
        assert lock._lease.duration == LEASE_DURATION_SECONDS
    # The workspace is the container; the lakehouse path stays in the key.
    assert service.file_systems == ["ws-aiops"]
    assert service.created == {"ws-aiops/lakehouse/Files/aiops/state/run.lock"}


def test_existing_pointer_lease_never_creates_the_pointer(monkeypatch):
    class ExistingLease(_FakeLease):
        def acquire(self, lease_duration):
            if not self._client.exists():
                raise ResourceNotFoundError("pointer missing")
            super().acquire(lease_duration)

    monkeypatch.setattr("azure.storage.filedatalake.DataLakeLeaseClient", ExistingLease)
    service = _FakeService()
    lock = RunLock(
        ROOT, service_client=service, lock_document="current.json",
        create_if_missing=False,
    )
    with pytest.raises(ResourceNotFoundError), lock:
        pytest.fail("missing pointer must not be created")
    assert not service.created

    service.created.add("ws-aiops/lakehouse/Files/aiops/current.json")
    with lock:
        assert lock.lease_id == "test-lease"
        lock._lease_lost = True
        with pytest.raises(LeaseLostError):
            _ = lock.lease_id
    with pytest.raises(LeaseLostError):
        _ = lock.lease_id


def test_existing_file_lease_rejects_local_roots(tmp_path):
    with pytest.raises(ValueError, match="OneLake root"):
        RunLock(tmp_path, create_if_missing=False)


@pytest.mark.parametrize(
    ("status", "code", "expected_error"),
    [
        (201, None, None),
        (409, "PathAlreadyExists", None),
        (412, "ConditionNotMet", None),
        (412, "LeaseIdMissing", None),
        (409, "PathConflict", ResourceExistsError),
        (412, "LeaseIdMismatch", HttpResponseError),
        (403, "AuthorizationPermissionMismatch", HttpResponseError),
    ],
)
def test_remote_lock_create_uses_conditional_sdk_request(
    monkeypatch, status, code, expected_error
):
    class Response(HttpResponse):
        def __init__(self, request):
            super().__init__(request, None)
            self.status_code = status
            self.headers = {
                "etag": '"created"',
                "x-ms-request-id": "test",
                "content-type": "application/xml",
            }
            if code:
                self.headers["x-ms-error-code"] = code

        def body(self):
            if code:
                return f"<Error><Code>{code}</Code><Message>test</Message></Error>".encode()
            return b""

        def close(self):
            pass

    class Transport(HttpTransport):
        def __init__(self):
            self.request = None

        def send(self, request, **_kwargs):
            self.request = request
            return Response(request)

        def open(self):
            pass

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    class Lease:
        def __init__(self, _file_client):
            pass

        def acquire(self, lease_duration):
            assert lease_duration == LEASE_DURATION_SECONDS

        def release(self):
            pass

    transport = Transport()
    file_client = DataLakeFileClient(
        "https://example.dfs.core.windows.net",
        "workspace",
        "lock",
        credential=None,
        transport=transport,
    )
    lock = RunLock(ROOT)
    monkeypatch.setattr(lock, "_lock_file_client", lambda: file_client)
    monkeypatch.setattr("azure.storage.filedatalake.DataLakeLeaseClient", Lease)

    if expected_error is None:
        with lock:
            pass
    else:
        with pytest.raises(expected_error) as raised, lock:
            pytest.fail("creation failed")
        assert raised.value.error_code == code

    assert transport.request.method == "PUT"
    assert transport.request.headers["If-None-Match"] == "*"


def test_remote_lock_is_exclusive():
    service = _FakeService()
    # Nested deliberately: the inner acquisition must fail while the outer
    # lock is still held.
    with RunLock(ROOT, service_client=service):  # noqa: SIM117
        with pytest.raises(RuntimeError, match="already running"):
            with RunLock(ROOT, service_client=service):
                pass


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (409, "LeaseAlreadyPresent"),
        (409, "LeaseIsBreakingAndCannotBeAcquired"),
        (412, "LeaseIdMissing"),
    ],
)
def test_remote_lock_reports_only_lease_contention_as_busy(monkeypatch, status, code):
    class ContendedLease:
        def __init__(self, _file_client):
            pass

        def acquire(self, lease_duration):
            error = HttpResponseError(code)
            error.status_code = status
            error.error_code = code
            raise error

    monkeypatch.setattr("azure.storage.filedatalake.DataLakeLeaseClient", ContendedLease)
    with pytest.raises(RuntimeError, match="already running"), RunLock(
        ROOT, service_client=_FakeService()
    ):
        pytest.fail("the lease was contended")


@pytest.mark.parametrize("conflict", ["exists", "condition", "lease"])
def test_remote_lock_creation_race_preserves_incumbent_lease(monkeypatch, conflict):
    service = _FakeService()
    path = "ws-aiops/lakehouse/Files/aiops/state/run.lock"
    incumbent = object()

    class RacingFile(_FakeFileClient):
        def exists(self):
            return False

        def create_file(self, **kwargs):
            self._created.add(self.path)
            _FakeLease.holders[self.path] = incumbent
            if kwargs.get("if_none_match") == "*":
                if conflict == "exists":
                    error = ResourceExistsError("already exists")
                    error.status_code = 409
                    error.error_code = "PathAlreadyExists"
                elif conflict == "condition":
                    error = ResourceModifiedError("condition not met")
                    error.status_code = 412
                    error.error_code = "ConditionNotMet"
                else:
                    error = HttpResponseError("leased")
                    error.status_code = 412
                    error.error_code = "LeaseIdMissing"
                raise error
            _FakeLease.holders.pop(self.path)

    file_client = RacingFile(path, service.created)
    lock = RunLock(ROOT, service_client=service)
    monkeypatch.setattr(lock, "_lock_file_client", lambda: file_client)

    with pytest.raises(RuntimeError, match="already running"), lock:
        pytest.fail("the existing lease was broken")

    assert _FakeLease.holders[path] is incumbent


@pytest.mark.parametrize("failure", ["authorization", "timeout"])
def test_remote_lock_surfaces_non_contention_acquisition_failures(monkeypatch, failure):
    service = _FakeService()
    if failure == "authorization":
        error = HttpResponseError("authorization denied")
        error.status_code = 403
        error.error_code = "AuthorizationPermissionMismatch"
    else:
        error = TimeoutError("service timed out")

    class FailingLease:
        def __init__(self, _file_client):
            pass

        def acquire(self, lease_duration):
            raise error

    monkeypatch.setattr(
        "azure.storage.filedatalake.DataLakeLeaseClient", FailingLease, raising=False
    )
    with pytest.raises(type(error)) as raised, RunLock(ROOT, service_client=service):
        pytest.fail("acquisition failed")
    assert raised.value is error


@pytest.mark.parametrize(
    ("status", "code", "error_type"),
    [
        (403, "AuthorizationPermissionMismatch", HttpResponseError),
        (409, "PathConflict", ResourceExistsError),
        (412, "LeaseIdMismatch", ResourceModifiedError),
        (503, "ServerBusy", HttpResponseError),
    ],
)
def test_remote_lock_surfaces_unrelated_create_failures(
    monkeypatch, status, code, error_type
):
    service = _FakeService()
    error = error_type(code)
    error.status_code = status
    error.error_code = code

    class FailingFile(_FakeFileClient):
        def create_file(self, **kwargs):
            raise error

    file_client = FailingFile("lock", service.created)
    lock = RunLock(ROOT, service_client=service)
    monkeypatch.setattr(lock, "_lock_file_client", lambda: file_client)
    with pytest.raises(error_type) as raised, lock:
        pytest.fail("creation failed")
    assert raised.value is error


def test_remote_lock_is_reacquirable_after_release():
    service = _FakeService()
    with RunLock(ROOT, service_client=service):
        pass
    with RunLock(ROOT, service_client=service):
        pass
    # The lock file is kept (only the lease is dropped), so a peer must not
    # recreate it and clobber a lease.
    assert len(service.created) == 1


def test_renew_extends_the_lease():
    service = _FakeService()
    with RunLock(ROOT, service_client=service) as lock:
        lock.renew()
        assert lock._lease._client.renewals == 1


def test_renew_is_a_no_op_for_local_roots(tmp_path):
    with RunLock(tmp_path) as lock:
        lock.renew()


@pytest.mark.parametrize("remote", [False, True])
def test_guard_rejects_writes_before_acquisition_and_after_release(tmp_path, remote):
    lock = RunLock(ROOT, service_client=_FakeService()) if remote else RunLock(tmp_path)
    with pytest.raises(LeaseLostError, match="lease lost"):
        lock.assert_held()
    with lock:
        lock.assert_held()
    with pytest.raises(LeaseLostError, match="lease lost"):
        lock.assert_held()


@pytest.mark.parametrize(
    "root",
    [
        "abfss://ws-aiops@onelake.dfs.fabric.microsoft.com",
        "abfss://@onelake.dfs.fabric.microsoft.com/lakehouse",
    ],
)
def test_unusable_onelake_roots_are_rejected(root):
    with pytest.raises(ValueError), RunLock(root, service_client=_FakeService()):
        pass


def test_failed_renewal_marks_finite_lease_lost_and_does_not_release_peer():
    service = _FakeService()
    lock = RunLock(ROOT, service_client=service)
    lock.__enter__()
    lease = lock._lease
    releases: list[str] = []

    def fail_renew():
        raise RuntimeError("LeaseLost")

    def record_release():
        releases.append("released")

    lease.renew = fail_renew
    lease.release = record_release

    with pytest.raises(LeaseLostError, match="lease lost"):
        lock.renew()
    assert lock.lease_lost is True
    with pytest.raises(LeaseLostError, match="lease lost"):
        lock.assert_held()

    lock.__exit__(None, None, None)
    assert releases == []


def test_fence_allocation_is_monotonic_across_allocator_instances(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)

    first = MonotonicFenceAllocator(documents).allocate(
        scope="tenant-1/subscription-1",
        owner_id="writer-1",
    )
    second = MonotonicFenceAllocator(
        OneLakeDocumentStore(tmp_path)
    ).allocate(
        scope="tenant-1/subscription-1",
        owner_id="writer-2",
    )

    assert first.value == 1
    assert second.value == 2
    assert second.owner_id == "writer-2"
