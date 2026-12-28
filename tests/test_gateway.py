import json

import pytest

from limitbreak.config import Settings, settings
from limitbreak.proxies import pool


def fetch(client, url, **options):
    return client.post("/v1/fetch", json={"url": url, "use_proxy": False, **options})


def echoed(response):
    return json.loads(response.json()["body"])


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "ftp://example.com/x",
    "http://127.0.0.1/",
    "http://localhost:8080/v1/logs",
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.5/",
    "http://2130706433/",
    "http://127.0.0.1\\@example.com/",
])
def test_unsafe_targets_are_refused(client, monkeypatch, url):
    monkeypatch.setattr(settings, "allow_private_targets", False)
    assert fetch(client, url).status_code == 400


def test_spaces_in_urls_still_work(client, upstream):
    reply = echoed(fetch(client, f"{upstream}/search?q=two words"))
    assert reply["path"] == "/search?q=two%20words"


def test_defaults_open_up_only_with_api_keys():
    local = Settings(_env_file=None, api_keys="")
    keyed = Settings(_env_file=None, api_keys="k")
    assert (local.host, local.cors_origin_list) == ("127.0.0.1", [])
    assert (keyed.host, keyed.cors_origin_list) == ("0.0.0.0", ["*"])


def test_dead_proxies_are_skipped(client, upstream, monkeypatch):
    dead = ["http://127.0.0.1:1", "http://127.0.0.1:2"]
    monkeypatch.setattr(pool, "pick", lambda exclude=None: next(
        (proxy for proxy in dead if proxy not in (exclude or set())), None))
    reply = client.post("/v1/fetch", json={"url": f"{upstream}/ok"}).json()
    assert reply["status"] == 200
    assert reply["proxy"] is None


def test_redirect_to_file_is_refused(client, upstream):
    assert fetch(client, f"{upstream}/redirect-file").status_code == 400


def test_secrets_are_dropped_on_cross_host_redirect(client, upstream):
    headers = {"Authorization": "Bearer secret", "Cookie": "s=1", "X-Keep": "yes"}
    reply = echoed(fetch(client, f"{upstream}/redirect-out", headers=headers))
    assert reply["path"] == "/landed"
    assert "authorization" not in reply["headers"]
    assert "cookie" not in reply["headers"]
    assert reply["headers"]["x-keep"] == "yes"


def test_cache_is_not_shared_between_credentials(client, upstream):
    def ask(token):
        return fetch(client, f"{upstream}/me", cache_ttl=60,
                     headers={"Authorization": f"Bearer {token}"})

    assert ask("alice").json()["cached"] is False
    assert ask("alice").json()["cached"] is True
    bob = ask("bob")
    assert bob.json()["cached"] is False
    assert echoed(bob)["headers"]["authorization"] == "Bearer bob"


def test_post_is_sent_once_on_server_error(client, upstream, hits):
    assert fetch(client, f"{upstream}/error", method="POST", body="x").json()["status"] == 500
    assert hits["/error"] == 1


def test_get_is_retried(client, upstream, hits):
    fetch(client, f"{upstream}/error", max_retries=3)
    assert hits["/error"] == 3


def test_retry_after_is_respected(client, upstream, hits):
    assert fetch(client, f"{upstream}/later", max_retries=3).json()["status"] == 429
    assert hits["/later"] == 1
    fetch(client, f"{upstream}/soon", max_retries=3)
    assert hits["/soon"] == 3


def test_blocked_response_is_named_and_not_retried(client, upstream, hits):
    reply = fetch(client, f"{upstream}/datadome", max_retries=3).json()
    assert reply["status"] == 403
    assert reply["blocked_by"] == "datadome"
    assert hits["/datadome"] == 1


def test_sessions_keep_every_cookie(client, upstream):
    fetch(client, f"{upstream}/cookies", session_id="s1")
    cookie = echoed(fetch(client, f"{upstream}/read", session_id="s1"))["headers"]["cookie"]
    assert "a=1" in cookie and "b=2" in cookie


def test_sessions_are_private_to_their_api_key(client, upstream, monkeypatch):
    monkeypatch.setattr(settings, "api_keys", "one,two")

    def ask(path, key):
        return client.post("/v1/fetch", headers={"X-API-Key": key},
                           json={"url": upstream + path, "use_proxy": False, "session_id": "s2"})

    ask("/cookies", "one")
    assert "cookie" not in echoed(ask("/read", "two"))["headers"]


def test_extract(client, upstream):
    reply = client.post("/v1/extract", json={
        "url": f"{upstream}/page",
        "use_proxy": False,
        "rules": {"title": "css:h1", "links": "css:a::attr=href::all",
                  "parent": "xpath://a/ancestor::html/body/h1"},
    }).json()
    assert reply["data"] == {
        "title": "Hello",
        "links": [f"{upstream}/a"],
        "parent": "Hello",
    }


def test_pass_through_keeps_encoding_and_hides_gateway_key(client, upstream, monkeypatch):
    monkeypatch.setattr(settings, "api_keys", "gate")
    response = client.get(f"/proxy/{upstream}/x%2Fy?q=a%20b&lb_use_proxy=0",
                          headers={"Authorization": "Bearer gate"})
    reply = response.json()
    assert reply["path"] == "/x%2Fy?q=a%20b"
    assert "authorization" not in reply["headers"]
    assert response.headers["content-security-policy"] == "sandbox"


def test_keys_and_admin_routes(client, monkeypatch):
    monkeypatch.setattr(settings, "api_keys", "gate")
    assert client.get("/v1/logs").status_code == 401
    assert client.get("/v1/logs", headers={"Authorization": "Bearer gate"}).status_code == 200

    admin = "/v1/admin/proxies/add"
    for placeholder in ("", "changeme-admin"):
        monkeypatch.setattr(settings, "admin_key", placeholder)
        reply = client.post(admin, json={"proxy": "203.0.113.5:80"},
                            headers={"X-Admin-Key": placeholder})
        assert reply.status_code == 403

    monkeypatch.setattr(settings, "admin_key", "real")
    reply = client.post(admin, json={"proxy": "203.0.113.5:80"}, headers={"X-Admin-Key": "real"})
    assert reply.status_code == 200


def test_flaresolverr(client, upstream, monkeypatch):
    monkeypatch.setattr(settings, "flaresolverr_url", upstream)
    reply = fetch(client, f"{upstream}/ok", force_solver="flaresolverr").json()
    assert (reply["solver"], reply["body"]) == ("flaresolverr", "<h1>solved</h1>")

    failed = fetch(client, f"{upstream}/broken", force_solver="flaresolverr")
    assert failed.status_code == 502
    assert "no luck" in failed.json()["detail"]


def test_unavailable_solver_is_a_clear_503(client, upstream):
    reply = fetch(client, upstream, force_solver="browser")
    assert reply.status_code == 503
    assert "LIMITBREAK_ENABLE_BROWSER_SOLVER" in reply.json()["detail"]
