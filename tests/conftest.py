import gzip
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
from limitbreak.db import db  # noqa: E402
from limitbreak.ratelimit import breaker, limiter  # noqa: E402
from limitbreak.server import app  # noqa: E402

ARTICLE = """<!doctype html><html lang="en"><head><title>Fallback title</title>
<meta property="og:title" content="A real headline">
<meta name="description" content="What it is about">
<link rel="canonical" href="/article">
<script type="application/ld+json">{"@type": "Article", "author": {"name": "Ada"},
"datePublished": "2026-01-02"}</script></head><body>
<nav><a href="/home">Home</a> menu that is not content</nav>
<article><h1>A real headline</h1>
<p>The first paragraph is long enough to count as the main text of this page, and it goes on.</p>
<p>The second paragraph is also long enough to count, with a <a href="/more">link</a> in it,
and a few more words so the article block is clearly larger than anything around it.</p>
<figure><img src="/cat.png" alt="cat"><figcaption>A cat</figcaption></figure>
<table><tr><th>name</th><th>n</th></tr><tr><td>a</td><td>1</td></tr></table>
<ul><li>one</li><li>two</li></ul></article>
<footer>Footer words</footer></body></html>"""

DOCUMENTS = {
    "/app": ("text/html", b"""<!doctype html><html><body><div id="out"></div><script>
document.getElementById('out').innerHTML = '<p id="done">made by script</p>';
</script></body></html>"""),
    "/probe": ("text/html", b"""<!doctype html><html><body><script>
fetch(location.href.replace('site.test', '127.0.0.1').replace('probe', 'secret'),
      {mode: 'no-cors'}).catch(() => {});
new Image().src = location.href.replace('site.test', '127.0.0.1').replace('probe', 'secret');
</script></body></html>"""),
    "/article": ("text/html; charset=utf-8", ARTICLE.encode()),
    "/data.json": ("application/json", b'{"a": [1, 2]}'),
    "/feed": ("application/rss+xml", b"""<?xml version="1.0"?><rss version="2.0"><channel>
<title>News</title><item><title>One</title><link>https://example.com/1</link>
<pubDate>Mon, 05 Jan 2026 10:00:00 GMT</pubDate></item></channel></rss>"""),
    "/sitemap.xml": ("application/xml", b"""<?xml version="1.0"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://example.com/a</loc><lastmod>2026-01-01</lastmod></url></urlset>"""),
    "/xxe": ("application/xml", b"""<?xml version="1.0"?>
<!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><r><v>&x;</v></r>"""),
    "/table.csv": ("text/csv", b"name,score\nada,10\nbob,7\n"),
    "/notes.txt": ("text/plain", b"just some words"),
    "/blob": ("application/octet-stream", b"\x00\x01\x02"),
}


class Upstream(BaseHTTPRequestHandler):
    """A tiny site on localhost, so the tests never touch the network."""

    hits: dict = {}
    deliveries: list = []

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
        elif path == "/redirect-private":
            status, headers = 302, [("location", "http://10.0.0.1/admin")]
        elif path == "/gate" and "passed=1" not in self.headers.get("cookie", ""):
            status, headers = 403, [("content-type", "text/html"), ("cf-mitigated", "challenge")]
            body = (b"<html><title>Just a moment...</title><body class='cf-challenge-running'>"
                    b"<button onclick=\"document.cookie='passed=1; path=/';location.reload()\">"
                    b"I am here</button></body></html>")
        elif path == "/gate":
            body = b"<html><body><h1>welcome in</h1></body></html>"
            headers = [("content-type", "text/html")]
        elif path == "/checkbox":
            status, headers = 403, [("content-type", "text/html"), ("cf-mitigated", "challenge")]
            body = (b"<html><title>Just a moment...</title><body class='cf-challenge-running'>"
                    b"<input type=checkbox onclick=\"document.title='was-'+'pressed'\">"
                    b"</body></html>")
        elif path == "/challenge":
            status, headers = 403, [("cf-mitigated", "challenge")]
            body = b"<html><title>Just a moment...</title></html>"
        elif path == "/hook":
            Upstream.deliveries.append((dict(self.headers), sent))
            body = b"ok"
        elif path == "/bomb":
            body = gzip.compress(b"0" * (3 * 1024 * 1024))
            headers = [("content-encoding", "gzip")]
        elif path in DOCUMENTS:
            content_type, body = DOCUMENTS[path]
            headers = [("content-type", content_type)]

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
    Upstream.deliveries.clear()
    for table in ("cache", "proxies", "proxy_hosts", "sessions", "jobs", "job_items",
                  "schedules", "handoffs", "profiles", "domain_budgets", "request_logs",
                  "events"):
        db.run(f"DELETE FROM {table}")
    breaker.reset()
    limiter.reset()


@pytest.fixture
def hits():
    return Upstream.hits


@pytest.fixture
def deliveries():
    return Upstream.deliveries
