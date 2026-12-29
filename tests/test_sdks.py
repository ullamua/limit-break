"""Both clients and the published API description, against a real server."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from limitbreak.server import app

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sdk" / "python"))

from limitbreak_client import LimitBreak, LimitBreakError  # noqa: E402


@pytest.fixture
def gateway():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_python_client(gateway, upstream):
    client = LimitBreak(gateway)
    assert client.health()["ok"]
    assert client.fetch(upstream, use_proxy=False)["outcome"] == "ok"
    found = client.extract(f"{upstream}/page", {"title": "css:h1"}, use_proxy=False)
    assert found["data"]["title"] == "Hello"
    assert client.inspect(f"{upstream}/page", use_proxy=False)["document"]["kind"] == "html"
    assert client.batch([{"url": upstream, "use_proxy": False}])["succeeded"] == 1
    job = client.submit([{"url": upstream, "use_proxy": False}])
    assert client.wait(job["id"], every=0.1, timeout=30)["status"] == "completed"
    with pytest.raises(LimitBreakError) as refused:
        client.fetch("ftp://example.com")
    assert refused.value.status == 400


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_js_client(gateway, upstream):
    script = f"""
    import {{ LimitBreak }} from {json.dumps((ROOT / "sdk/js/limitbreak.js").as_uri())};
    const client = new LimitBreak({{ url: {json.dumps(gateway)} }});
    const target = {json.dumps(upstream)};
    const direct = {{ use_proxy: false }};
    const page = await client.fetch(target, direct);
    const data = await client.extract(target + "/page", {{ title: "css:h1" }}, direct);
    const job = await client.submit([{{ url: target, ...direct }}]);
    const done = await client.wait(job.id, {{ every: 100, timeout: 30000 }});
    let refused = 0;
    await client.fetch("ftp://example.com").catch((error) => (refused = error.status));
    console.log(JSON.stringify([page.outcome, !!data.data.title, done.status, refused]));
    """
    done = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True,
                          text=True, timeout=60, env={**os.environ, "NO_PROXY": "*"})
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ["ok", True, "completed", 400]


def test_published_api_description_is_current():
    published = json.loads((ROOT / "docs" / "openapi.json").read_text())
    assert published == app.openapi(), "run: limitbreak openapi > docs/openapi.json"
