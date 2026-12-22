from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / ".github/skills/playwright-edge-live/scripts/edge-session.cjs"
MAC_EDGE = Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
EDGE_COMMAND = shutil.which("microsoft-edge") or shutil.which("microsoft-edge-stable")
EDGE = MAC_EDGE if MAC_EDGE.is_file() else Path(EDGE_COMMAND) if EDGE_COMMAND else None
NODE = shutil.which("node")
PLAYWRIGHT = ROOT / "web/node_modules/@playwright/test"
pytestmark = pytest.mark.skipif(
    sys.platform not in {"darwin", "linux"}, reason="The Edge controller requires Unix-domain sockets",
)


def _run(session_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(NODE), str(CONTROLLER), *args],
        cwd=ROOT,
        env={**os.environ, "PLAYWRIGHT_EDGE_SESSION_DIR": str(session_dir)},
        capture_output=True,
        text=True,
        timeout=40,
        check=False,
    )


def _status(session_dir: Path) -> dict:
    result = _run(session_dir, "status")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _call(session_dir: Path, **payload: object) -> dict:
    result = _run(session_dir, "call", json.dumps(payload))
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _wait_ready(session_dir: Path, processes: list[subprocess.Popen]) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        result = _run(session_dir, "status")
        if result.returncode == 0:
            status = json.loads(result.stdout)
            if status["state"] == "ready":
                return status
        if all(process.poll() is not None for process in processes):
            output = [process.communicate() for process in processes]
            pytest.fail(f"Every Edge controller exited before becoming ready: {output}")
        time.sleep(0.1)
    pytest.fail("Edge controller did not become ready")


def _start(
    session_dir: Path, *args: str, extra_env: dict[str, str] | None = None,
) -> subprocess.Popen:
    return subprocess.Popen(
        [str(NODE), str(CONTROLLER), "serve", *args],
        cwd=ROOT,
        env={**os.environ, "PLAYWRIGHT_EDGE_SESSION_DIR": str(session_dir), **(extra_env or {})},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _stop(session_dir: Path, process: subprocess.Popen) -> None:
    if process.poll() is None:
        _run(session_dir, "stop")
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)


class _PageHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/login"):
            body = '<h1>Sign in</h1><input type="password" aria-label="Password">'
        elif self.path.startswith("/account"):
            body = '<label for="username">Username</label><input id="username" autocomplete="username">'
        else:
            body = (
                "<h1>Live test page</h1>"
                '<label for="search">Search</label><input id="search">'
                '<button onclick="this.textContent=\'Detail opened\'">Open detail</button>'
            )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, _format: str, *_args: object) -> None:
        pass


@pytest.fixture
def web_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def session_dir():
    with tempfile.TemporaryDirectory(prefix="edge-test-", dir="/tmp") as directory:
        yield Path(directory) / "session"


