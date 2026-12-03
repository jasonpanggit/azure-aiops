"""Investigation storage isolates atomic writes from unrelated document stores."""

import json

import pytest
from azure.core.exceptions import ResourceNotFoundError
from test_onelake_atomic_replacement import Filesystem

from operations.investigation_thread_store import (
    configure_thread_store,
    investigation_thread_store,
)
from storage.document_errors import DocumentConflictError
from storage.investigation_documents import AtomicInvestigationDocuments
from storage.onelake_documents import OneLakeDocumentStore


def _documents(tmp_path, filesystem):
    base = OneLakeDocumentStore(tmp_path)
    base.is_remote = True
    base._base = "lake"
    base._file_system_client = filesystem
    return base, AtomicInvestigationDocuments(base)


def test_only_continuity_receives_the_atomic_adapter(tmp_path):
    base, _ = _documents(tmp_path, Filesystem())
    configure_thread_store(base)
    try:
        adapted = investigation_thread_store().documents
        assert isinstance(adapted, AtomicInvestigationDocuments)
        assert adapted._base is base
    finally:
        configure_thread_store(None)


def test_atomic_adapter_creates_and_updates_complete_documents(tmp_path):
    filesystem = Filesystem()
    del filesystem.files["lake/state.json"]
    filesystem.expected_destination = None
    _, documents = _documents(tmp_path, filesystem)
    documents.create_only("state.json", {"revision": 1})
    assert documents.read_or_raise("state.json") == {"revision": 1}
    filesystem.expected_destination = filesystem.files["lake/state.json"]
    documents.write("state.json", {"revision": 2}, expected_revision=1)
    assert documents.read_or_raise("state.json") == {"revision": 2}


def test_atomic_adapter_rejects_stale_or_concurrently_replaced_documents(tmp_path):
    filesystem = Filesystem()
    _, documents = _documents(tmp_path, filesystem)
    with pytest.raises(DocumentConflictError):
        documents.write("state.json", {"revision": 2}, expected_revision=0)

    def replace_before_commit(_path):
        filesystem.files["lake/state.json"] = (
            b'{"revision":2,"competitor":true}',
            '"competitor"',
        )

    filesystem.before_rename = replace_before_commit
    with pytest.raises(DocumentConflictError):
        documents.write("state.json", {"revision": 2}, expected_revision=1)
    assert json.loads(filesystem.files["lake/state.json"][0]) == {
        "revision": 2,
        "competitor": True,
    }


def test_atomic_adapter_surfaces_non_path_not_found_failures(tmp_path):
    class Unavailable:
        def get_file_client(self, _path):
            class File:
                def get_file_properties(self):
                    error = ResourceNotFoundError("unavailable")
                    error.status_code = 404
                    error.error_code = "CapacityNotActive"
                    raise error

            return File()

    _, documents = _documents(tmp_path, Unavailable())
    with pytest.raises(ResourceNotFoundError):
        documents.read_or_raise("state.json")
    with pytest.raises(ResourceNotFoundError):
        documents.write("state.json", {"revision": 1}, expected_revision=0)
