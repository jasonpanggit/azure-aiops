from types import SimpleNamespace

import pytest
from azure.core import MatchConditions

from scripts import collect_ontology_evidence as collector


class File:
    def __init__(self, body, size=None):
        self.body = body
        self.size = len(body) if size is None else size
        self.downloads = []

    def get_file_properties(self):
        return SimpleNamespace(size=self.size, etag='"snapshot"')

    def download_file(self, **kwargs):
        self.downloads.append(kwargs)
        return SimpleNamespace(readall=lambda: self.body)


class Client:
    def __init__(self, file):
        self.file = file

    def get_file_client(self, _path):
        return self.file


def test_default_small_document_bound_rejects_before_download():
    file = File(b"{}", size=2_000_001)
    with pytest.raises(collector.EvidenceCollectionError, match="exceeds evidence bound"):
        collector._read_json_document(Client(file), "fixed/document.json")
    assert file.downloads == []


def test_ledger_bound_rejects_128_mib_overflow_before_download():
    bound = 128 * 1024 * 1024
    file = File(b"{}", size=bound + 1)
    with pytest.raises(collector.EvidenceCollectionError, match="exceeds evidence bound"):
        collector._read_json_document(Client(file), "fixed/coordinator-state.json", max_bytes=bound)
    assert file.downloads == []


@pytest.mark.parametrize("name", ["coordinator-state.json", "publisher-dispatches.json"])
@pytest.mark.parametrize("payload_size", [6_377_729, 71_082_179])
def test_larger_ledger_is_complete_bounded_and_snapshot_pinned(name, payload_size):
    body = b'{"data":"' + b"x" * payload_size + b'"}'
    file = File(body)
    bound = 128 * 1024 * 1024
    result = collector._read_json_document(Client(file), f"fixed/{name}", max_bytes=bound)
    assert len(result["data"]) == payload_size
    assert file.downloads == [{
        "offset": 0, "length": bound + 1, "etag": '"snapshot"',
        "match_condition": MatchConditions.IfNotModified,
    }]


@pytest.mark.parametrize("size", [None, 2])
def test_overflow_fails_even_if_metadata_understates_download(size):
    file = File(b'{"large":true}', size=size)
    with pytest.raises(collector.EvidenceCollectionError, match="exceeds evidence bound"):
        collector._read_json_document(Client(file), "fixed/document.json", max_bytes=12)
    assert len(file.downloads) == (0 if size is None else 1)


def test_exact_document_bound_is_accepted():
    body = b'{"a":"x"}'
    file = File(body)
    assert collector._read_json_document(Client(file), "fixed/document.json", max_bytes=len(body)) == {"a": "x"}


def test_snapshot_change_is_not_success_shaped():
    class ChangedFile(File):
        def download_file(self, **kwargs):
            error = RuntimeError("snapshot changed")
            error.status_code = 412
            raise error

    with pytest.raises(collector.EvidenceCollectionError, match="document read failed"):
        collector._read_json_document(Client(ChangedFile(b"{}")), "fixed/document.json")


@pytest.mark.parametrize("etag", [None, "", "  "])
def test_missing_etag_never_starts_an_unpinned_download(etag):
    class UnpinnedFile(File):
        def get_file_properties(self):
            return SimpleNamespace(size=self.size, etag=etag)

    file = UnpinnedFile(b"{}")
    with pytest.raises(collector.EvidenceCollectionError, match="etag unavailable"):
        collector._read_json_document(Client(file), "fixed/document.json")
    assert file.downloads == []


def test_only_the_fixed_coordinator_and_dispatch_ledgers_get_larger_bound(monkeypatch):
    reads = []
    env = {
        f"AIOPS_EVIDENCE_{root.upper()}_{key}_ID": f"{root}-{key}"
        for root in collector.ROOT_NAMES for key in ("WORKSPACE", "LAKEHOUSE")
    }
    monkeypatch.setattr(collector, "FileSystemClient", lambda **_: object())
    monkeypatch.setattr(collector, "_list_fixed_paths", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(collector, "summarize_lifecycle_documents", lambda **_: {})

    def read(_client, path, *, max_bytes=2_000_000):
        reads.append((path, max_bytes))
        return {}

    monkeypatch.setattr(collector, "_read_json_document", read)
    collector._collect_onelake(env, object())
    assert len(reads) == 5
    assert [path for path, bound in reads if bound == 128 * 1024 * 1024] == [
        "state-LAKEHOUSE/Files/aiops/ontology/state/ontology/coordinator-state.json",
        "dispatch-LAKEHOUSE/Files/aiops/ontology/dispatch/ontology/publisher-dispatches.json",
    ]
    assert dict(reads)["command-LAKEHOUSE/Files/aiops/ontology/commands/ontology/command-intake.json"] == 16 * 1024 * 1024
    assert max(bound for _, bound in reads) == 128 * 1024 * 1024
