import asyncio
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from limitbreak import guard, proxies, transport
from limitbreak.cli import main
from limitbreak.config import settings
from limitbreak.db import db
from limitbreak.proxies import pool


class Forwarder(BaseHTTPRequestHandler):
    """A plain HTTP proxy on localhost that notes what passes through it."""

    seen: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        Forwarder.seen.append(self.path)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(self.path, timeout=5) as reply:
            body = reply.read()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.send_header("x-via", "forwarder")
        self.end_headers()
        self.wfile.write(body)


class Refuser(Forwarder):
    def do_GET(self):
        self.send_response(407)
        self.send_header("content-length", "0")
        self.end_headers()


def start(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


@pytest.fixture
def forwarder():
    server, url = start(Forwarder)
    Forwarder.seen.clear()
    yield url
    server.shutdown()


@pytest.fixture
def fake_dns(monkeypatch):
    """Names under .test resolve to this machine and count as public."""
    monkeypatch.setattr(settings, "allow_private_targets", False)
    real_resolve, real_public = guard.resolve, guard.is_public_ip
    monkeypatch.setattr(guard, "resolve", lambda host, port: (
        ["127.0.0.1"] if host.endswith(".test") else real_resolve(host, port)))
    for module in (guard, transport):
        monkeypatch.setattr(module, "is_public_ip",
                            lambda address: address == "127.0.0.1" or real_public(address))


def ask(client, url, **options):
    return client.post("/v1/fetch", json={"url": url, **options})


def test_connection_uses_the_checked_address(client, upstream, fake_dns):
    # pinned.test does not exist, so this only works if the checked address is used.
    port = upstream.rsplit(":", 1)[1]
    reply = ask(client, f"http://pinned.test:{port}/x", use_proxy=False).json()
    assert reply["status"] == 200, reply
    assert json.loads(reply["body"])["headers"]["host"] == f"pinned.test:{port}"


def test_every_redirect_is_checked(client, upstream, fake_dns):
    port = upstream.rsplit(":", 1)[1]
    reply = ask(client, f"http://public.test:{port}/redirect-private", use_proxy=False)
    assert reply.status_code == 400, reply.text
    assert "10.0.0.1 is a private or local address" in reply.json()["detail"]


def test_your_proxy_is_used_and_scored(client, upstream, forwarder):
    pool.add(forwarder, tier="user")
    reply = ask(client, f"{upstream}/a").json()
    assert (reply["status"], reply["proxy"]) == (200, forwarder)
    assert reply["headers"]["x-via"] == "forwarder"
    row = client.get("/v1/proxies").json()[0]
    assert (row["content_success_rate"], row["transport_success_rate"]) == (1.0, 1.0)


def test_public_proxies_never_see_credentials(client, upstream, forwarder, monkeypatch):
    monkeypatch.setattr(settings, "enable_free_proxies", True)
    monkeypatch.setattr(proxies, "is_public_ip", lambda address: True)
    pool.add(forwarder, tier="public")
    db.run("UPDATE proxies SET healthy = 1")

    assert ask(client, f"{upstream}/open").json()["proxy"] == forwarder
    for options in ({"headers": {"Authorization": "Bearer x"}}, {"session_id": "s"},
                    {"method": "POST", "body": "x"}):
        assert ask(client, f"{upstream}/private", **options).json()["proxy"] is None
    assert Forwarder.seen == [f"{upstream}/open"]


def test_private_addresses_are_not_accepted_from_public_lists():
    assert not pool.add("http://127.0.0.1:8080", tier="public")
    assert not pool.add("http://192.168.1.1:80", tier="public")
    assert pool.add("http://93.184.216.34:80", tier="public")


def test_strict_route_never_connects_directly(client, upstream, hits):
    reply = ask(client, f"{upstream}/a", route="strict").json()
    assert reply["outcome"] == "no_usable_proxy" and "/a" not in hits


def test_session_stays_on_its_proxy(client, upstream, forwarder):
    pool.add(forwarder)
    ask(client, f"{upstream}/one", session_id="keep")
    second, other = start(Forwarder)
    pool.add(other)
    for _ in range(5):
        assert ask(client, f"{upstream}/two", session_id="keep",
                   route="pinned").json()["proxy"] == forwarder
    db.run("UPDATE proxies SET healthy = 0 WHERE url = ?", (forwarder,))
    lost = ask(client, f"{upstream}/two", session_id="keep", route="pinned").json()
    assert lost["outcome"] == "no_usable_proxy"
    second.shutdown()


def test_broken_proxy_cools_down_and_request_moves_on(client, upstream):
    refuser, url = start(Refuser)
    pool.add(url)
    pool.add("http://127.0.0.1:1")
    reply = ask(client, f"{upstream}/a").json()
    assert (reply["status"], reply["proxy"]) == (200, None)
    assert all(row["cooling_down"] for row in client.get("/v1/proxies").json())
    refuser.shutdown()


@pytest.mark.parametrize("reply, works", [
    ('{"ip": "203.0.113.4"}', True),
    ('{"origin": "203.0.113.4, 10.0.0.1"}', True),
    ("203.0.113.4\n", True),
    ("fl=1\nip=203.0.113.4\nts=1\n", True),
    ("<html>buy our proxies</html>", False),
])
def test_health_check_rejects_altered_replies(reply, works):
    assert proxies._is_ip_reply(reply) is works


def test_health_check(forwarder, upstream, monkeypatch):
    pool.add(forwarder)
    monkeypatch.setattr(proxies, "HEALTHCHECK_URLS", [f"{upstream}/ip"])
    result = asyncio.run(pool.healthcheck_one(forwarder))
    assert result["problem"] == "altered_content"
    assert not pool.usable(forwarder)


def test_command_line(tmp_path, upstream, capsys, monkeypatch):
    monkeypatch.setattr(settings, "allow_private_targets", True)
    with pytest.raises(SystemExit) as done:
        main(["fetch", upstream, "--route", "direct"])
    assert done.value.code == 0
    if db.kind == "sqlite":
        main(["backup", str(tmp_path / "copy.db")])
        assert (tmp_path / "copy.db").stat().st_mode & 0o077 == 0
    main(["proxy", "add", "http://u:secret@203.0.113.9:8080"])
    main(["proxy", "list"])
    output = capsys.readouterr().out
    assert "203.0.113.9" in output and "secret" not in output


def test_serve_refuses_to_listen_openly(monkeypatch):
    monkeypatch.setattr(settings, "api_keys", "")
    monkeypatch.setattr(settings, "allow_open", False)
    with pytest.raises(SystemExit) as stopped:
        main(["--host", "0.0.0.0"])
    assert "without authentication" in str(stopped.value)