@pytest.fixture
def delayed_web_url():
    requested = threading.Event()
    release = threading.Event()

    class DelayedHandler(_PageHandler):
        def do_GET(self) -> None:
            requested.set()
            release.wait(timeout=30)
            super().do_GET()

    server = ThreadingHTTPServer(("127.0.0.1", 0), DelayedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requested, release
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


requires_edge = pytest.mark.skipif(
    not NODE or not EDGE or not PLAYWRIGHT.is_dir(),
    reason="Installed Node, the web Playwright dependency, and Microsoft Edge are required",
)
requires_playwright = pytest.mark.skipif(
    not NODE or not PLAYWRIGHT.is_dir(),
    reason="Installed Node and the web Playwright dependency are required",
)


@pytest.mark.skipif(not NODE, reason="Node is required")
def test_missing_or_untrusted_session_does_not_start_a_browser(session_dir: Path) -> None:
    assert _run(session_dir, "status").returncode != 0
    result = _run(session_dir, "serve", "--cdp", "http://example.com:9222")
    assert result.returncode != 0
    assert not session_dir.exists()

    session_dir.mkdir(mode=0o700)
    lock = session_dir / "owner.json"
    lock.write_text('{"pid":999999,"session_id":"stale"}')
    result = _run(session_dir, "serve", "--url", "http://127.0.0.1:1234", "--headless")
    assert result.returncode != 0
    assert "inspect its owner" in result.stderr
    assert lock.read_text() == '{"pid":999999,"session_id":"stale"}'
    assert not (session_dir / "edge.sock").exists()


@pytest.mark.skipif(not NODE, reason="Node is required")
def test_existing_non_socket_path_is_preserved(session_dir: Path) -> None:
    session_dir.mkdir(mode=0o700)
    socket = session_dir / "edge.sock"
    socket.write_text("do not remove")
    result = _run(session_dir, "serve", "--url", "http://127.0.0.1:1234", "--headless")
    assert result.returncode != 0
    assert socket.read_text() == "do not remove"
    assert not (session_dir / "owner.json").exists()


@pytest.mark.skipif(not NODE, reason="Node is required")
def test_dangling_socket_symlink_is_preserved(session_dir: Path) -> None:
    session_dir.mkdir(mode=0o700)
    socket_path = session_dir / "edge.sock"
    socket_path.symlink_to(session_dir / "missing")
    result = _run(session_dir, "serve", "--url", "http://127.0.0.1:1234", "--headless")
    assert result.returncode != 0
    assert "existing socket" in result.stderr
    assert socket_path.is_symlink()
    assert not (session_dir / "owner.json").exists()


@pytest.mark.skipif(not NODE, reason="Node is required")
def test_overlong_socket_path_fails_before_creating_a_session(session_dir: Path) -> None:
    long_dir = session_dir / ("a" * 100)
    result = _run(long_dir, "serve", "--url", "http://127.0.0.1:1234", "--headless")
    assert result.returncode != 0
    assert "session path is too long" in result.stderr
    assert not long_dir.exists()


@requires_playwright
def test_failed_attachment_never_launches_another_browser(session_dir: Path, web_url: str) -> None:
    result = _run(session_dir, "serve", "--cdp", web_url)
    assert result.returncode != 0
    assert "no browser was opened" in result.stderr
    assert not (session_dir / "owner.json").exists()
    assert not (session_dir / "edge.sock").exists()


@pytest.mark.skipif(not NODE, reason="Node is required")
def test_failed_browser_close_retains_lock_to_prevent_duplicate_launches(session_dir: Path) -> None:
    preload = session_dir.parent / "fake-playwright.cjs"
    preload.write_text(
        """
const Module = require("node:module");
const originalLoad = Module._load;
const page = { isClosed: () => false, url: () => "http://127.0.0.1:1234/app", goto: async () => {} };
const context = { newPage: async () => page, pages: () => [page] };
const browser = {
  isConnected: () => true,
  newContext: async () => context,
  contexts: () => [context],
  once: () => {},
  close: async () => { throw Object.assign(new Error("close failed"), { code: "EFAKE" }); },
};
Module._load = function(request, parent, isMain) {
  if (request === "@playwright/test") return { chromium: { launch: async () => browser } };
  return originalLoad.call(this, request, parent, isMain);
};
"""
    )
    process = _start(
        session_dir, "--url", "http://127.0.0.1:1234/app", "--headless",
        extra_env={"NODE_OPTIONS": f"--require={preload}"},
    )
    try:
        _wait_ready(session_dir, [process])
        stopped = _run(session_dir, "stop")
        assert stopped.returncode == 0, stopped.stderr
        process.wait(timeout=10)
        assert process.returncode != 0
        assert process.stderr is not None
        assert "owner lock was retained" in process.stderr.read()
        assert (session_dir / "owner.json").exists()
        assert not (session_dir / "edge.sock").exists()

        repeated = _run(session_dir, "serve", "--url", "http://127.0.0.1:1234/app", "--headless")
        assert repeated.returncode != 0
        assert "inspect its owner" in repeated.stderr
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


@requires_edge
def test_managed_edge_is_reused_and_sign_in_is_left_to_user(
    session_dir: Path, web_url: str,
) -> None:
    process = _start(session_dir, "--url", f"{web_url}/app", "--headless")
    try:
        initial = _wait_ready(session_dir, [process])
        assert initial["mode"] == "managed"
        assert initial["initial_navigation_failed"] is False
        assert initial["pages"] == [{"index": 0, "url": f"{web_url}/app"}]
        assert (session_dir / "owner.json").stat().st_mode & 0o777 == 0o600
        assert (session_dir / "edge.sock").stat().st_mode & 0o777 == 0o600

        repeated = _run(session_dir, "serve", "--url", f"{web_url}/other", "--headless")
        assert repeated.returncode == 0, repeated.stderr
        assert json.loads(repeated.stdout)["session_id"] == initial["session_id"]
        assert _status(session_dir)["pages"] == initial["pages"]

        other = _call(session_dir, action="new-tab", url=f"{web_url}/other")
        assert other == {"page": 1, "url": f"{web_url}/other"}
        _call(session_dir, action="fill", page=0, name="Search", value="sample")
        _call(session_dir, action="click", page=0, role="button", name="Open detail")
        snapshot = _call(session_dir, action="snapshot", page=0)["snapshot"]
        assert "Live test page" in snapshot
        assert "Detail opened" in snapshot
        assert "sample" in snapshot

        rejected = _run(
            session_dir, "call",
            json.dumps({"action": "navigate", "page": 0, "url": f"{web_url}/app?code=secret"}),
        )
        assert rejected.returncode != 0
        assert "secret" not in rejected.stderr
        assert _status(session_dir)["pages"][0] == initial["pages"][0]

        _call(session_dir, action="navigate", page=0, url=f"{web_url}/account")
        denied = _run(
            session_dir, "call",
            json.dumps({"action": "fill", "page": 0, "name": "Username", "value": "private"}),
        )
        assert denied.returncode != 0
        assert "user must enter credentials" in denied.stderr
        assert "private" not in denied.stderr

        _call(session_dir, action="navigate", page=0, url=f"{web_url}/login")
        denied = _run(session_dir, "call", json.dumps({"action": "snapshot", "page": 0}))
        assert denied.returncode != 0
        assert "user must complete sign-in" in denied.stderr
        denied = _run(
            session_dir, "call",
            json.dumps({"action": "navigate", "page": 0, "url": f"{web_url}/app"}),
        )
        assert denied.returncode != 0
        assert "user must complete sign-in" in denied.stderr
        assert _status(session_dir)["pages"][0]["url"] == f"{web_url}/login"

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as idle_client:
            idle_client.connect(str(session_dir / "edge.sock"))
            stopped = _run(session_dir, "stop")
            assert stopped.returncode == 0, stopped.stderr
            process.wait(timeout=10)
            assert process.returncode == 0
    finally:
        _stop(session_dir, process)
    assert not (session_dir / "owner.json").exists()
    assert not (session_dir / "edge.sock").exists()


@requires_edge
def test_concurrent_starts_share_one_edge_session(session_dir: Path, web_url: str) -> None:
    processes = [
        _start(session_dir, "--url", f"{web_url}/app", "--headless"),
        _start(session_dir, "--url", f"{web_url}/app", "--headless"),
    ]
    try:
        status = _wait_ready(session_dir, processes)
        time.sleep(0.3)
        owners = [process for process in processes if process.poll() is None]
        assert len(owners) == 1
        assert status["pid"] == owners[0].pid
        assert len(status["pages"]) == 1
    finally:
        for process in processes:
            _stop(session_dir, process)


@requires_edge
def test_stopping_during_startup_keeps_the_owner_lock_until_browser_closes(
    session_dir: Path, delayed_web_url,
) -> None:
    url, requested, release = delayed_web_url
    process = _start(session_dir, "--url", f"{url}/app", "--headless")
    try:
        assert requested.wait(timeout=15), "Edge did not request the starting page"
        assert _status(session_dir)["state"] == "starting"
        stopped = _run(session_dir, "stop")
        assert stopped.returncode == 0, stopped.stderr

        repeated = _run(session_dir, "serve", "--url", f"{url}/other", "--headless")
        assert repeated.returncode != 0
        assert "session is stopping" in repeated.stderr
        assert _status(session_dir)["state"] == "stopping"
        assert (session_dir / "owner.json").exists()
        assert process.poll() is None

        release.set()
        process.wait(timeout=15)
        assert process.returncode == 0
        assert not (session_dir / "owner.json").exists()
        assert not (session_dir / "edge.sock").exists()
    finally:
        release.set()
        _stop(session_dir, process)


@requires_edge
def test_initial_navigation_failure_is_reported_without_relaunching(session_dir: Path) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        port = unavailable.getsockname()[1]
        process = _start(session_dir, "--url", f"http://127.0.0.1:{port}/app", "--headless")
        try:
            status = _wait_ready(session_dir, [process])
            assert status["initial_navigation_failed"] is True
            assert _status(session_dir)["session_id"] == status["session_id"]
        finally:
            _stop(session_dir, process)
        assert process.stderr is not None
        assert "Initial navigation failed" in process.stderr.read()


@requires_edge
def test_existing_debuggable_edge_is_not_closed_when_controller_stops(
    tmp_path: Path, session_dir: Path,
) -> None:
    profile = tmp_path / "external-profile"
    edge_flags = ["--no-sandbox"] if os.geteuid() == 0 else []
    external = subprocess.Popen(
        [
            str(EDGE), *edge_flags, "--headless", "--no-first-run", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    process = None
    try:
        port_file = profile / "DevToolsActivePort"
        deadline = time.monotonic() + 15
        while not port_file.exists() and time.monotonic() < deadline:
            if external.poll() is not None:
                pytest.fail("External Edge exited before exposing its debugging endpoint")
            time.sleep(0.1)
        assert port_file.exists()
        port = int(port_file.read_text().splitlines()[0])
        process = _start(session_dir, "--cdp", f"http://127.0.0.1:{port}")
        status = _wait_ready(session_dir, [process])
        assert status["mode"] == "attached"
        assert len(status["pages"]) == 1
        assert status["pages"][0]["url"] == "about:blank"
        repeated = _run(session_dir, "serve", "--cdp", f"http://127.0.0.1:{port}")
        assert repeated.returncode == 0, repeated.stderr
        assert json.loads(repeated.stdout)["session_id"] == status["session_id"]
        different = _run(session_dir, "serve", "--cdp", "http://127.0.0.1:1")
        assert different.returncode != 0
        assert "different Edge session" in different.stderr
        assert _status(session_dir)["pages"] == status["pages"]
        _stop(session_dir, process)
        assert external.poll() is None
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5) as response:
            assert json.load(response)["Browser"].startswith("Edg/")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as response:
            assert any(
                page["type"] == "page" and page["url"] == "about:blank"
                for page in json.load(response)
            )
    finally:
        if process is not None:
            _stop(session_dir, process)
        if external.poll() is None:
            external.terminate()
            external.wait(timeout=10)
