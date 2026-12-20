from __future__ import annotations

import importlib.util
import io
import json
import sys
import urllib.error
import urllib.request
from email.message import Message
from http.client import BadStatusLine, IncompleteRead
from pathlib import Path
from types import ModuleType

import pytest


def _load_module() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "audit_onelake_delta_log.py"
    spec = importlib.util.spec_from_file_location("audit_onelake_delta_log", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


audit_log = _load_module()


def _commit(version: int, modified: str = "") -> dict[str, str]:
    return {"name": f"lake/Tables/t/_delta_log/{version:020d}.json", "lastModified": modified}


class _Fetcher:
    """Serves a directory listing (optionally paged) and records every URL requested."""

    def __init__(self, pages: list[list[dict[str, str]]], checkpoint: bytes | Exception = b'{"version":10}') -> None:
        self.pages = pages
        self.checkpoint = checkpoint
        self.urls: list[str] = []

    def __call__(self, url: str) -> tuple[bytes, dict[str, str]]:
        self.urls.append(url)
        if url.endswith("/_last_checkpoint"):
            if isinstance(self.checkpoint, Exception):
                raise self.checkpoint
            return self.checkpoint, {}
        index = 0
        if "continuation=" in url:
            index = int(url.split("continuation=")[1].split("&")[0].removeprefix("page"))
        headers = {"X-MS-Continuation": f"page{index + 1}"} if index + 1 < len(self.pages) else {}
        return json.dumps({"paths": self.pages[index]}).encode(), headers


def test_summary_reports_gaps_missing_versions_and_ages() -> None:
    summary = audit_log.summarize_log(
        [_commit(0, "2026-01-01"), _commit(1, "2026-01-02"), _commit(4, "2026-01-05"), _commit(5, "2026-01-06")],
        expect_versions=(2, 5),
    )

    assert summary.versions == (0, 1, 4, 5)
    assert summary.gaps == ((1, 4),)
    assert summary.missing == (2, 3)
    assert summary.expected_present == {2: False, 5: True}
    assert summary.oldest_json == (f"{0:020d}.json", "2026-01-01T00:00:00+00:00")
    assert summary.newest_json == (f"{5:020d}.json", "2026-01-06T00:00:00+00:00")


def test_checkpoints_and_unrelated_entries_are_not_counted_as_commits() -> None:
    summary = audit_log.summarize_log(
        [
            _commit(0),
            {"name": f"lake/Tables/t/_delta_log/{10:020d}.checkpoint.parquet"},
            {"name": "lake/Tables/t/_delta_log/_last_checkpoint"},
            {"name": "lake/Tables/t/_delta_log/_staged_commits"},
        ]
    )

    assert summary.versions == (0,)
    assert summary.checkpoints == (10,)
    assert summary.other_entries == 2
    assert summary.missing == ()


def test_large_version_gap_reports_the_total_without_materializing_it() -> None:
    next_version = 10**12
    summary = audit_log.summarize_log([_commit(0), _commit(next_version)])

    assert summary.gaps == ((0, next_version),)
    assert summary.missing_count == next_version - 1
    assert summary.missing == tuple(range(1, 26))


def test_listing_follows_the_continuation_header_across_pages() -> None:
    fetch = _Fetcher([[_commit(0), _commit(1)], [_commit(2)]])

    summary, _ = audit_log.audit(fetch, "ws", "lake", "t")

    assert summary.versions == (0, 1, 2)
    assert sum("resource=filesystem" in url for url in fetch.urls) == 2


def test_audit_only_issues_get_requests_for_the_listing_and_last_checkpoint() -> None:
    fetch = _Fetcher([[_commit(0), {"name": f"lake/Tables/t/_delta_log/{0:020d}.checkpoint.parquet"}]])

    _, last_checkpoint = audit_log.audit(fetch, "ws", "lake", "t")

    assert last_checkpoint == '{"version":10}'
    assert len(fetch.urls) == 2
    assert all(url.startswith("https://onelake.dfs.fabric.microsoft.com/ws") for url in fetch.urls)
    assert not any("/Tables/t/part-" in url or url.endswith(".parquet") for url in fetch.urls)


def test_an_unreadable_last_checkpoint_is_reported_without_failing() -> None:
    fetch = _Fetcher([[{"name": f"lake/Tables/t/_delta_log/{0:020d}.checkpoint.parquet"}]], checkpoint=OSError("boom"))

    summary, last_checkpoint = audit_log.audit(fetch, "ws", "lake", "t")

    assert last_checkpoint is None
    assert "unreadable" in audit_log.render("t", summary, last_checkpoint)


@pytest.mark.parametrize("value", ["a/b", "a?x=1", "a#f", "..", "a/../b", "", "a\\b", "a%2fb", "https://evil"])
def test_path_components_that_could_redirect_the_request_are_rejected(value: str) -> None:
    fetch = _Fetcher([[]])

    with pytest.raises(ValueError):
        audit_log.audit(fetch, value, "lake", "t")
    with pytest.raises(ValueError):
        audit_log.audit(fetch, "ws", "lake", value)
    assert fetch.urls == []


def test_exit_code_is_nonzero_only_when_versions_are_missing_or_expected_versions_are_absent() -> None:
    clean = _Fetcher([[_commit(0), _commit(1)]])
    gappy = _Fetcher([[_commit(0), _commit(2)]])

    assert audit_log.main(["ws", "lake", "t"], fetch=clean) == 0
    assert audit_log.main(["ws", "lake", "t", "--expect-version", "1"], fetch=clean) == 0
    assert audit_log.main(["ws", "lake", "t", "--expect-version", "7"], fetch=clean) == 1
    assert audit_log.main(["ws", "lake", "t"], fetch=gappy) == 1


def test_a_failed_read_points_at_the_capacity_state_without_offering_to_change_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def failing(url: str) -> tuple[bytes, dict[str, str]]:
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)  # type: ignore[arg-type]

    assert audit_log.main(["ws", "lake", "t"], fetch=failing) == 3
    err = capsys.readouterr().err
    assert "capacity" in err and "paused" in err
    assert "does not change the capacity" in err


