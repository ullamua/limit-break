import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ.update({
    "LIMITBREAK_DB_PATH": os.path.join(tempfile.mkdtemp(), "test.db"),
    "LIMITBREAK_ENABLE_FREE_PROXIES": "false",
    "LIMITBREAK_API_KEYS": "",
    "LIMITBREAK_ADMIN_KEY": "",
    "LIMITBREAK_HOST": "",
    "LIMITBREAK_PER_HOST_RPS": "1000",
    "LIMITBREAK_PER_HOST_BURST": "1000",
    "LIMITBREAK_RETRY_BACKOFF_BASE": "0",
})

from fastapi.testclient import TestClient  # noqa: E402

from limitbreak.config import settings  # noqa: E402
from limitbreak.db import cache_clear  # noqa: E402
from limitbreak.server import app  # noqa: E402


class Upstream(BaseHTTPRequestHandler):
    """A tiny site on localhost, so the tests never touch the network."""

    hits: dict = {}

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.handle_any()

    def do_POST(self):
        self.handle_any()

    def handle_any(self):
        path = self.path.split("?")[0]
        Upstream.hits[path] = Upstream.hits.get(path, 0) + 1
        sent = self.rfile.read(int(self.headers.get("content-length") or 0))
        status, headers = 200, []
        body = json.dumps({
            "path": self.path,
            "method": self.command,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": sent.decode(),
        }).encode()

        if path == "/cookies":
            headers = [("set-cookie", "a=1; Path=/"), ("set-cookie", "b=2; Path=/")]
        elif path == "/redirect-out":
            status = 302
            headers = [("location", f"http://localhost:{self.server.server_port}/landed")]
        elif path == "/v1":  # stands in for FlareSolverr
            target = json.loads(sent)["url"]
            body = json.dumps({"status": "ok", "solution": {
                "status": 200, "response": "<h1>solved</h1>", "url": target,
                "headers": {}, "cookies": [], "userAgent": "test",
            }}).encode()
            if target.endswith("/broken"):
                body = json.dumps({"status": "error", "message": "no luck"}).encode()
        elif path == "/redirect-file":
            status, headers = 302, [("location", "file:///etc/hostname")]
        elif path == "/error":
            status = 500
        elif path == "/later":
            status, headers = 429, [("retry-after", "3600")]
        elif path == "/soon":
            status, headers = 429, [("retry-after", "0")]
        elif path == "/datadome":
            status, headers = 403, [("x-dd-b", "1")]
        elif path == "/page":
            body = b"<html><h1>Hello</h1><a href='/a'>A</a></html>"
            headers = [("content-type", "text/html")]

        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="session")
def upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(settings, "allow_private_targets", True)
    Upstream.hits.clear()
    cache_clear()


@pytest.fixture
def hits():
    return Upstream.hits
