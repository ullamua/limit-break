"""Load test the gateway against a fixture on this machine. Never touches other sites."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .db import percentile

PAGE = b"<html><title>bench</title><body>" + b"<p>benchmark line</p>" * 200 + b"</body></html>"
SERVER_DELAY = 0.05


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        time.sleep(SERVER_DELAY)
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.send_header("content-length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


class FixtureServer(ThreadingHTTPServer):
    request_queue_size = 512
    daemon_threads = True


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _usage(pid: int) -> tuple[float | None, float | None]:
    """Resident memory in MB and CPU seconds, where /proc exists."""
    try:
        with open(f"/proc/{pid}/status") as status:
            memory = next(int(line.split()[1]) for line in status if line.startswith("VmRSS"))
        with open(f"/proc/{pid}/stat") as stat:
            fields = stat.read().rsplit(")", 1)[1].split()
        ticks = os.sysconf("SC_CLK_TCK")
        return memory / 1024, (int(fields[11]) + int(fields[12])) / ticks
    except (OSError, StopIteration, ValueError):
        return None, None


def run(levels: list[int], requests: int = 300, duration: int = 0, as_json: bool = False) -> list:
    fixture = FixtureServer(("127.0.0.1", 0), Fixture)
    threading.Thread(target=fixture.serve_forever, daemon=True).start()
    port = _free_port()
    results = []
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, "LIMITBREAK_DB_PATH": f"{folder}/bench.db",
               "LIMITBREAK_DATABASE_URL": "", "LIMITBREAK_API_KEYS": "",
               "LIMITBREAK_ALLOW_PRIVATE_TARGETS": "true", "LIMITBREAK_PER_HOST_RPS": "0",
               "LIMITBREAK_ENABLE_FREE_PROXIES": "false", "LIMITBREAK_USER_PROXIES": "",
               "LIMITBREAK_LOG_LEVEL": "warning"}
        gateway = subprocess.Popen(
            [sys.executable, "-m", "limitbreak", "serve", "--host", "127.0.0.1",
             "--port", str(port)], env=env, stdout=subprocess.DEVNULL)
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                try:
                    urllib.request.urlopen(f"{base}/health", timeout=1).close()
                    break
                except OSError:
                    time.sleep(0.1)
            payload = json.dumps({"url": f"http://127.0.0.1:{fixture.server_port}/",
                                  "use_proxy": False}).encode()

            def once(_) -> tuple[float, bool]:
                began = time.perf_counter()
                request = urllib.request.Request(f"{base}/v1/fetch", data=payload,
                                                 headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(request, timeout=60) as reply:
                        ok = json.loads(reply.read())["outcome"] == "ok"
                except (OSError, ValueError, KeyError):
                    ok = False
                return (time.perf_counter() - began) * 1000, ok

            for level in levels:
                _, cpu_before = _usage(gateway.pid)
                began, samples = time.perf_counter(), []
                with ThreadPoolExecutor(level) as threads:
                    while True:
                        samples += threads.map(once, range(requests))
                        if time.perf_counter() - began >= duration:
                            break
                wall = time.perf_counter() - began
                memory, cpu_after = _usage(gateway.pid)
                timings = [ms for ms, _ in samples]
                row = {
                    "concurrency": level, "requests": len(samples),
                    "errors": sum(not ok for _, ok in samples),
                    "per_second": round(len(samples) / wall, 1),
                    "p50_ms": percentile(timings, 0.5), "p95_ms": percentile(timings, 0.95),
                    "memory_mb": memory and round(memory, 1),
                    "cpu_percent": None if cpu_after is None
                    else round(100 * (cpu_after - cpu_before) / wall),
                }
                results.append(row)
                if not as_json:
                    if len(results) == 1:
                        print("  ".join(f"{key:>11}" for key in row))
                    print("  ".join(f"{str(value):>11}" for value in row.values()), flush=True)
        finally:
            gateway.terminate()
            gateway.wait(timeout=20)
            fixture.shutdown()
    if as_json:
        print(json.dumps({"server_delay_ms": SERVER_DELAY * 1000, "results": results}, indent=2))
    return results
