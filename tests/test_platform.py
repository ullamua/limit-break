import hashlib
import hmac
import json
import time

import pytest

from limitbreak import events, jobs, sessions
from limitbreak.config import settings
from limitbreak.db import db, sweep
from limitbreak.privacy import redact_text, redact_url


def post(client, path, **body):
    return client.post(path, json={"use_proxy": False, **body} if "url" in body else body)


def inspect(client, upstream, path, **options):
    reply = post(client, "/v1/inspect", url=upstream + path, **options)
    assert reply.status_code == 200, reply.text
    return reply.json()["document"]


def wait_for_job(client, job_id, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/v1/jobs/{job_id}").json()
        if job["status"] in jobs.FINISHED:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job did not finish: {job}")


def test_article_metadata_and_content(client, upstream):
    document = inspect(client, upstream, "/article")
    assert document["kind"] == "html"
    meta = document["metadata"]
    assert (meta["title"], meta["author"], meta["published"], meta["language"]) == (
        "A real headline", "Ada", "2026-01-02", "en")
    assert meta["canonical_url"] == f"{upstream}/article"
    content = document["content"]
    assert content["text"].startswith("A real headline\n\nThe first paragraph")
    assert "Footer words" not in content["text"] and "not content" not in content["text"]
    assert content["images"] == [{"url": f"{upstream}/cat.png", "alt": "cat", "caption": "A cat"}]
    assert content["tables"][0] == {"caption": None, "header": ["name", "n"], "rows": [["a", "1"]]}
    assert content["lists"] == [["one", "two"]]
    assert document["missing"] == []


@pytest.mark.parametrize("path, kind", [
    ("/data.json", "json"), ("/feed", "feed"), ("/sitemap.xml", "sitemap"),
    ("/table.csv", "csv"), ("/notes.txt", "text"), ("/blob", "binary"),
])
def test_each_content_type_has_a_reader(client, upstream, path, kind):
    document = inspect(client, upstream, path)
    assert document["kind"] == kind and document["schema"] == "limitbreak.document/1"


def test_feed_sitemap_and_csv_values(client, upstream):
    assert inspect(client, upstream, "/feed")["content"]["items"][0]["url"] == (
        "https://example.com/1")
    assert inspect(client, upstream, "/sitemap.xml")["content"]["urls"] == [
        {"url": "https://example.com/a", "modified": "2026-01-01"}]
    assert inspect(client, upstream, "/table.csv")["content"] == {
        "header": ["name", "score"], "rows": [["ada", "10"], ["bob", "7"]]}


def test_xml_entities_cannot_read_files(client, upstream):
    assert "root:" not in json.dumps(inspect(client, upstream, "/xxe"))


def test_saved_profiles_are_versioned_and_matched_by_host(client, upstream):
    client.put("/v1/profiles/article", json={"rules": {"title": "css:h1"},
                                             "host_pattern": "127.0.0.*"})
    second = client.put("/v1/profiles/article", json={
        "rules": {"title": "css:h1", "author": "css:.nobody"}, "host_pattern": "127.0.0.*"})
    assert second.json()["version"] == 2

    reply = post(client, "/v1/extract", url=f"{upstream}/article", profile="article").json()
    assert reply["data"]["title"] == "A real headline"
    assert (reply["missing"], reply["confidence"], reply["profile_version"]) == (["author"], 0.5, 2)
    found = post(client, "/v1/inspect", url=f"{upstream}/article").json()
    assert found["profile"]["name"] == "article"
    assert client.get("/v1/profiles/article?version=1").json()["rules"] == {"title": "css:h1"}
    assert post(client, "/v1/extract", url=upstream, profile="nope").status_code == 400


def test_session_cookies_are_encrypted_and_managed(client, upstream):
    post(client, "/v1/fetch", url=f"{upstream}/cookies", session_id="shop")
    stored = db.one("SELECT cookies FROM sessions")["cookies"]
    assert "127.0.0.1" not in stored

    listed = client.get("/v1/sessions").json()
    assert (listed[0]["session_id"], listed[0]["cookies"]) == ("shop", 2)
    exported = client.get("/v1/sessions/shop/cookies").json()["cookies"]
    assert {c["name"] for c in exported} == {"a", "b"}

    client.put("/v1/sessions/copy/cookies", json={"cookies": exported})
    echoed = post(client, "/v1/fetch", url=f"{upstream}/read", session_id="copy").json()
    assert "a=1" in json.loads(echoed["body"])["headers"]["cookie"]
    assert client.delete("/v1/sessions/shop").json() == {"deleted": 1}
    assert client.get("/v1/sessions/shop").status_code == 404


def test_overlapping_requests_do_not_drop_cookies():
    first = sessions.load("local", "same")
    second = sessions.load("local", "same")
    cookie = {"domain": "a.test", "path": "/", "secure": False, "expires": None}
    sessions.save(first, sent=[], held=[{**cookie, "name": "one", "value": "1"}])
    sessions.save(second, sent=[], held=[{**cookie, "name": "two", "value": "2"}])
    assert {c["name"] for c in sessions.find("local", "same").cookies} == {"one", "two"}


def test_batch_reports_each_item(client, upstream):
    reply = post(client, "/v1/batch", requests=[
        {"url": f"{upstream}/a", "use_proxy": False},
        {"url": f"{upstream}/error", "use_proxy": False, "max_retries": 1},
        {"nope": 1},
    ]).json()
    assert (reply["total"], reply["succeeded"], reply["failed"]) == (3, 1, 2)
    assert [item["position"] for item in reply["items"]] == [0, 1, 2]
    assert reply["items"][2]["error"]


def test_job_runs_and_sends_a_signed_webhook(client, upstream, monkeypatch, deliveries):
    monkeypatch.setattr(settings, "webhook_secret", "hook-secret")
    job = client.post("/v1/jobs", json={
        "requests": [{"url": f"{upstream}/a", "use_proxy": False},
                     {"url": f"{upstream}/b", "use_proxy": False}],
        "webhook": f"{upstream}/hook",
    })
    assert job.status_code == 202
    done = wait_for_job(client, job.json()["id"])
    assert (done["status"], done["done"], done["failed"]) == ("completed", 2, 0)
    assert done["items"][0]["result"]["status"] == 200
    for _ in range(50):
        if deliveries:
            break
        time.sleep(0.1)
    headers, body = deliveries[0]
    headers = {k.lower(): v for k, v in headers.items()}
    expected = "sha256=" + hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()
    assert headers["x-limitbreak-signature"] == expected
    assert headers["x-limitbreak-delivery"] == f"{done['id']}-completed"
    assert db.one("SELECT payload FROM jobs")["payload"].find(upstream) == -1


def test_interrupted_job_resumes_without_repeating_posts(upstream, hits, monkeypatch):
    job = jobs.submit("local", "fetch", [
        {"url": f"{upstream}/done", "use_proxy": False},
        {"url": f"{upstream}/posted", "method": "POST", "use_proxy": False},
        {"url": f"{upstream}/read", "use_proxy": False},
    ])
    jobs._set_item(job["id"], 0, "done", {"status": 200})
    jobs._set_item(job["id"], 1, "started")
    db.run("UPDATE jobs SET status = 'running', worker = 'gone', lease_until = 0")

    import asyncio

    claimed = jobs._claim("new")
    asyncio.run(jobs.execute(claimed, "new"))
    done = jobs.get("local", job["id"], limit=10)
    assert (done["status"], done["done"], done["failed"]) == ("completed", 2, 1)
    assert "/posted" not in hits and "/done" not in hits and hits["/read"] == 1


def test_jobs_are_validated_cancellable_and_private(client, upstream, monkeypatch):
    assert client.post("/v1/jobs", json={"requests": [{"nope": 1}]}).status_code == 400
    monkeypatch.setattr(settings, "allow_private_targets", False)
    bad = client.post("/v1/jobs", json={"requests": [{"url": "http://example.com"}],
                                        "webhook": "http://127.0.0.1/hook"})
    assert bad.status_code == 400
    monkeypatch.setattr(settings, "allow_private_targets", True)

    other = jobs.submit("someone-else", "fetch", [{"url": upstream}])
    assert client.get(f"/v1/jobs/{other['id']}").status_code == 404
    assert client.post(f"/v1/jobs/{other['id']}/cancel").status_code == 404


def test_queued_job_can_be_cancelled(upstream):
    job = jobs.submit("local", "fetch", [{"url": upstream}])
    assert jobs.cancel("local", job["id"])["status"] == "cancelled"
    assert jobs._claim("w") is None


def test_schedules_start_jobs_without_piling_up(upstream):
    jobs.schedule("local", 60, "fetch", [{"url": upstream}])
    assert jobs.run_due_schedules() == 0
    db.run("UPDATE schedules SET next_run = 0")
    assert jobs.run_due_schedules() == 1
    db.run("UPDATE schedules SET next_run = 0")
    assert jobs.run_due_schedules() == 0, "the previous run has not finished"


def test_challenge_opens_one_handoff(client, upstream, hits):
    for _ in range(2):
        reply = post(client, "/v1/fetch", url=f"{upstream}/challenge").json()
        assert (reply["outcome"], reply["blocked_by"]) == ("challenge_required", "cloudflare")
        assert reply["detection"]["evidence"]
    assert hits["/challenge"] == 2
    open_now = client.get("/v1/handoffs").json()
    assert len(open_now) == 1
    assert client.post(f"/v1/handoffs/{open_now[0]['id']}/resolve", json={}).json() == {"ok": True}
    assert client.get("/v1/handoffs").json() == []
    topics = [e["topic"] for e in events.since("local", 0)]
    assert topics == ["handoff.opened", "handoff.closed"]


def test_logs_and_traces_hide_secrets(client, upstream):
    reply = post(client, "/v1/fetch", url=f"{upstream}/p?token=hunter2&page=3").json()
    logged = client.get("/v1/logs").json()[0]
    assert "hunter2" not in logged["url"] and "page=3" in logged["url"]
    trace = client.get(f"/v1/traces/{reply['trace_id']}").json()
    assert [name for name, _ in trace["trace"]["stages"]][0] == "queued"
    assert "hunter2" not in json.dumps(trace)


def test_redaction():
    assert redact_url("https://u:pw@h.test/a?api_key=abc&q=cats") == (
        "https://***@h.test/a?api_key=***&q=cats")
    assert "s3cret" not in redact_text("failed via socks5://me:s3cret@10.0.0.1:1080 today")


def test_summary_domains_metrics_and_budgets(client, upstream, monkeypatch):
    post(client, "/v1/fetch", url=f"{upstream}/a")
    assert client.get("/v1/summary").json()["ok"] == 1
    assert client.get("/v1/domains").json()[0]["host"] == "127.0.0.1"
    monkeypatch.setattr(settings, "admin_key", "boss")
    client.put("/v1/admin/domains/127.0.0.1", json={"rps": 0.01, "burst": 1},
               headers={"X-Admin-Key": "boss"})
    assert client.get("/v1/domains/127.0.0.1").json()["budget"] == {"rps": 0.01, "burst": 1}
    post(client, "/v1/fetch", url=f"{upstream}/b")
    slow = post(client, "/v1/fetch", url=f"{upstream}/c", total_timeout=1).json()
    assert slow["outcome"] == "rate_limited"
    assert "limitbreak_requests_total" in client.get("/v1/metrics").text
    assert client.get("/v1/admin/audit", headers={"X-Admin-Key": "boss"}).json()


def test_circuit_opens_after_repeated_failures(client, upstream, monkeypatch, hits):
    monkeypatch.setattr(settings, "breaker_failures", 2)
    for _ in range(2):
        post(client, "/v1/fetch", url=f"{upstream}/error", max_retries=1)
    reply = post(client, "/v1/fetch", url=f"{upstream}/error", max_retries=1).json()
    assert reply["outcome"] == "circuit_open" and hits["/error"] == 2


def test_each_key_has_its_own_rate_limit(client, upstream, monkeypatch):
    monkeypatch.setattr(settings, "api_keys", "one,two")
    monkeypatch.setattr(settings, "per_key_rps", 0.5)

    def ask(key):
        return client.post("/v1/fetch", headers={"X-API-Key": key},
                           json={"url": upstream, "use_proxy": False})

    assert ask("one").status_code == 200
    limited = ask("one")
    assert limited.status_code == 429 and limited.headers["retry-after"]
    assert ask("two").status_code == 200


def test_oversized_request_bodies_are_refused(client, monkeypatch):
    monkeypatch.setattr(settings, "request_max_body_bytes", 100)
    assert client.post("/v1/fetch", content=b"x" * 200).status_code == 413
    chunked = client.post("/v1/fetch", content=(b"x" * 60 for _ in range(3)))
    assert chunked.status_code == 413


def test_decompression_bombs_stop_at_the_size_limit(client, upstream, monkeypatch):
    monkeypatch.setattr(settings, "max_response_bytes", 1024 * 1024)
    reply = post(client, "/v1/fetch", url=f"{upstream}/bomb").json()
    assert reply["outcome"] == "too_large"


def test_retention(client, upstream):
    post(client, "/v1/fetch", url=upstream)
    db.run("UPDATE request_logs SET ts = 0")
    sweep()
    assert client.get("/v1/logs").json() == []


def test_dashboard_is_served_with_a_policy(client):
    page = client.get("/dashboard")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert client.get("/dashboard.js").status_code == 200