def test_an_invalid_component_exits_with_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert audit_log.main(["ws/evil", "lake", "t"], fetch=_Fetcher([[]])) == 2
    assert "not allowed" in capsys.readouterr().err


@pytest.mark.parametrize("args", [[], ["--json"]])
def test_output_excludes_unrecognized_service_content(args: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    sentinel = "SYNTHETIC_PRIVATE_ROW"
    fetch = _Fetcher(
        [
            [
                _commit(0, f"Fri, 02 Jan 2026 10:00:00 GMT {sentinel}"),
                {"name": f"lake/Tables/t/_delta_log/{sentinel}.checkpoint.parquet"},
                {"name": f"lake/Tables/t/_delta_log/{0:020d}.checkpoint.parquet"},
            ]
        ],
        checkpoint=json.dumps({"version": 10, "unexpected": sentinel}).encode(),
    )

    assert audit_log.main(["ws", "lake", "t", *args], fetch=fetch) == 0
    out, err = capsys.readouterr()
    assert not err
    assert sentinel not in out
    if args:
        payload = json.loads(out)
        assert payload["summary"]["versions"] == [0]
        assert payload["summary"]["other_entries"] == 1
        assert json.loads(payload["last_checkpoint"]) == {"version": 10}
    else:
        assert "other entries: 1" in out
        assert '_last_checkpoint: {"version":10}' in out


def test_non_metadata_checkpoint_body_is_never_echoed(capsys: pytest.CaptureFixture[str]) -> None:
    fetch = _Fetcher(
        [[_commit(0), {"name": f"lake/Tables/t/_delta_log/{0:020d}.checkpoint.parquet"}]],
        checkpoint=b'{"version":"SYNTHETIC_PRIVATE_ROW"}',
    )

    assert audit_log.main(["ws", "lake", "t"], fetch=fetch) == 0
    out, err = capsys.readouterr()
    assert "_last_checkpoint: unreadable" in out
    assert "SYNTHETIC_PRIVATE_ROW" not in out + err


def test_rfc_1123_modified_times_are_ordered_chronologically_not_alphabetically() -> None:
    summary = audit_log.summarize_log(
        [
            _commit(0, "Mon, 05 Jan 2026 10:00:00 GMT"),
            _commit(1, "Fri, 02 Jan 2026 10:00:00 GMT"),
            _commit(2, "Sun, 04 Jan 2026 10:00:00 GMT"),
        ]
    )

    assert summary.oldest_json == (f"{1:020d}.json", "2026-01-02T10:00:00+00:00")
    assert summary.newest_json == (f"{0:020d}.json", "2026-01-05T10:00:00+00:00")


def test_a_repeated_continuation_token_stops_the_listing() -> None:
    def looping(url: str) -> tuple[bytes, dict[str, str]]:
        return json.dumps({"paths": []}).encode(), {"x-ms-continuation": "same"}

    with pytest.raises(ValueError, match="repeated a continuation token"):
        audit_log.list_directory(looping, "ws", "lake/Tables/t/_delta_log")


def test_the_listing_is_capped_at_a_maximum_number_of_pages() -> None:
    counter = {"n": 0}

    def endless(url: str) -> tuple[bytes, dict[str, str]]:
        counter["n"] += 1
        return json.dumps({"paths": []}).encode(), {"x-ms-continuation": f"token-{counter['n']}"}

    with pytest.raises(ValueError, match="exceeded"):
        audit_log.list_directory(endless, "ws", "lake/Tables/t/_delta_log")
    assert counter["n"] == audit_log.MAX_LISTING_PAGES


def test_names_with_spaces_are_quoted_in_the_request_path() -> None:
    fetch = _Fetcher([[{"name": f"lake/Tables/t/_delta_log/{0:020d}.checkpoint.parquet"}]])

    audit_log.audit(fetch, "my ws", "lake house", "t")

    assert all(" " not in url for url in fetch.urls)
    assert fetch.urls[0].startswith("https://onelake.dfs.fabric.microsoft.com/my%20ws?")
    assert "/lake%20house/Tables/t/_delta_log/_last_checkpoint" in fetch.urls[1]


@pytest.mark.parametrize(
    "error",
    [urllib.error.URLError("dns"), TimeoutError("slow"), json.JSONDecodeError("bad", "x", 0)],
)
def test_transport_and_decoding_failures_exit_cleanly(error: Exception, capsys: pytest.CaptureFixture[str]) -> None:
    def failing(url: str) -> tuple[bytes, dict[str, str]]:
        raise error

    assert audit_log.main(["ws", "lake", "t"], fetch=failing) == 3
    err = capsys.readouterr().err
    assert "reading OneLake failed" in err or "not valid JSON" in err


def test_an_empty_log_is_reported_and_fails_the_check(capsys: pytest.CaptureFixture[str]) -> None:
    assert audit_log.main(["ws", "lake", "t"], fetch=_Fetcher([[]])) == 1
    assert "no commit files" in capsys.readouterr().err


def test_commit_names_with_non_ascii_digits_are_not_commits() -> None:
    summary = audit_log.summarize_log([{"name": "lake/Tables/t/_delta_log/" + "٠" * 20 + ".json"}])

    assert summary.versions == ()


def test_bearer_requests_target_only_onelake_and_never_follow_redirects(monkeypatch) -> None:
    from azure import identity

    requests = []
    scopes = []
    token = "synthetic-offline-bearer"
    open_url = urllib.request.build_opener

    class Credential:
        def get_token(self, scope):
            scopes.append(scope)
            return type("AccessToken", (), {"token": token})()

    class OfflineHttp(urllib.request.HTTPHandler):
        def http_open(self, request):
            raise AssertionError("The audit attempted to use HTTP")

    class OfflineHttps(urllib.request.HTTPSHandler):
        def https_open(self, request):
            requests.append(request)
            assert request.type == "https"
            headers = Message()
            if request.selector.endswith("/_last_checkpoint"):
                headers["Location"] = "https://elsewhere.example/redirect"
                response = urllib.response.addinfourl(io.BytesIO(b""), headers, request.full_url, 302)
                response.msg = "Found"
            else:
                body = json.dumps(
                    {
                        "paths": [_commit(0), {"name": f"lake/Tables/t/_delta_log/{0:020d}.checkpoint.parquet"}],
                    }
                ).encode()
                response = urllib.response.addinfourl(io.BytesIO(body), headers, request.full_url, 200)
                response.msg = "OK"
            return response

    monkeypatch.setattr(identity, "DefaultAzureCredential", Credential)
    monkeypatch.setattr(
        urllib.request, "build_opener", lambda *handlers: open_url(*handlers, OfflineHttp(), OfflineHttps())
    )
    fetch = audit_log._token_fetch()

    for url in (
        "http://onelake.dfs.fabric.microsoft.com/ws",
        "https://elsewhere.example/ws",
        "https://onelake.dfs.fabric.microsoft.com@elsewhere.example/ws",
    ):
        with pytest.raises(ValueError):
            fetch(url)
    assert not scopes
    assert not requests

    summary, checkpoint = audit_log.audit(fetch, "ws", "lake", "t")
    assert summary.versions == (0,)
    assert checkpoint is None
    assert scopes == ["https://storage.azure.com/.default"] * 2
    assert [request.get_method() for request in requests] == ["GET", "GET"]
    assert all(request.host == "onelake.dfs.fabric.microsoft.com" for request in requests)
    assert all(request.get_header("Authorization") == f"Bearer {token}" for request in requests)


@pytest.mark.parametrize("error", [BadStatusLine("SYNTHETIC_PRIVATE_ROW"), IncompleteRead(b"SYNTHETIC_PRIVATE_ROW")])
@pytest.mark.parametrize("at_checkpoint", [False, True])
def test_protocol_errors_do_not_echo_service_content(monkeypatch, capsys, error, at_checkpoint) -> None:
    from azure import identity
    from azure.core.credentials import AccessToken

    class Credential:
        def get_token(self, scope):
            return AccessToken("synthetic-offline-bearer", 0)

    class Opener:
        def open(self, request, *, timeout):
            if at_checkpoint and not request.full_url.endswith("/_last_checkpoint"):
                body = json.dumps(
                    {"paths": [_commit(0), {"name": f"lake/Tables/t/_delta_log/{0:020d}.checkpoint.parquet"}]}
                ).encode()
                return urllib.response.addinfourl(io.BytesIO(body), Message(), request.full_url, 200)
            raise error

    monkeypatch.setattr(identity, "DefaultAzureCredential", Credential)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: Opener())

    assert audit_log.main(["ws", "lake", "t"]) == (0 if at_checkpoint else 3)
    out, err = capsys.readouterr()
    assert "SYNTHETIC_PRIVATE_ROW" not in out + err
    if at_checkpoint:
        assert "_last_checkpoint: unreadable" in out
    else:
        assert "reading OneLake failed" in err
