"""Needs a Chromium that Playwright or Patchright can start. Skipped otherwise."""

import asyncio
import base64
import json
import os
import shutil
import sys

import pytest

from limitbreak import events, guard, operations, sessions
from limitbreak.browser import has_display
from limitbreak.browser.engine import engine, installed, window
from limitbreak.config import settings

# Set it to an empty string to use the Chromium that Patchright downloads.
EXECUTABLE = os.environ.get("TEST_BROWSER_EXECUTABLE", shutil.which("chromium") or "")


def can_launch() -> bool:
    if installed() is None:
        return False

    async def attempt():
        engine._lock = asyncio.Lock()
        try:
            await engine._ensure()
            return True
        except Exception:
            return False
        finally:
            await engine.close()

    settings.browser_executable = EXECUTABLE
    return asyncio.run(attempt())


launches = can_launch()
# Where the browser tests are the point of the run, skipping them would hide a failure.
if not launches and os.environ.get("REQUIRE_BROWSER"):
    raise RuntimeError("no browser could be started")
pytestmark = pytest.mark.skipif(not launches, reason="no browser available")


@pytest.fixture(autouse=True)
def browser_on(monkeypatch):
    monkeypatch.setattr(settings, "enable_browser_solver", True)
    monkeypatch.setattr(settings, "browser_executable", EXECUTABLE)
    monkeypatch.setattr(settings, "browser_solver_timeout", 15)


def render(client, url, **options):
    reply = client.post("/v1/render", json={"url": url, **options})
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_scripts_run_and_screenshots_are_taken(client, upstream):
    reply = render(client, f"{upstream}/app", screenshot=True, wait_selector="#done")
    assert (reply["status"], reply["outcome"]) == (200, "ok")
    assert "made by script" in reply["body"]
    assert base64.b64decode(reply["screenshot"]).startswith(b"\x89PNG")
    assert reply["solver"] == "playwright" or reply["solver"] == "patchright"


def test_page_cannot_reach_private_addresses(client, upstream, hits, monkeypatch):
    """The page's own requests go through the same checks as the gateway's."""
    monkeypatch.setattr(settings, "allow_private_targets", False)
    real_check = guard.check_target

    def check(url):
        # site.test stands in for a public site that happens to be on this machine.
        target = guard.parse_target(url)
        if target.host.endswith(".test"):
            return guard.Target(url, target.scheme, target.host, target.port, ("127.0.0.1",))
        return real_check(url)

    for name in ("limitbreak.browser.egress", "limitbreak.browser.engine", "limitbreak.fetcher"):
        monkeypatch.setattr(sys.modules[name], "check_target", check)
    port = upstream.rsplit(":", 1)[1]
    reply = render(client, f"http://site.test:{port}/probe")
    assert hits["/probe"] == 1
    assert "/secret" not in hits, "a page reached a private address"
    assert any("127.0.0.1" in url for url in reply["blocked_requests"]), reply


def test_sessions_carry_between_browser_and_http(client, upstream):
    render(client, f"{upstream}/cookies", session_id="both")
    echoed = client.post("/v1/fetch", json={
        "url": f"{upstream}/read", "use_proxy": False, "session_id": "both"}).json()
    assert "a=1" in json.loads(echoed["body"])["headers"]["cookie"]


def test_challenge_is_not_clicked_and_is_handed_over(client, upstream, monkeypatch):
    monkeypatch.setattr(settings, "browser_solver_timeout", 6)
    reply = render(client, f"{upstream}/checkbox")
    assert reply["outcome"] == "challenge_required", reply
    assert "was-pressed" not in reply["body"]
    assert client.get("/v1/handoffs").json()


async def person(button: str) -> None:
    """Plays the user: waits for the window, then clicks."""
    for _ in range(200):
        pages = [p for c in (window._browser.contexts if window._browser else []) for p in c.pages]
        if pages:
            try:
                # A slow click can report failure after it already reloaded the page.
                if "welcome in" in await pages[0].content():
                    return
                await pages[0].click(button, timeout=2000)
                return
            except Exception:
                pass
        await asyncio.sleep(0.2)


def open_window(data: dict, clicks: str | None):
    async def run():
        helper = asyncio.create_task(person(clicks)) if clicks else None
        try:
            return await operations.run("fetch", {"use_proxy": False, **data}, "local")
        finally:
            if helper:
                helper.cancel()
            await window.close()
            await engine.close()

    return asyncio.run(run())


needs_screen = pytest.mark.skipif(not has_display(), reason="no display, try xvfb-run")


@needs_screen
def test_a_person_passes_the_check_in_a_window(upstream, monkeypatch):
    monkeypatch.setattr(settings, "handoff_window", True)
    monkeypatch.setattr(settings, "enable_browser_solver", False)
    result = open_window({"url": f"{upstream}/gate", "session_id": "me"}, "button")
    assert (result["outcome"], result["solver"]) == ("ok", "window"), result
    assert "welcome in" in result["body"]
    assert [c["name"] for c in sessions.find("local", "me").cookies] == ["passed"]
    assert events.handoffs("local") == []


@needs_screen
def test_an_unanswered_window_leaves_the_handoff_open(upstream, monkeypatch):
    monkeypatch.setattr(settings, "handoff_window", True)
    monkeypatch.setattr(settings, "enable_browser_solver", False)
    monkeypatch.setattr(settings, "handoff_timeout", 3)
    result = open_window({"url": f"{upstream}/gate"}, None)
    assert result["outcome"] == "challenge_required", result
    assert [h["host"] for h in events.handoffs("local")] == ["127.0.0.1"]


def test_window_is_off_by_default(client, upstream):
    reply = client.post("/v1/fetch", json={"url": upstream, "force_solver": "window"})
    assert reply.status_code == 503 and "HANDOFF_WINDOW" in reply.json()["detail"]


@needs_screen
def test_keep_open_waits_until_you_close_the_window(upstream, monkeypatch):
    monkeypatch.setattr(settings, "handoff_window", True)
    monkeypatch.setattr(settings, "handoff_keep_open", True)
    monkeypatch.setattr(settings, "enable_browser_solver", False)

    async def run():
        async def person_logs_in():
            await person("button")
            await asyncio.sleep(3)
            page = window._browser.contexts[0].pages[0]
            assert not page.is_closed()
            await page.close()

        helper = asyncio.create_task(person_logs_in())
        try:
            result = await operations.run("fetch", {
                "url": f"{upstream}/gate", "session_id": "stay", "force_solver": "window",
                "use_proxy": False}, "local")
            await helper
            return result
        finally:
            await window.close()

    result = asyncio.run(run())
    assert result["outcome"] == "ok" and "welcome in" in result["body"], result
    assert [c["name"] for c in sessions.find("local", "stay").cookies] == ["passed"]
